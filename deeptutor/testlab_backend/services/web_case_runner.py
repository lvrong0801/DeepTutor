"""
Web 用例套件执行器(workspace/webtest,python+playwright+pytest+allure)

照抄 api_case_runner 的模式:pytest 子进程执行、junit 解析、独立 alluredir、
单文件 allure 报告,落 WebTestRun。REST(run_web_test)与 agent 工具共用。

子进程用同步 Popen 包在 asyncio.to_thread 里:Windows 下
langgraph server/uvicorn 的事件循环不支持 asyncio.create_subprocess_exec。
每次运行独占临时目录与进程组/Job，超时或取消时回收整棵 pytest/浏览器进程树。
"""

import asyncio
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

logger = logging.getLogger(__name__)

from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.config.settings import settings
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.web_test import WebTest, WebTestRun, WebTestRunStatus
from deeptutor.testlab_backend.services.allure_report import generate_single_file_report
from deeptutor.testlab_backend.services import execution_memory
from deeptutor.testlab_backend.services.webtest_workspace import (
    _PROJECT_ROOT, resolve_script, webtest_root,
)
from deeptutor.runtime.source_python import configure_source_runtime, source_python_command


def _pytest_environment() -> dict[str, str]:
    environment = os.environ.copy()
    configure_source_runtime(environment, _PROJECT_ROOT)
    return environment


def _pytest_command(arguments: list[str]) -> list[str]:
    """Keep host token isolation while initializing the project's own pytest."""
    return source_python_command(_PROJECT_ROOT, ["-m", "pytest", *arguments])

WEB_RUN_TIMEOUT = 300
# 恢复不作运行时长判定：保存锁等待和 pytest 执行各有独立的超时边界，
# 执行中仍存活的登记 worker 可生成报告，不因(run status=running)被误判为孤儿。
_LOCAL_OWNER = f"{os.environ.get('TESTLAB_SUPERVISED_WORKER') or 'local'}:{os.getpid()}"

import psutil

try:
    _OWNER_STARTED_AT: float | None = psutil.Process(os.getpid()).create_time()
except psutil.Error:
    _OWNER_STARTED_AT = None

_CASE_DETAIL_MSG_LIMIT = 2000
_PYTEST_OUTPUT_TAIL_BYTES = 16_000


class _WindowsRunJob:
    """A fail-closed boundary for exactly one pytest run and its descendants.

    Use pywin32's tested structure bindings instead of duplicating Win32's
    ABI-dependent limit/accounting layouts in ctypes.
    """

    def __init__(self) -> None:
        import win32api
        import win32con
        import win32job
        import win32process

        self._api = win32api
        self._con = win32con
        self._job_api = win32job
        self._process_api = win32process
        self._handle: Any = None
        self._process_handles: dict[int, Any] = {}

    def open(self) -> None:
        self._handle = self._job_api.CreateJobObject(None, "")
        try:
            limits = self._job_api.QueryInformationJobObject(
                self._handle, self._job_api.JobObjectExtendedLimitInformation,
            )
            # The test platform is itself running under a Windows Job. A new
            # nested job automatically inherits its limits (not only close).
            inherited_flags = int(limits["BasicLimitInformation"]["LimitFlags"])
            flags = inherited_flags | 0x2000
            forbidden = 0x0800 | 0x1000
            if flags & forbidden:
                raise RuntimeError("pytest 隔离 Job 不得开启 breakaway")
            limits["BasicLimitInformation"]["LimitFlags"] = flags
            self._job_api.SetInformationJobObject(
                self._handle, self._job_api.JobObjectExtendedLimitInformation, limits,
            )
        except BaseException:
            self.close()
            raise

    def assign_and_resume(self, process_handle: int, pid: int) -> None:
        """Bind the suspended root before any of its application code can run."""
        import psutil

        thread = None
        try:
            self._job_api.AssignProcessToJobObject(self._handle, process_handle)
            # Keep a handle owned by this run: Job accounting alone does not
            # guarantee that a process's exit signal is observable at commit.
            self._process_handles[pid] = self._api.OpenProcess(
                self._con.SYNCHRONIZE | self._con.PROCESS_TERMINATE, False, pid,
            )
            threads = psutil.Process(pid).threads()
            if len(threads) != 1:
                raise RuntimeError("无法唯一识别挂起的 pytest 主线程，拒绝恢复未隔离子进程")
            thread = self._api.OpenThread(self._con.THREAD_SUSPEND_RESUME, False, threads[0].id)
            self._process_api.ResumeThread(thread)
        except BaseException:
            # Only a failed lookup/resume uses emergency cleanup. On success the
            # caller owns the running Job and must never be terminated here.
            self.terminate()
            raise
        finally:
            if thread is not None:
                thread.Close()

    def _active_processes(self) -> int:
        return int(self._job_api.QueryInformationJobObject(
            self._handle, self._job_api.JobObjectBasicAccountingInformation,
        )["ActiveProcesses"])

    def _process_snapshot(self) -> tuple[int, ...]:
        return self._job_api.QueryInformationJobObject(
            self._handle, self._job_api.JobObjectBasicProcessIdList,
        )

    def settle(
        self, process: subprocess.Popen[bytes] | None, assigned: bool, *, terminate: bool,
    ) -> None:
        """After pytest exits, first close gently; kill untracked descendants on the fallback."""
        error: BaseException | None = None
        try:
            if process is not None and not assigned and process.poll() is None:
                # Before assignment, the suspended root cannot have spawned a child.
                process.kill()
            if terminate:
                self.terminate()
            if process is not None:
                process.wait(timeout=10)
            deadline = time.monotonic() + (3 if terminate else 15)
            while True:
                pids = self._process_snapshot()
                # Normal pytest exit may leave a short-lived Allure/Java report
                # generator. Retain the same bounded ownership and exit-signal
                # proof for those descendants, not only for forced cleanup.
                for pid in pids:
                    if pid in self._process_handles:
                        continue
                    self._process_handles[pid] = self._api.OpenProcess(
                        self._con.SYNCHRONIZE | self._con.PROCESS_TERMINATE, False, pid,
                    )
                import win32event

                if all(
                    win32event.WaitForSingleObject(handle, 0) == self._con.WAIT_OBJECT_0
                    for handle in self._process_handles.values()
                ):
                    break
                if time.monotonic() >= deadline:
                    if not terminate:
                        # Allow an ordinary report generator to finish, but do
                        # not leak descendants after its bounded grace period.
                        self.terminate()
                        deadline = time.monotonic() + 5
                        terminate = True
                        continue
                    raise RuntimeError("pytest Job 成员在终止请求后未收到退出信号")
                time.sleep(0.05)
        except BaseException as exc:
            error = exc
            try:
                self.terminate()
            except BaseException:
                logger.exception("pytest Job 最终强制回收失败")
        finally:
            try:
                self.close()
            except BaseException as exc:
                error = error or exc
        if error is not None:
            raise RuntimeError("pytest 进程树回收失败") from error

    def terminate(self) -> None:
        if self._handle:
            self._job_api.TerminateJobObject(self._handle, 1)

    def close(self) -> None:
        try:
            for handle in self._process_handles.values():
                handle.Close()
        finally:
            self._process_handles.clear()
            if self._handle:
                self._handle.Close()
                self._handle = None


