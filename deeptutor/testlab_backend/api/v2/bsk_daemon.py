"""BrowserSkill daemon 控制路由

为何独立成 API：WorkBuddy 沙箱的 Job Object 不允许 breakaway，因而后台起的
bsk daemon 在沙箱里约 10–12 分钟必被 reaper 收割。`/start` 走 scripts/bsk_daemon.py，
其内部用 CREATE_BREAKAWAY_FROM_JOB + DETACHED_PROCESS 起独立 Windows 进程——
但**调用本端点的人必须不在受限 Job 里**（如手起后端的 Terminal、将来
testlab 前端按钮直连本机后端），若还在沙箱/容器里则返回 rc=3 + 引导文案。

后续前端按钮约定：
    POST /api/v2/bsk-daemon/start   启动
    POST /api/v2/bsk-daemon/stop    停止
    POST /api/v2/bsk-daemon/restart 重启
    GET  /api/v2/bsk-daemon/status  状态（含扩展连接数）

启动/停止/重启的 stdout 一并回吐，便于前端 inline 展示错误指引。
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from deeptutor.testlab_backend.api.deps import CurrentUserIdDep

router = APIRouter()

# 脚本与项目根的相对路径：scripts/bsk_daemon.py
_REPO_ROOT = Path(__file__).resolve().parents[4]
_DAEMON_SCRIPT = _REPO_ROOT / "scripts" / "bsk_daemon.py"

# 给子命令的 timeout（秒）。
# start 等待 daemon ready 上限 30s(spawn 失败/lock 冲突时还要轮询回退),所以这套上限
# 给 45s 留 buffer。stop/status 本身很快。
_CMD_TIMEOUT = 45


class DaemonActionResult(BaseModel):
    action: str = Field(description="start / stop / restart")
    returncode: int
    ok: bool
    stdout: str = ""
    stderr: str = ""
    recovery_required: bool = Field(default=False, description="需在独立登录会话运行受支持宿主")
    recovery_command: str = Field(default="", description="受限启动时的本机只读展示命令")


class RuntimeAcceptanceResult(BaseModel):
    status: str = Field(description="passed / failed / running / 尚未执行")
    schema_version: str = ""
    started_at: str = ""
    finished_at: str = ""
    model: str = ""
    project_identifier: str = ""
    run_id: str = ""
    thread_id: str = ""
    run_status: str = ""
    error: str = ""
    failure_stage: str = ""
    browser_acceptance_channel: str = ""
    cancellation_status: str = ""
    evidence_file: str = "data/runtime-acceptance/latest.json"


class DaemonBrowserStatus(BaseModel):
    instance_id: str
    browser_name: str = ""
    browser_version: str = ""
    extension_version: str = ""
    unresponsive: bool = True
    version_skew: bool = False


class DaemonStatusResult(BaseModel):
    alive: bool | None = Field(description="BrowserSkill daemon 已运行；None 表示现有探测无法确认")
    ready: bool = Field(description="daemon 可用且至少一个 Chrome 扩展可操作")
    returncode: int
    stdout: str = ""
    stderr: str = ""
    message: str = ""
    status_error: str = Field(default="", description="状态读取失败，不能据此推断扩展未连接")
    browsers: list[DaemonBrowserStatus] = Field(default_factory=list)


def _status_payload(out: subprocess.CompletedProcess) -> dict:
    """The JSON status flag has no human prefix; accept the legacy last line too."""
    lines = [line.strip() for line in (out.stdout or "").splitlines() if line.strip()]
    for raw in [*reversed(lines), out.stdout or ""]:
        try:
            payload = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(payload, dict):
            return payload
    return {}


def _inherited_ipc_denied(out: subprocess.CompletedProcess, payload: dict) -> bool:
    error = payload.get("status_error")
    diagnostic = "\n".join([
        out.stdout or "", out.stderr or "",
        str(error.get("message") or "") if isinstance(error, dict) else "",
    ]).lower()
    permission = any(text in diagnostic for text in ("access denied", "os error 5", "拒绝访问"))
    return out.returncode != 0 and permission and ("named pipe" in diagnostic or "ipc" in diagnostic)


def _status_reports_missing_daemon(out: subprocess.CompletedProcess, payload: dict) -> bool:
    """Distinguish an explicit daemon-missing reply from an unreadable status."""
    # `bsk status` wraps pipe ACL failures in "ensure daemon is running: ...",
    # but that prefix is not proof the daemon is down. A restricted token can
    # always fail to open the private named pipe even while the daemon serves
    # 52800. Never relay that as a missing/inconsistent daemon diagnosis.
    if _inherited_ipc_denied(out, payload):
        return False
    error = payload.get("status_error")
    message = str(error.get("message") or "") if isinstance(error, dict) else ""
    return out.returncode != 0 and message.strip().casefold().startswith("ensure daemon is running")


# ShellExecuteExW cannot bypass BrowserSkill's private named-pipe ACL.
# Keep the real IPC error visible instead of relaying arbitrary desktop commands.

async def read_browserskill_status() -> DaemonStatusResult:
    """读取 BrowserSkill 结构化状态，只承接本任务可见探索的最低前置能力。

    52800 监听不能证明 Chrome 扩展可用。状态查询禁止自动拉起 daemon，
    也绝不为了恢复连接重启用户正在使用的 Chrome 或 BrowserSkill。
    """
    listening = _daemon_listening()
    # 端口只是辅助索引；它的权限/环境失败不能否决正规的只读状态 IPC。
    if listening.pid is None and not listening.error:
        return DaemonStatusResult(
            alive=False, ready=False, returncode=1,
            stdout="daemon: DOWN (52800 not listening)",
            message="BrowserSkill 未运行，请先启动并连接 Chrome 扩展",
        )
    try:
        out = await asyncio.to_thread(_run_daemon_script, "status", ["--json"])
    except HTTPException as exc:
        detail = str(exc.detail)
        message = (
            f"无法确认 BrowserSkill 状态：{detail}；"
            f"{listening.error or '没有读取到 52800 监听进程'}。"
            "请重试状态查询；不会自动停止或重启浏览器服务"
        )
        return DaemonStatusResult(
            alive=None, ready=False, returncode=2, stderr=detail,
            stdout=listening.error,
            message=message, status_error="；".join(filter(None, [listening.error, detail])),
        )
    payload = _status_payload(out)
    # A private named-pipe permission error is an infrastructure result, not
    # proof that the daemon or extension is absent. Do not bypass its ACL.
    status_error = payload.get("status_error")
    error_text = ""
    if isinstance(status_error, dict):
        error_text = str(status_error.get("message") or "BrowserSkill 状态读取失败")
    elif out.returncode != 0:
        error_text = (out.stderr or "").strip() or "BrowserSkill 状态读取失败，未获得有效 JSON"
    if error_text:
        diagnostics = "；".join(filter(None, [error_text, listening.error]))
        if _status_reports_missing_daemon(out, payload):
            if listening.pid is None:
                return DaemonStatusResult(
                    alive=False, ready=False, returncode=out.returncode,
                    stdout="daemon: DOWN (bsk status 明确报告未运行；52800 监听未确认)\n" + (out.stdout or ""),
                    stderr=out.stderr or "",
                    message=f"BrowserSkill 未运行：{error_text}。请先启动并连接 Chrome 扩展；不会自动停止或重启浏览器服务",
                    status_error=diagnostics, browsers=[],
                )
            return DaemonStatusResult(
                alive=None, ready=False, returncode=out.returncode,
                stdout=f"daemon: UNKNOWN pid={listening.pid} (52800 已监听，但 bsk status 报告未运行)\n" + (out.stdout or ""),
                stderr=out.stderr or "",
                message=(
                    f"BrowserSkill 状态不一致：52800 监听进程为 {listening.pid}，"
                    "但 bsk status 报告 daemon 未运行。请重试状态查询；不会自动停止或重启浏览器服务"
                ),
                status_error=diagnostics, browsers=[],
            )
        if listening.pid is None:
            return DaemonStatusResult(
                alive=None, ready=False, returncode=out.returncode,
                stdout="daemon: UNKNOWN (52800 监听未确认)\n" + (out.stdout or ""),
                stderr=out.stderr or "",
                message=f"无法确认 BrowserSkill 是否已运行：{error_text}。请重试状态查询；不会自动停止或重启浏览器服务",
                status_error=diagnostics, browsers=[],
            )
    browsers = []
    for item in payload.get("browsers") or []:
        if not isinstance(item, dict) or not item.get("instance_id"):
            continue
        browsers.append(DaemonBrowserStatus(
            instance_id=str(item["instance_id"]),
            browser_name=str(item.get("browser_name") or ""),
            browser_version=str(item.get("browser_version") or ""),
            extension_version=str(item.get("extension_version") or ""),
            unresponsive=bool(item.get("unresponsive", True)),
            version_skew=bool(item.get("version_skew", False)),
        ))
    usable = next((browser for browser in browsers if not browser.unresponsive), None)
    ready = out.returncode == 0 and usable is not None
    if ready and usable.version_skew:
        message = "Chrome 扩展已连接，版本存在偏差，仍需受控页面验证"
    elif ready:
        message = "BrowserSkill daemon 与 Chrome 扩展已就绪"
    elif error_text:
        # Never turn an unreadable status into the actionable but incorrect
        # claim that the user's extension is disconnected.
        message = f"BrowserSkill 已运行，但状态读取失败：{error_text}。请重试状态查询；不会自动停止或重启浏览器服务"
    elif not browsers:
        message = "BrowserSkill 已运行，但 Chrome 扩展未连接。请连接 Chrome 扩展后重试状态查询"
    else:
        message = "Chrome 扩展已连接但当前失去响应，请检查扩展后重试状态查询"
    evidence = "52800 listen" if listening.pid is not None else "bsk status confirmed; 52800 监听未确认"
    return DaemonStatusResult(
        alive=True, ready=ready, returncode=out.returncode,
        stdout=f"daemon: UP pid={listening.pid or payload.get('pid') or 'unknown'} ({evidence})\n" + (out.stdout or ""),
        stderr=out.stderr or "", message=message, status_error=error_text, browsers=browsers,
    )


async def require_browserskill_ready(wait_timeout: float = 0.0) -> DaemonStatusResult:
    """Bound read of a just-launched extension; never starts a daemon or browser."""
    deadline = asyncio.get_running_loop().time() + max(0.0, wait_timeout)
    while True:
        status = await read_browserskill_status()
        if status.ready:
            return status
        if asyncio.get_running_loop().time() >= deadline:
            raise HTTPException(503, status.message)
        await asyncio.sleep(0.5)


def _run_daemon_script(action: str, extra: list[str] | None = None) -> subprocess.CompletedProcess:
    if not _DAEMON_SCRIPT.exists():
        raise HTTPException(500, f"找不到脚本: {_DAEMON_SCRIPT}")
    cmd = [sys.executable, str(_DAEMON_SCRIPT), action]
    if extra:
        cmd.extend(extra)
    try:
        # 控制进程可能因宿主环境返回非零；状态与动作都要把 stdout/stderr 带给调用方。
        # text=True + encoding="utf-8" + errors="replace" 避免子进程打印 GBK
        # (如 taskkill 的中文输出) 时 decoding 爆掉。
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_CMD_TIMEOUT,
            check=False,
        )
        return result
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(504, f"{action} 超过 {_CMD_TIMEOUT}s 未返回") from exc
    except OSError as exc:
        detail = exc.strerror or str(exc)
        raise HTTPException(500, f"{action} 控制脚本无法执行（{type(exc).__name__}: {detail}）") from exc


class DaemonListeningResult(NamedTuple):
    """A failed probe is not evidence that the daemon has stopped."""

    pid: int | None = None
    error: str = ""


def _daemon_listening() -> DaemonListeningResult:
    """Read the listener PID, preserving an unavailable probe as a diagnosis.

    The raw IPC query still verifies the extension below. Neither a listening
    port nor a successful PowerShell invocation can replace that verification.
    """
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "$c = Get-NetTCPConnection -LocalPort 52800 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1; if ($c) { $c.OwningProcess }"],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except OSError as error:
        return DaemonListeningResult(
            error=f"PowerShell 监听探测不可用：{error.strerror or error}",
        )
    except subprocess.TimeoutExpired:
        return DaemonListeningResult(error="PowerShell 监听探测超过 5 秒")
    if out.returncode != 0:
        detail = (out.stderr or out.stdout or "").strip().splitlines()
        return DaemonListeningResult(error=(
            "PowerShell 监听探测失败"
            + (f"：{detail[-1][:500]}" if detail else f"（退出码 {out.returncode}）")
        ))
    lines = [line.strip() for line in (out.stdout or "").splitlines() if line.strip()]
    if not lines:
        return DaemonListeningResult()
    try:
        pid = int(lines[-1])
    except ValueError:
        return DaemonListeningResult(error="PowerShell 监听探测返回了无效进程标识")
    if pid <= 0:
        return DaemonListeningResult(error="PowerShell 监听探测返回了无效进程标识")
    return DaemonListeningResult(pid=pid)


def read_runtime_acceptance() -> RuntimeAcceptanceResult:
    """Read the completed real worker run; never launch work from a status GET."""
    path = _REPO_ROOT / "data" / "runtime-acceptance" / "latest.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return RuntimeAcceptanceResult(status="尚未执行")
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
        return RuntimeAcceptanceResult(status="failed", error=f"验收证据不可读: {exc}")
    if not isinstance(payload, dict) or payload.get("schema_version") != "testlab-runtime-acceptance/v1":
        return RuntimeAcceptanceResult(status="failed", error="验收证据版本未知，请重新执行受控验收")
    allowed = {name: payload.get(name, "") for name in RuntimeAcceptanceResult.model_fields}
    allowed["status"] = payload.get("status") if payload.get("status") in {"passed", "failed", "running"} else "failed"
    if allowed["status"] == "running":
        try:
            started = datetime.fromisoformat(str(payload.get("started_at") or ""))
        except ValueError:
            started = None
        if started is None or started.tzinfo is None or (
            datetime.now(timezone.utc) - started
        ).total_seconds() > 420:
            allowed["status"] = "failed"
            allowed["error"] = "验收证据长时间停留在运行中；请核对原始 run 与执行进程，不自动启动重跑"
            allowed["failure_stage"] = "incomplete_execution"
    elif allowed["status"] == "failed" and not allowed.get("error"):
        allowed["error"] = "真实验收结果不完整"
    cancellation = payload.get("cancellation")
    if isinstance(cancellation, dict):
        allowed["cancellation_status"] = str(cancellation.get("status") or "")
    return RuntimeAcceptanceResult(**allowed)


@router.get("/runtime-acceptance", response_model=RuntimeAcceptanceResult)
async def runtime_acceptance(_: CurrentUserIdDep):
    return read_runtime_acceptance()


_ACCEPTANCE_LOCK = threading.Lock()
_ACCEPTANCE_FILE_LOCK = _REPO_ROOT / "data" / "runtime-acceptance" / "execution.lock"


def _acceptance_process_lock():
    """One explicit run across all backend processes, not just the current API instance."""
    import msvcrt

    _ACCEPTANCE_FILE_LOCK.parent.mkdir(parents=True, exist_ok=True)
    handle = _ACCEPTANCE_FILE_LOCK.open("a+b")
    try:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        handle.close()
        return None
    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()).encode("ascii"))
    handle.flush()
    return handle


def _release_acceptance_process_lock(handle) -> None:
    import msvcrt

    if handle is None:
        return
    handle.seek(0)
    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    handle.close()


def _acceptance_command() -> list[str]:
    from deeptutor.runtime.source_python import source_python_command

    return source_python_command(_REPO_ROOT, [str(_REPO_ROOT / "scripts" / "testlab_acceptance.py")])


async def _wait_acceptance_process(process: asyncio.subprocess.Process):
    """Timeout cannot orphan a second model/browser acceptance invocation."""
    try:
        _out, err = await asyncio.wait_for(process.communicate(), timeout=390)
        return process.returncode, err.decode("utf-8", errors="replace")[-1500:]
    except TimeoutError as exc:
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=5)
        except TimeoutError:
            process.kill()
            await process.wait()
        raise HTTPException(
            504, "验收进程超过时限已结束；原 run 的中断及清理结果请看证据，未自动重跑",
        ) from exc


@router.post("/runtime-acceptance/run", response_model=RuntimeAcceptanceResult)
async def run_runtime_acceptance(_: CurrentUserIdDep):
    """Explicit operator-triggered real run, never a side effect of health/status."""
    if not _ACCEPTANCE_LOCK.acquire(blocking=False):
        raise HTTPException(409, "真实业务验收已在运行，请查看同一份证据状态")
    process_lock = None
    process = None
    try:
        process_lock = await asyncio.to_thread(_acceptance_process_lock)
        if process_lock is None:
            raise HTTPException(409, "另一后端进程正在执行真实业务验收，请查看同一份证据状态")
        latest = read_runtime_acceptance()
        if latest.status == "running":
            raise HTTPException(409, "已存在尚未过期的验收证据，请先核对原始运行状态")
        status = await read_browserskill_status()
        if not status.ready:
            raise HTTPException(409, "浏览器与扩展尚未就绪，未创建业务验收任务")
        process = await asyncio.create_subprocess_exec(
            *_acceptance_command(), cwd=_REPO_ROOT,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        returncode, stderr = await _wait_acceptance_process(process)
        payload = read_runtime_acceptance()
        if returncode != 0 and payload.status != "failed":
            payload.status = "failed"
            payload.error = stderr or "真实验收进程未完成且没有有效证据"
            payload.failure_stage = "worker_process"
        return payload
    finally:
        # The timeout helper always reaps its child before releasing the lock.
        if process is not None and process.returncode is None:
            process.kill()
            await process.wait()
        await asyncio.to_thread(_release_acceptance_process_lock, process_lock)
        _ACCEPTANCE_LOCK.release()


@router.post("/start", response_model=DaemonActionResult)
async def start_daemon(_: CurrentUserIdDep):
    """start：在调用者（必须是非 WorkBuddy 的进程树）里 detached 启动 bsk daemon。

    若后端本身跑在 WorkBuddy 沙箱里，会返回 rc=3 + 引导文案，此时前端应提示
    用户改用桌面 start-bsk-daemon.bat 或独立 PowerShell 跑 `python scripts/bsk_daemon.py start`。
    """
    if os.environ.get("TESTLAB_EXTERNAL_MANAGEMENT") == "1":
        return DaemonActionResult(
            action="start", returncode=3, ok=False, recovery_required=True,
            stdout="当前受限后端未获 daemon 创建权限，不再重复执行必然失败的 detached 启动。",
            recovery_command="python scripts/hosted_testlab.py start daemon",
        )
    try:
        out = _run_daemon_script("start")
    except HTTPException as exc:
        # Action failures remain parseable by the UI; the global error boundary
        # cannot erase the controller's original diagnostic and return code.
        return DaemonActionResult(
            action="start", returncode=1, ok=False,
            stderr=str(exc.detail),
            recovery_required=exc.status_code in {500, 504},
            recovery_command="python scripts/hosted_testlab.py start daemon",
        )
    return DaemonActionResult(
        action="start",
        returncode=out.returncode,
        ok=out.returncode == 0,
        stdout=out.stdout,
        stderr=out.stderr,
        recovery_required=out.returncode in {3, 4},
        recovery_command="python scripts/hosted_testlab.py start daemon",
    )


@router.post("/stop", response_model=DaemonActionResult)
async def stop_daemon(_: CurrentUserIdDep):
    """stop：taskkill /T /F 终止 daemon 进程树；正常返回 rc=0。"""
    out = _run_daemon_script("stop")
    return DaemonActionResult(
        action="stop",
        returncode=out.returncode,
        ok=out.returncode == 0,
        stdout=out.stdout,
        stderr=out.stderr,
    )


@router.post("/restart", response_model=DaemonActionResult)
async def restart_daemon(_: CurrentUserIdDep):
    """restart：先 stop 再 start。"""
    out = _run_daemon_script("restart")
    return DaemonActionResult(
        action="restart",
        returncode=out.returncode,
        ok=out.returncode == 0,
        stdout=out.stdout,
        stderr=out.stderr,
    )


@router.get("/status", response_model=DaemonStatusResult)
async def daemon_status(_: CurrentUserIdDep):
    """端口仅代表 daemon 存活；可见探索必须同时有可操作的 Chrome 扩展。"""
    return await read_browserskill_status()