def _pytest_process_options() -> dict[str, Any]:
    if os.name != "nt":
        return {"start_new_session": True}
    return {
        # Win32 CREATE_SUSPENDED is not exposed by Python's subprocess module.
        "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | 0x00000004,
    }


def _terminate_pytest(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    import signal

    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        # A POSIX poll/wait race after exit needs no further termination.
        process.wait(timeout=1)


def _owner_started_at(value: Any) -> float | None:
    """Normalize the persisted process epoch; legacy/malformed values fail closed."""
    import math

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value > 0 else None


def _owner_is_alive(owner: str | None, *, started_at: float | None = None) -> bool | None:
    """Return True/False only when the persisted process identity is proven."""
    if not owner:
        return None
    try:
        worker, raw_pid = owner.rsplit(":", 1)
        pid = int(raw_pid)
    except (ValueError, AttributeError):
        return None
    if pid <= 0 or worker not in {"local", "langgraph_worker_1", "langgraph_worker_2"}:
        return None
    import re
    import psutil

    try:
        process = psutil.Process(pid)
        if not process.is_running() or process.status() == psutil.STATUS_ZOMBIE:
            return False
        started_at = _owner_started_at(started_at)
        if started_at is not None:
            # This field has always been an epoch, not ISO text. A reused PID
            # cannot inherit the old owner's identity. A missing/invalid legacy
            # timestamp cannot disprove identity, so retain that run instead.
            if abs(process.create_time() - started_at) > 0.001:
                return False
        if worker == "local":
            return True
        command = " ".join(process.cmdline())
        port = 2026 + int(worker.rsplit("_", 1)[1])
        return ("start_langgraph_worker.py" in command
                and re.search(rf"(?<!\d){port}(?!\d)", command) is not None)
    except psutil.NoSuchProcess:
        # A vanished PID proves this particular owner is gone. AccessDenied is
        # deliberately handled separately: lack of permission proves nothing.
        return False
    except (psutil.AccessDenied, ValueError):
        return None


def recovery_reason(run: WebTestRun) -> str | None:
    """只有可证明原所有者已失效才登记失败；身份不明或超时均不猜。"""
    config = run.execution_config or {}
    owner = config.get("owner")
    started_at = _owner_started_at(config.get("owner_started_at"))
    if _owner_is_alive(owner, started_at=started_at) is False:
        return "原执行 worker 已退出或进程身份已被复用；请保留产物并核对日志后手动重跑，未自动生成用例统计。"
    return None


def _settle_posix_process(process: subprocess.Popen[bytes], *, force: bool) -> None:
    """Reap the owned process group; retain bounded time for report generators."""
    error: BaseException | None = None
    try:
        if force:
            _terminate_pytest(process)
        deadline = time.monotonic() + (3 if force else 15)
        while True:
            if process.poll() is None:
                try:
                    process.wait(timeout=min(
                        max(deadline - time.monotonic(), 0), 0.1,
                    ))
                except subprocess.TimeoutExpired:
                    pass
            import signal

            try:
                os.killpg(process.pid, 0)
            except ProcessLookupError:
                return
            if time.monotonic() >= deadline:
                if force:
                    raise RuntimeError("pytest POSIX 进程组回收超时")
                force = True
                deadline = time.monotonic() + 5
            try:
                os.killpg(process.pid, signal.SIGKILL if force else signal.SIGTERM)
            except ProcessLookupError:
                return
            time.sleep(0.1)
    except BaseException as exc:
        error = exc
        try:
            if process.poll() is None:
                _terminate_pytest(process)
        except (OSError, subprocess.SubprocessError):
            logger.exception("pytest POSIX 进程组最终强制回收失败")
    finally:
        try:
            process.wait(timeout=10)
        except BaseException as exc:
            error = error or exc
    if error is not None:
        raise RuntimeError("pytest 进程树回收失败") from error


def _pytest_lifecycle(temp_dir: Path, event: str, **fields: Any) -> None:
    """Retain non-secret launch facts even when the child writes no stdout/stderr."""
    with (temp_dir / "pytest-runner.jsonl").open("a", encoding="utf-8") as evidence:
        evidence.write(json.dumps({
            "event": event, "recorded_at": datetime.now(timezone.utc).isoformat(), **fields,
        }, ensure_ascii=False) + "\n")
        evidence.flush()


def _run_pytest_process(
    cmd: list[str], *, cwd: Path, env: dict[str, str], temp_dir: Path, timeout: int,
    cancel: threading.Event,
) -> tuple[int | None, bool]:
    """Run a uniquely owned tree; preserve diagnostics after every exit path."""
    if cancel.is_set():
        raise asyncio.CancelledError
    job = _WindowsRunJob() if os.name == "nt" else None
    process: subprocess.Popen[bytes] | None = None
    assigned = False
    force_cleanup = True
    started = time.monotonic()
    control_env = {
        key: env.get(key) for key in (
            "PYTHONPATH", "DEEPTUTOR_SOURCE_ROOT", "PYTHONHOME", "PYTHONSAFEPATH",
            "PYTEST_ADDOPTS", "PYTHONUTF8", "PYTHONIOENCODING", "PYTHONUNBUFFERED",
            "TEMP", "TMP", "TMPDIR",
        )
    }
    _pytest_lifecycle(
        temp_dir, "launch", command=cmd, cwd=str(cwd), control_env=control_env,
        parent_pid=os.getpid(), parent_executable=sys.executable,
        creation_options=_pytest_process_options(),
    )
    with (temp_dir / "pytest-output.log").open("xb") as log:
        try:
            if job is not None:
                job.open()
            process = subprocess.Popen(
                cmd, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                stdout=log, stderr=subprocess.STDOUT, **_pytest_process_options(),
            )
            _pytest_lifecycle(temp_dir, "spawned", pid=process.pid)
            if job is not None:
                job.assign_and_resume(int(process._handle), process.pid)
                assigned = True
                _pytest_lifecycle(temp_dir, "assigned_and_resumed", pid=process.pid)
            if cancel.is_set():
                raise asyncio.CancelledError
            while True:
                if job is not None:
                    try:
                        returncode = process.wait(timeout=0.1)
                    except subprocess.TimeoutExpired:
                        returncode = None
                else:
                    returncode = process.poll()
                if returncode is not None:
                    force_cleanup = False
                    log.flush()
                    _pytest_lifecycle(
                        temp_dir, "process_exit", pid=process.pid, returncode=returncode,
                        elapsed_ms=int((time.monotonic() - started) * 1000),
                        pytest_output_bytes=(temp_dir / "pytest-output.log").stat().st_size,
                    )
                    return returncode, False
                if cancel.is_set():
                    raise asyncio.CancelledError
                if time.monotonic() - started >= timeout:
                    _pytest_lifecycle(temp_dir, "timeout_requested", pid=process.pid, timeout=timeout)
                    (job or process).terminate()
                    process.wait(timeout=10)
                    force_cleanup = False
                    return None, True
                if job is None:
                    time.sleep(0.1)
        except BaseException as exc:
            # Preserve only process-bound diagnostics, never dump credentials or full env.
            _pytest_lifecycle(
                temp_dir, "runner_error", pid=process.pid if process else None,
                error_type=type(exc).__name__, error_message=str(exc)[:2000],
            )
            raise
        finally:
            if job is not None:
                job.settle(process, assigned, terminate=force_cleanup)
            elif process is not None:
                _settle_posix_process(process, force=force_cleanup)


def normalize_base_url(value: str) -> str:
    """校验执行地址，拒绝用户信息、查询串和片段进入测试环境。"""
    target = value.strip().rstrip("/")
    parsed = urlsplit(target)
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("base_url 必须是不含用户信息、查询串和片段的完整 http/https 地址")
    return target


# 环境类根因入失败场景记忆(脚本类失败走自愈流程不入记忆,见 execution_memory 模块说明)
_MEMORY_CATEGORIES = {"service_unreachable", "env_config", "auth", "browser_env"}

# 同一目标 locator_assert 连击达到该次数时,提示 agent 用 midscene_web_drive 兜底推进
_LOCATOR_STREAK_TRIGGER = 3

# ---- 失败分类:agent 自愈流程按类别决定修复策略(对齐 api_case_runner) ----

FAILURE_SUGGESTIONS = {
    "service_unreachable": "目标站点不可达(连接被拒/无法建立连接):不要改脚本空耗,先确认被测服务是否启动、base_url 是否指向正确环境,修复环境后再复跑",
    "env_config": "执行配置或平台数据集链路异常:先区分 WEBTEST_BASE_URL 与 WEBTEST_PLATFORM_URL;平台内部数据集 API 失败时修正执行注入,不得将被测服务误报为不可达",
    "target_protocol": "目标地址协议协商失败(常见于 HTTP 站点误用 HTTPS):核对 base_url 的 HTTP/HTTPS 和端口;这是执行目标配置问题,不得冒称登录或被测业务 Bug,修复地址后再复跑",
    "browser_env": "浏览器运行环境缺失(playwright 浏览器未安装/无法启动):用 check_web_test_env 预检;装浏览器(参考项目 venv 内 playwright install)后复跑,不要改脚本",
    "auth": "鉴权/凭证问题(401/403/409 或登录失败):凭证类失败不要反复重跑脚本,核实账号密码与登录路径;只有确认是脚本交互问题才修复复跑",
    "locator_assert": "定位器/断言失败(元素找不到/超时/断言不符):用 browser_navigate+browser_snapshot 看当前页面,修正定位器或断言文本(以页面实际文案为准)后复跑",
    "script_error": "脚本错误(语法/导入/收集失败):修复脚本语法与导入后复跑",
    "timeout": f"执行超时({WEB_RUN_TIMEOUT}s):页面加载慢或脚本内死等;看输出判断,脚本等待策略问题可修复复跑,站点响应慢如实报告",
    "unknown": "未分类失败:阅读 error_message 后自行判断,无法判断就如实报告用户",
}


def _pytest_failure_message(output_text: str, returncode: int | None) -> str | None:
    """Never turn an abnormal, output-free process exit into an empty diagnosis."""
    if returncode == 0:
        return None
    return output_text or (
        f"pytest 以退出码 {returncode!r} 退出，未产生标准输出或标准错误，"
        "未生成可验收结果；请查看同目录 pytest-runner.jsonl 中的启动与退出证据。"
    )


def _classify_failure(output_text: str, stats: dict[str, Any], timed_out: bool, returncode: int) -> str | None:
    """按 pytest 输出特征把失败归类,返回 FAILURE_SUGGESTIONS 的键;成功返回 None。"""
    if not timed_out and returncode == 0 and stats["failures"] + stats["errors"] == 0:
        return None
    if timed_out:
        return "timeout"
    text = output_text or ""
    if "WEBTEST_PLATFORM_URL" in text or "平台数据集" in text:
        return "env_config"
    if "WEBTEST_BASE_URL" in text:
        return "env_config"
    if (
        "Executable doesn't exist" in text
        or "playwright install" in text
        or "Browser closed unexpectedly" in text
    ):
        return "browser_env"
    if (
        "net::ERR_SSL_PROTOCOL_ERROR" in text
        or "net::ERR_WRONG_VERSION_NUMBER" in text
        or "SSL routines::wrong version number" in text
        or "ERR_TLS_CERT_ALTNAME_INVALID" in text
    ):
        # HTTP/HTTPS mismatch is configuration evidence, not a business Bug or
        # proof that the target service itself is down.
        return "target_protocol"
    if (
        "net::ERR_CONNECTION_REFUSED" in text
        or "net::ERR_NAME_NOT_RESOLVED" in text
        or "Failed to establish a new connection" in text
        or "ConnectionRefusedError" in text
        or "Max retries exceeded" in text
        or "net::ERR_CONNECTION_TIMED_OUT" in text
    ):
        return "service_unreachable"
    if any(
        k in text
        for k in ("SyntaxError", "IndentationError", "ImportError", "ModuleNotFoundError", "NameError", "ERROR collecting")
    ):
        return "script_error"
    if "401" in text or "403" in text or "409" in text or "Unauthorized" in text or "Forbidden" in text or "登录失败" in text or "凭证" in text:
        return "auth"
    if stats["failures"] > 0 or any(
        k in text
        for k in ("AssertionError", "expect(", "to_have_text", "to_be_visible", "Timeout", "waiting for", "locator")
    ):
        return "locator_assert"
    return "unknown"


def _parse_junit(junit_path: Path) -> dict[str, Any]:
    tree = ET.parse(junit_path)
    root = tree.getroot()
    suite = root if root.tag == "testsuite" else root.find("testsuite")
    if suite is None:
        return {"total": 0, "failures": 0, "errors": 0, "skipped": 0, "time": 0.0}
    return {
        "total": int(suite.get("tests", 0)),
        "failures": int(suite.get("failures", 0)),
        "errors": int(suite.get("errors", 0)),
        "skipped": int(suite.get("skipped", 0)),
        "time": float(suite.get("time", 0.0)),
    }


def _parse_junit_cases(junit_path: Path) -> list[dict[str, Any]]:
    tree = ET.parse(junit_path)
    root = tree.getroot()
    cases: list[dict[str, Any]] = []
    for tc in root.iter("testcase"):
        item: dict[str, Any] = {
            "name": tc.get("name") or "",
            "classname": tc.get("classname") or "",
            "node_id": tc.get("file", "").replace("\\", "/") + "::" + (tc.get("name") or "")
            if tc.get("file") and tc.get("name") else None,
            "status": "passed",
            "duration_ms": int(float(tc.get("time", 0) or 0) * 1000),
        }
        node = tc.find("failure")
        if node is not None:
            item["status"] = "failed"
        else:
            node = tc.find("error")
            if node is not None:
                item["status"] = "error"
        if node is not None:
            message = (node.get("message") or "").strip()
            trace = (node.text or "").strip()
            if message:
                item["message"] = message[:_CASE_DETAIL_MSG_LIMIT]
            if trace:
                item["trace"] = trace[-_CASE_DETAIL_MSG_LIMIT:]
        elif tc.find("skipped") is not None:
            item["status"] = "skipped"
            reason = (tc.find("skipped").get("message") or "").strip()  # type: ignore[union-attr]
            if reason:
                item["message"] = reason[:_CASE_DETAIL_MSG_LIMIT]
        cases.append(item)
    return cases



def _script_relative_path(script_abs: Path) -> str:
    script_abs = script_abs.resolve()
    try:
        return script_abs.relative_to(webtest_root()).as_posix()
    except ValueError as exc:
        raise ValueError("用例收集结果不属于当前套件，拒绝执行") from exc


def _collected_case(node_id: str, script_abs: Path) -> dict[str, str]:
    """Only flat test functions in this exact script are valid scoped targets."""
    prefix = _script_relative_path(script_abs) + "::"
    if not isinstance(node_id, str) or not node_id.startswith(prefix):
        raise ValueError("用例收集结果不属于当前套件，拒绝执行")
    suffix = node_id[len(prefix):]
    case_name = suffix.split("[", 1)[0]
    parametrization = suffix[len(case_name):]
    if (
        not case_name or "::" in suffix
        or not case_name.isidentifier()
        or (parametrization and (
            not parametrization.startswith("[") or not parametrization.endswith("]")
            or "[" in parametrization[1:] or "]" in parametrization[:-1]
        ))
    ):
        raise ValueError(f"pytest 用例地址不是脚本内的精确函数节点: {node_id[:500]}")
    return {"case_name": case_name, "node_id": node_id}


def _junit_node_id(item: dict[str, Any], script_abs: Path) -> str:
    """Normalize supported pytest JUnit forms without guessing another suite."""
    name = item.get("name")
    if not isinstance(name, str) or not name:
        raise ValueError("pytest JUnit 缺少用例名称，拒绝推断执行范围")
    filename = item.get("file")
    if isinstance(filename, str) and filename:
        target = Path(filename.replace("\\", "/")).as_posix()
        expected = _script_relative_path(script_abs)
        if target == expected:
            relative = expected
        else:
            absolute = Path(filename)
            if not absolute.is_absolute():
                absolute = webtest_root() / absolute
            try:
                relative = absolute.relative_to(webtest_root()).as_posix()
            except (OSError, ValueError) as exc:
                raise ValueError("pytest JUnit 文件不属于当前工作区") from exc
        return _collected_case(f"{relative}::{name}", script_abs)["node_id"]
    classname = item.get("classname")
    if not isinstance(classname, str) or not classname:
        raise ValueError("pytest JUnit 同时缺少 file 和 classname，不能证明执行范围")
    relative = classname.removesuffix(".py").replace(".", "/") + ".py"
    return _collected_case(f"{relative}::{name}", script_abs)["node_id"]


async def _await_owned_pytest(
    cmd: list[str], *, env: dict[str, str], temp_dir: Path, timeout: int,
) -> tuple[int | None, bool]:
    """Cancellation always waits for this run's entire process tree to settle."""
    cancel = threading.Event()
    current = asyncio.current_task()
    completed = False

    def propagate_cancellation(_task) -> None:
        if not completed:
            cancel.set()

    if current is not None:
        current.add_done_callback(propagate_cancellation)
    task = asyncio.create_task(asyncio.to_thread(
        _run_pytest_process, cmd, cwd=webtest_root(), env=env,
        temp_dir=temp_dir, timeout=timeout, cancel=cancel,
    ))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        cancel.set()
        cleanup = await asyncio.gather(task, return_exceptions=True)
        if cleanup and isinstance(cleanup[0], BaseException) and not isinstance(cleanup[0], asyncio.CancelledError):
            raise RuntimeError("取消后的 pytest 进程树回收失败") from cleanup[0]
        raise
    finally:
        completed = True
        if current is not None:
            current.remove_done_callback(propagate_cancellation)


def _output_tail(temp_dir: Path, limit: int = 3000) -> str:
    path = temp_dir / "pytest-output.log"
    data = path.read_bytes()[-_PYTEST_OUTPUT_TAIL_BYTES:] if path.is_file() else b""
    return data.decode("utf-8", errors="replace")[-limit:]


def _collection_probe() -> str:
    """Return pytest-owned, exact node IDs without executing test functions."""
    return '''
import json
import os


class CollectionProbe:
    def pytest_collection_finish(self, session):
        with open(os.environ["TESTLAB_COLLECTION_JSON"], "w", encoding="utf-8") as output:
            json.dump([item.nodeid for item in session.items], output)


def pytest_configure(config):
    config.pluginmanager.register(CollectionProbe(), "testlab_collection_probe")
'''


def _collection_probe_module() -> str:
    """Reserve a dedicated module name, without shadowing a user's probe."""
    return "testlab_webtest_collection_probe"


async def collect_webtest_cases(script_abs: Path) -> list[dict[str, str]]:
    """Collect test metadata only; collection hooks may still execute, not test bodies."""
    try:
        script_abs.resolve().relative_to(webtest_root().resolve())
    except (OSError, ValueError) as exc:
        raise ValueError("用例脚本不属于当前 webtest 工作区，拒绝收集") from exc
    env = _pytest_environment()
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["JUNIT_FAMILY"] = "xunit1"
    with tempfile.TemporaryDirectory(prefix="testlab-web-collect-") as directory:
        temp_dir = Path(directory)
        env["TEMP"] = env["TMP"] = env["TMPDIR"] = str(temp_dir)
        env.pop("PYTEST_ADDOPTS", None)
        probe_name = _collection_probe_module()
        probe_path = temp_dir / f"{probe_name}.py"
        probe_path.write_text(_collection_probe(), encoding="utf-8")
        env["PYTHONPATH"] = os.pathsep.join([
            str(temp_dir), env.get("PYTHONPATH", ""),
        ])
        env["TESTLAB_COLLECTION_JSON"] = str(temp_dir / "collected.json")
        cmd = _pytest_command([
            str(script_abs),
            f"--rootdir={webtest_root()}",
            "--collect-only", "-q", "--no-header", "-p", "no:cacheprovider",
            "-p", probe_name,
        ])
        returncode, timed_out = await _await_owned_pytest(cmd, env=env, temp_dir=temp_dir, timeout=60)
        output = _output_tail(temp_dir)
        if timed_out:
            raise ValueError("用例收集超时（60s），已回收收集进程且未创建运行记录，请修复脚本的模块级错误")
        if returncode != 0:
            raise ValueError("用例收集失败，未创建运行记录: " + output)
        try:
            collected_nodes = json.loads((temp_dir / "collected.json").read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError) as exc:
            raise ValueError("pytest 未返回可验证的用例收集证据，未创建运行记录") from exc
        if not isinstance(collected_nodes, list) or any(not isinstance(node, str) for node in collected_nodes):
            raise ValueError("用例收集证据格式无效，未创建运行记录")
        cases: list[dict[str, str]] = []
        seen: set[str] = set()
        for node_id in collected_nodes:
            case = _collected_case(node_id, script_abs)
            if case["node_id"] not in seen:
                cases.append(case)
                seen.add(case["node_id"])
        if not cases:
            raise ValueError("没有收集到当前脚本中的用例，未创建运行记录: " + output[-1000:])
        return cases


def normalize_case_name(case_name: str | None) -> str | None:
    """Validate the restricted tool contract, never an arbitrary pytest expression."""
    if case_name is None:
        return None
    if (
        not isinstance(case_name, str)
        or not case_name.strip() or len(case_name) > 200
        or not case_name.isidentifier() or any(character in case_name for character in "[]:/\\")
    ):
        raise ValueError("case_name 只能是 list_webtest_suite_cases 返回的唯一 pytest 函数名；不接受路径、空值、-k 表达式或参数化节点")
    return case_name.strip()


def resolve_test_selection(
    collected_cases: list[dict[str, str]], case_name: str,
) -> dict[str, Any]:
    """Resolve exactly one named test function; never choose first or fall back."""
    requested = normalize_case_name(case_name)
    if requested is None:
        raise ValueError("指定前置执行必须提供唯一 case_name，不能回退完整套件")
    nodes: set[str] = set()
    for case in collected_cases:
        if not isinstance(case, dict):
            raise ValueError("用例收集结果结构无效，拒绝推断执行范围")
        name, node = case.get("case_name"), case.get("node_id")
        if (
            not isinstance(name, str) or not name.isidentifier()
            or not isinstance(node, str) or not node or node in nodes
        ):
            raise ValueError("用例收集结果缺少可信且唯一的函数名和精确节点")
        nodes.add(node)
    names = sorted({case["case_name"] for case in collected_cases})
    matching_names = [name for name in names if name == requested
                      or name.removeprefix("test_") == requested]
    if len(matching_names) != 1:
        raise ValueError(
            f"用例选择必须命中唯一函数名，实际为 {len(matching_names)} 个: {requested!r}。"
            "先调用 list_webtest_suite_cases 读取真实候选；零匹配/同名歧义均不得改跑完整套件。"
        )
    selected_name = matching_names[0]
    exact = [case for case in collected_cases if case["case_name"] == selected_name]
    if not exact:
        raise ValueError("已匹配函数没有可用的精确参数化节点，拒绝回退完整套件")
    return {
        "selection_mode": "single_case", "requested_case_name": requested,
        "selected_case_name": selected_name,
        "selected_cases": [selected_name],
        "resolved_cases": [case["node_id"] for case in exact],
        "resolved_case_count": len(exact),
    }


async def _resolve_selection(script_abs: Path, config: dict) -> dict[str, Any]:
    requested = (config.get("cases") or {}).get("selected_cases") or []
    if len(requested) > 1:
        # Reserved list form makes the internal scoped contract explicit without
        # accepting arbitrary expressions or choosing a whole suite by indecision.
        raise ValueError("一次前置选择只允许一个唯一 case_name，不能回退整套")
    if not requested:
        return {"selection_mode": "full_suite", "selected_cases": []}
    selection = resolve_test_selection(await collect_webtest_cases(script_abs), requested[0])
    return selection


def _validate_execution_selection(
    selection: dict[str, Any] | None, script_abs: Path,
) -> list[str]:
    """Validate one collected function before and after running, using one rule."""
    selected_nodes = (selection or {}).get("resolved_cases") or []
    if not selection or selection.get("selection_mode") == "full_suite":
        if selected_nodes:
            raise ValueError("完整套件运行不得混入节点选择")
        return []
    if selection.get("selection_mode") != "single_case":
        raise ValueError("未知用例选择模式，拒绝运行")

    requested = normalize_case_name(selection.get("requested_case_name"))
    selected_name = normalize_case_name(selection.get("selected_case_name"))
    matching_names = [
        name for name in (selected_name, selected_name.removeprefix("test_") if selected_name else None)
        if name is not None
    ]
    if (
        requested not in matching_names
        or not isinstance(selected_nodes, list)
        or not selected_nodes
        or any(not isinstance(node, str) for node in selected_nodes)
        or selection.get("selected_cases") != [selected_name]
        or selection.get("resolved_case_count") != len(selected_nodes)
        or len(set(selected_nodes)) != len(selected_nodes)
    ):
        raise ValueError("单条选择的请求、函数名、参数化节点或数量不一致，拒绝执行或登记")
    for node in selected_nodes:
        if _collected_case(node, script_abs)["case_name"] != selected_name:
            raise ValueError("所选节点不属于已匹配的唯一函数，拒绝执行或登记")
    return selected_nodes


async def _execute_pytest(
    project: Project,
    *,
    script_abs: Path,
    base_url: str | None,
    headless: bool,
    timeout: int = WEB_RUN_TIMEOUT,
    run_identifier: str | None = None,
    selection: dict[str, Any] | None = None,
) -> dict[str, Any]:
    started = datetime.now(timezone.utc)
    run_identifier = run_identifier or f"WTR-{started.strftime('%Y%m%d')}-{uuid4().hex[:6].upper()}"
    allure_dir = webtest_root() / "allure-results" / project.identifier / run_identifier
    allure_dir.mkdir(parents=True, exist_ok=True)
    junit_path = (
        webtest_root() / "allure-reports" / project.identifier / run_identifier / "junit.xml"
    )
    junit_path.parent.mkdir(parents=True, exist_ok=True)

    env = _pytest_environment()
    if base_url:
        env["WEBTEST_BASE_URL"] = base_url
    env["WEBTEST_HEADLESS"] = "1" if headless else "0"
    # 数据集 API 属于本次平台运行，不允许父进程遗留的被测环境配置劫持。
    env["WEBTEST_PLATFORM_URL"] = settings.platform_rest_url
    env.setdefault("WEBTEST_PLATFORM_TOKEN", settings.internal_api_token or "")
    env["WEBTEST_PROJECT_IDENTIFIER"] = project.identifier

    temp_root = allure_dir.parent / "runtime" / run_identifier
    temp_root.mkdir(parents=True, exist_ok=True)
    env["TEMP"] = env["TMP"] = env["TMPDIR"] = str(temp_root)
    env["JUNIT_FAMILY"] = "xunit1"
    env["PYTEST_ADDOPTS"] = f"--basetemp={temp_root / 'pytest-tmp'} {env.get('PYTEST_ADDOPTS', '')}".strip()
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    cancel = threading.Event()

    selected_nodes = _validate_execution_selection(selection, script_abs)

    cmd = _pytest_command([
        *(selected_nodes or [str(script_abs)]),
        # Match collection's rootdir: an inherited outer --basetemp belongs
        # under a different pytest root, whose temporary path must not become
        # part of this suite's JUnit classname and case identity. JUNIT_FAMILY
        # above selects xunit1; pytest 9 exposes that setting as ini/env only.
        f"--rootdir={webtest_root()}",
        "-q", "--tb=short",
        f"--junitxml={junit_path}",
        f"--alluredir={allure_dir}",
    ])
    # Propagate an actual parent-task cancellation into the blocking worker;
    # add_done_callback runs on the loop, then this synchronous thread observes
    # the event and terminates its own Job before settling its OS processes.
    returncode, timed_out = await _await_owned_pytest(
        cmd, env=env, temp_dir=temp_root, timeout=timeout,
    )
    duration_ms = int((datetime.now(timezone.utc) - started).total_seconds() * 1000)
    output_text = _output_tail(temp_root)

    # pytest 被超时/中断杀掉时可能只留空或损坏 XML；不把半成品标作可下载结果。
    # 完整 XML 与 Allure 同属该次运行目录，失败用例也必须保留以便诊断。
    stats = {"total": 0, "failures": 0, "errors": 0, "skipped": 0, "time": 0.0}
    case_details: list[dict[str, Any]] = []
    junit_return_path = None
    try:
        if junit_path.is_file() and junit_path.stat().st_size > 0:
            stats = _parse_junit(junit_path)
            case_details = _parse_junit_cases(junit_path)
            junit_return_path = str(junit_path.relative_to(webtest_root())).replace("\\", "/")
    except (ET.ParseError, ValueError) as exc:
        logger.warning("junit 结果解析失败(执行极可能中断): %s (%s)", junit_path, exc)

    # 原子套件只保留 JUnit 和 Allure 原始结果，统一收尾时再发布公开报告。
    report_path = None
    if junit_return_path is not None and not junit_path.is_file():
        logger.error("JUnit XML 不存在，拒绝登记失效下载路径: %s", junit_path)
        junit_return_path = None

    failed = stats["failures"] + stats["errors"]
    category = _classify_failure(output_text, stats, timed_out, returncode)
    target = f"{project.identifier}|{(base_url or '').rstrip('/') or 'webtest-default'}"
    memory_hint = None
    locator_streak = 0
    if category in _MEMORY_CATEGORIES:
        memory_hint = execution_memory.repeat_hint("web", target, category)
        execution_memory.record_failure("web", target, category, output_text, run_identifier)
    elif category == "locator_assert":
        # 定位失败也入记忆用于连计(成功时 clear_target 会清空),驱动 midscene 兜底阈值
        execution_memory.record_failure("web", target, category, output_text, run_identifier)
        locator_streak = execution_memory.category_count("web", target, category)
    elif category is None:
        execution_memory.clear_target("web", target)
    midscene_hint = None
    if locator_streak >= _LOCATOR_STREAK_TRIGGER:
        midscene_hint = (
            f"已连续 {locator_streak} 次 locator_assert(定位器修复多轮无果):"
            "调用 midscene_web_drive(instruction 用人话描述这一步要做什么,"
            '如「点击右上角登录按钮并完成登录」)用 AI 视觉模型推进/取证,'
            "拿返回的截图与日志把脚本改成真实可用的定位器/断言,"
            "save_web_test_script 更新后复跑;midscene 推进成功同样计修复轮次"
        )
    # An option/import/collection error may produce no JUnit at all. Return its
    # actual pytest diagnostic as a failed run instead of masking it as a
    # selection mismatch. A completed process still has to account for every
    # selected node, including an empty/partial selection result.
    if selected_nodes and returncode == 0 and not timed_out:
        try:
            executed_nodes = [_junit_node_id(case, script_abs) for case in case_details]
        except ValueError as exc:
            raise RuntimeError(f"实际执行 JUnit 缺少可信的脚本内节点，拒绝登记选择结果: {exc}") from exc
        if not junit_return_path or set(executed_nodes) != set(selected_nodes):
            raise RuntimeError(
                f"实际执行用例与已解析选择不一致: requested={sorted(selected_nodes)}, "
                f"actual={executed_nodes}；保留本次 pytest 和 JUnit 证据"
            )

    return {
        "identifier": run_identifier,
        "selection": selection or {"selection_mode": "full_suite", "selected_cases": []},
        "duration_ms": duration_ms,
        "returncode": returncode,
        "timed_out": timed_out,
        "output_text": output_text,
        "stats": stats,
        "case_details": case_details,
        "failed": failed,
        "passed": max(stats["total"] - failed - stats["skipped"], 0),
        "status": "completed" if (returncode == 0 and not timed_out) else "failed",
        "error_message": (
            f"执行超时({timeout}s)\n{output_text}"
            if timed_out
            else _pytest_failure_message(output_text, returncode)
        ),
        "failure_category": category,
        "suggestion": FAILURE_SUGGESTIONS.get(category) if category else None,
        "memory_hint": memory_hint,
        "midscene_hint": midscene_hint,
        "locator_streak": locator_streak,
        "report_path": report_path,
        "junit_path": junit_return_path,
    }


async def recover_web_runs(session=None, *, now=None) -> dict[str, int]:
    """扫描并回收孤立 Web 运行；已有 JUnit 只登记产物，不补造执行统计。"""
    from sqlalchemy import select

    created_session = session is None
    if created_session:
        from deeptutor.testlab_backend.config.database import async_session_factory

        session = async_session_factory()
    try:
        from deeptutor.testlab_backend.models.project import Project

        rows = (await session.execute(
            select(WebTestRun).where(WebTestRun.status == WebTestRunStatus.RUNNING)
        )).scalars().all()
        recovered = 0
        for run in rows:
            reason = recovery_reason(run)
            if reason is None:
                continue
            config = dict(run.execution_config or {})
            project = await session.get(Project, run.project_id)
            junit = (webtest_root() / "allure-reports" / project.identifier
                     / run.identifier / "junit.xml") if project else None
            if junit and junit.is_file():
                try:
                    stats = _parse_junit(junit)
                except (ET.ParseError, ValueError):
                    pass
                else:
                    config["junit_path"] = str(junit.relative_to(webtest_root())).replace("\\", "/")
                    config["recovery_evidence"] = {"complete_junit": True, **stats}
            run.status = "failed"
            run.error_message = f"执行链恢复：{reason}"
            from deeptutor.testlab_backend.services.test_execution_aggregation import (
                _terminal_web_progress,
            )

            previous_steps = list((config.get("progress") or {}).get("completed_steps") or [])
            recovered_at = now or datetime.now(timezone.utc)
            if recovered_at.tzinfo is None:
                recovered_at = recovered_at.replace(tzinfo=timezone.utc)
            config["recovered_at"] = recovered_at.isoformat()
            config["progress"] = _terminal_web_progress(
                run,
                completed_steps=[*previous_steps, "执行链恢复已登记，未生成用例统计"],
                next_step="保留现有产物，核对日志后重新提交一次运行",
            )
            run.execution_config = config
            session.add(run)
            recovered += 1
        if created_session:
            await session.commit()
        return {"scanned": len(rows), "recovered": recovered}
    except Exception:
        if created_session:
            await session.rollback()
        raise
    finally:
        if created_session:
            await session.close()


async def execute_web_suite_impl(
    db: AsyncSession,
    project: Project,
    web_test: WebTest,
    *,
    execution_config: dict | None = None,
) -> dict[str, Any]:
    """单套件同步执行：一个父运行在其原子结果上发布一次公开报告。"""
    cfg = execution_config or {}
    requested_url = cfg.get("base_url") or web_test.base_url
    base_url = normalize_base_url(requested_url) if requested_url else None
    if cfg.get("persist_base_url"):
        if not base_url:
            raise ValueError("持久化执行地址时必须提供有效的 base_url")
        web_test.base_url = base_url
        db.add(web_test)
    script_abs = resolve_script(web_test.script_path)
    if not script_abs:
        return {
            "status": "error",
            "error": f"套件脚本不存在(workspace/webtest 下),请重新生成:{web_test.script_path}",
        }
    try:
        selection = await _resolve_selection(script_abs, cfg)
    except ValueError as exc:
        return {"status": "error", "error": str(exc),
                "selection_mode": cfg.get("selection_mode", "full_suite"),
                "selected_cases": list(((cfg.get("cases") or {}).get("selected_cases") or [])),
                "cases_fabricated": False}

    # 地址先与实际执行配置一起登记。运行中/被中断均不得静默回退到旧地址。
    run_identifier = f"WTR-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{uuid4().hex[:6].upper()}"
    run = WebTestRun(
        project_id=project.id,
        web_test_id=web_test.id,
        identifier=run_identifier,
        status="running",
        execution_config={
            "script_path": web_test.script_path,
            "base_url": base_url,
            "cases": [],
            "headless": bool(cfg.get("headless", True)),
            "timeout": int(cfg.get("timeout", WEB_RUN_TIMEOUT)),
            "owner": _LOCAL_OWNER,
            "owner_started_at": _OWNER_STARTED_AT,
            "execution_started": False,
            **selection,
        },
    )
    db.add(web_test)
    db.add(run)
    await db.commit()
    await db.refresh(run)
    try:
        run.execution_config = {**(run.execution_config or {}), "execution_started": True}
        db.add(run)
        await db.commit()
        executed = await _execute_pytest(
            project,
            script_abs=script_abs,
            base_url=base_url,
            headless=bool(cfg.get("headless", True)),
            timeout=int(cfg.get("timeout", WEB_RUN_TIMEOUT)),
            run_identifier=run_identifier,
            selection=selection,
        )
    except asyncio.CancelledError:
        run.status = "cancelled"
        run.error_message = "执行被运行时取消；已保留本次执行地址和配置，未生成可判定的测试结果。"
        db.add(run)
        await db.commit()
        raise
    except Exception as exc:
        # 进程被杀无法在本进程补写，但 collect/report/commit 等普通异常仍保留
        # 可追溯的失败记录；原异常继续返回给正式执行工具。
        run.status = "failed"
        run.error_message = f"执行链中断: {type(exc).__name__}"
        db.add(run)
        await db.commit()
        raise

    executed["report_path"] = await asyncio.to_thread(
        generate_single_file_report, project.identifier, run_identifier, "webtest"
    )
    run.status = executed["status"]
    run.execution_config = {
        "script_path": web_test.script_path,
        "base_url": base_url,
        "cases": executed["case_details"],
        "headless": bool(cfg.get("headless", True)),
        "timeout": int(cfg.get("timeout", WEB_RUN_TIMEOUT)),
        "owner": _LOCAL_OWNER,
        "owner_started_at": _OWNER_STARTED_AT,
        "execution_started": True,
        **selection,
        **({"failure_category": executed["failure_category"]} if executed["failure_category"] else {}),
        **({"junit_path": executed["junit_path"]} if executed.get("junit_path") else {}),
    }
    run.total_tests = executed["stats"]["total"]
    run.passed_tests = executed["passed"]
    run.failed_tests = executed["failed"]
    run.skipped_tests = executed["stats"]["skipped"]
    run.duration_ms = executed["duration_ms"]
    run.report_path = executed["report_path"]
    run.error_message = executed["error_message"]
    db.add(run)
    await db.commit()
    await db.refresh(run)

    result: dict[str, Any] = {
        "run_id": str(run.id),
        "identifier": run.identifier,
        "status": executed["status"],
        "total": executed["stats"]["total"],
        "passed": executed["passed"],
        "failed": executed["failed"],
        "skipped": executed["stats"]["skipped"],
        "duration_ms": executed["duration_ms"],
        "output_tail": executed["output_text"],
        "base_url": base_url,
        "persisted_base_url": web_test.base_url,
        **selection,
        "report_path": executed["report_path"],
        "junit_path": executed.get("junit_path"),
    }
    if executed["failure_category"]:
        result["failure_category"] = executed["failure_category"]
        result["suggestion"] = executed["suggestion"]
    if executed["memory_hint"]:
        result["memory_hint"] = executed["memory_hint"]
    if executed["midscene_hint"]:
        result["midscene_available"] = True
        result["midscene_hint"] = executed["midscene_hint"]
    if executed["timed_out"]:
        result["error"] = "执行超时"
    return result


async def execute_web_suite(
    db: AsyncSession,
    project: Project,
    web_test: WebTest,
    *,
    execution_config: dict | None = None,
) -> dict[str, Any]:
    """单个套件保留原有同步记录契约；多套件及调度走统一聚合服务。"""
    return await execute_web_suite_impl(
        db, project, web_test, execution_config=execution_config,
    )
