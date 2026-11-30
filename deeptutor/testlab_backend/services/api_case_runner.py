"""
API 用例脚本执行器

抽自 api_case_gen 路由,供 REST(run_api_case)与 agent 工具(run_api_cases)共用:
跑 workspace/apitest 下的 pytest 脚本、解析 junit、写 APITestRun。
可预期错误(缺脚本/超时)以 dict 返回,不抛 HTTP 异常。

子进程用同步 subprocess.run 包在 asyncio.to_thread 里:Windows 下
langgraph server 的事件循环不支持 asyncio.create_subprocess_exec。

每次执行使用独立的 alluredir(allure-results/{项目}/{运行标识}),并生成
单文件 allure HTML 报告存入 APITestRun.report_path;逐用例结果(状态/时长/
失败信息)从 junit 提取,存 execution_config.cases 供报告页详情展示。
"""

import asyncio
import hashlib
import logging
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.config.settings import settings
from deeptutor.testlab_backend.models.api_case import APICase
from deeptutor.testlab_backend.models.api_test import APITest, APITestRun
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.services.allure_report import generate_single_file_report, run_results_dir
from deeptutor.testlab_backend.services import execution_memory
from deeptutor.testlab_backend.services.api_case_pipeline import _APITEST_ROOT

CASE_RUN_TIMEOUT = 120


def build_pytest_env(project_identifier: str) -> dict[str, str]:
    """pytest 子进程环境:继承当前进程 + 平台数据集读取所需变量。

    - APITEST_PLATFORM_URL/TOKEN:utils.data_loader.load_platform_dataset 的取数通道
    - APITEST_PROJECT_IDENTIFIER:数据集按项目隔离,定位默认项目
    - APITEST_ENV_DATASET(若配置):base_url 允许从该数据集 url 字段回退
    已存在的环境键不覆盖(保留调用方显式设置)。
    """
    env = os.environ.copy()
    env.setdefault("APITEST_PLATFORM_URL", settings.platform_rest_url)
    env.setdefault("APITEST_PLATFORM_TOKEN", settings.internal_api_token or "")
    env.setdefault("APITEST_PROJECT_IDENTIFIER", project_identifier)
    if settings.apitest_env_dataset:
        env.setdefault("APITEST_ENV_DATASET", settings.apitest_env_dataset)
    return env

# 对话途径执行的脚本锚定到自动创建的 APITest 行,标记于 test_config.source
_CHAT_SOURCE_TAG = "chat"

_CASE_DETAIL_MSG_LIMIT = 2000

# 环境类根因入失败场景记忆(脚本类失败走自愈流程不入记忆,见 execution_memory 模块说明)
_MEMORY_CATEGORIES = {"service_unreachable", "env_config", "auth"}

# ---- 失败分类:agent 自愈流程按类别决定修复策略 ----

FAILURE_SUGGESTIONS = {
    "service_unreachable": "被测服务不可达(连接被拒/无法建立连接):不要改脚本空耗,先确认服务是否启动、BASE_URL 是否指向正确环境,修复环境后再复跑",
    "env_config": "环境配置问题(APITEST_BASE_URL 等未配置/指向错误环境):先用 check_api_test_env 预检确认,修正配置后复跑",
    "auth": "鉴权失败(401/403):检查 APITEST_LOGIN_PATH/APITEST_USERNAME/APITEST_TOKEN_PREFIX 等配置;若只是脚本夹具用法错误,可带 fix_hint 重新生成后复跑",
    "assertion": "断言失败(响应与预期不符):用 regenerate_api_case_script 带 fix_hint 修复脚本预期后复跑",
    "script_error": "脚本错误(语法/导入/收集失败):用 regenerate_api_case_script 带 fix_hint 修复后复跑",
    "timeout": f"执行超时({CASE_RUN_TIMEOUT}s):服务响应慢或脚本内死等;看输出判断,脚本问题可修复复跑,服务问题如实报告",
    "unknown": "未分类失败:阅读 error_message 后自行判断,无法判断就如实报告用户",
}


def _classify_failure(output_text: str, stats: dict[str, Any], timed_out: bool, returncode: int) -> str | None:
    """按 pytest 输出特征把失败归类,返回 FAILURE_SUGGESTIONS 的键;成功返回 None。"""
    if not timed_out and returncode == 0 and stats["failures"] + stats["errors"] == 0:
        return None
    if timed_out:
        return "timeout"
    text = output_text or ""
    if "APITEST_BASE_URL" in text or "APITEST_LOGIN_PATH" in text:
        return "env_config"
    if (
        "ConnectionRefusedError" in text
        or "Failed to establish a new connection" in text
        or "Max retries exceeded" in text
        or "ConnectTimeoutError" in text
        or "ConnectTimeout" in text
    ):
        return "service_unreachable"
    if any(
        k in text
        for k in ("SyntaxError", "IndentationError", "ImportError", "ModuleNotFoundError", "NameError", "ERROR collecting")
    ):
        return "script_error"
    if "401" in text or "403" in text or "Unauthorized" in text or "Forbidden" in text:
        return "auth"
    if stats["failures"] > 0 or "AssertionError" in text or "assert" in text.lower():
        return "assertion"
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
    """逐用例提取执行详情,供报告页展示失败原因。"""
    tree = ET.parse(junit_path)
    root = tree.getroot()
    cases: list[dict[str, Any]] = []
    for tc in root.iter("testcase"):
        item: dict[str, Any] = {
            "name": tc.get("name") or "",
            "classname": tc.get("classname") or "",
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


async def _execute_pytest(
    project: Project, *, script_abs: Path, timeout: int = CASE_RUN_TIMEOUT
) -> dict[str, Any]:
    """跑 pytest 并收集 junit/allure 产物(不写库,供各执行入口共用)。"""
    started = datetime.now(timezone.utc)
    run_identifier = f"ATR-{started.strftime('%Y%m%d')}-{uuid4().hex[:6].upper()}"
    allure_dir = run_results_dir(project.identifier, run_identifier)
    allure_dir.mkdir(parents=True, exist_ok=True)
    junit_path = allure_dir.parent.parent / "allure-reports" / project.identifier / run_identifier / "junit.xml"
    junit_path.parent.mkdir(parents=True, exist_ok=True)

    cmd = [
        sys.executable, "-m", "pytest", str(script_abs),
        "-q", "--tb=short",
        f"--junitxml={junit_path}",
        f"--alluredir={allure_dir}",
    ]
    timed_out = False
    output = b""
    returncode = -1
    # 与 Web 共用进程所有权/超时/递归回收，父任务取消时不能遗留 pytest 子树。
    from deeptutor.testlab_backend.services.web_case_runner import _run_pytest_process

    cancel = __import__("threading").Event()
    current = asyncio.current_task()
    completed = False
    cancellation_callback = lambda _task: None if completed else cancel.set()
    if current is not None:
        current.add_done_callback(cancellation_callback)
    task = asyncio.create_task(asyncio.to_thread(
        _run_pytest_process, cmd, cwd=_APITEST_ROOT,
        env={**build_pytest_env(project.identifier), "PYTHONUNBUFFERED": "1"},
        temp_dir=allure_dir, timeout=timeout, cancel=cancel,
    ))
    try:
        returncode, timed_out = await asyncio.shield(task)
    except asyncio.CancelledError:
        cancel.set()
        cleanup = await asyncio.gather(task, return_exceptions=True)
        if cleanup and not isinstance(cleanup[0], asyncio.CancelledError):
            raise RuntimeError("取消后的 API pytest 进程树回收失败") from cleanup[0]
        raise
    finally:
        completed = True
        if current is not None:
            current.remove_done_callback(cancellation_callback)
    duration_ms = int((datetime.now(timezone.utc) - started).total_seconds() * 1000)
    output = (allure_dir / "pytest-output.log").read_bytes()[-16000:] if (allure_dir / "pytest-output.log").is_file() else b""
    output_text = output.decode("utf-8", errors="replace")[-3000:] if output else ""

    # mkstemp 预建的是 0 字节文件:pytest 超时/中断被杀时 junit 永远不会写入,
    # 直接 ET.parse 会抛 ParseError 吞掉真正的死因(与 web_case_runner 同修)。
    stats = {"total": 0, "failures": 0, "errors": 0, "skipped": 0, "time": 0.0}
    case_details: list[dict[str, Any]] = []
    try:
        if junit_path.exists() and junit_path.stat().st_size > 0:
            stats = _parse_junit(junit_path)
            case_details = _parse_junit_cases(junit_path)
    except ET.ParseError as exc:
        logging.getLogger(__name__).warning("junit 结果解析失败(执行极可能中断): %s (%s)", junit_path, exc)
    junit_return_path = None
    if junit_path.is_file() and case_details:
        junit_return_path = f"allure-reports/{project.identifier}/{run_identifier}/junit.xml"

    # 原子执行只保留原始 Allure；单用例对话/直接运行由收尾函数发布，
    # 场景及批量由聚合服务统一发布一次。
    report_path = None

    failed = stats["failures"] + stats["errors"]
    category = _classify_failure(output_text, stats, timed_out, returncode)
    target = f"{project.identifier}|{(os.environ.get('APITEST_BASE_URL') or 'apitest-default').rstrip('/')}"
    memory_hint = None
    if category in _MEMORY_CATEGORIES:
        memory_hint = execution_memory.repeat_hint("api", target, category)
        execution_memory.record_failure("api", target, category, output_text, run_identifier)
    elif category is None:
        execution_memory.clear_target("api", target)
    return {
        "identifier": run_identifier,
        "duration_ms": duration_ms,
        "returncode": returncode,
        "timed_out": timed_out,
        "output_text": output_text,
        "stats": stats,
        "case_details": case_details,
        "failed": failed,
        "passed": max(stats["total"] - failed - stats["skipped"], 0),
        "status": "completed" if (returncode == 0 and not timed_out) else "failed",
        "failure_category": category,
        "memory_hint": memory_hint,
        "error_message": (
            f"执行超时({timeout}s)\n{output_text}"
            if timed_out
            else (output_text if returncode != 0 else None)
        ),
        "report_path": report_path,
        "junit_path": junit_return_path,
    }


def _persist_run(
    db: AsyncSession,
    project: Project,
    *,
    api_test_id,
    executed: dict[str, Any],
    execution_config: dict[str, Any],
) -> APITestRun:
    run = APITestRun(
        project_id=project.id,
        api_test_id=api_test_id,
        identifier=executed["identifier"],
        status=executed["status"],
        execution_config=execution_config,
        total_tests=executed["stats"]["total"],
        passed_tests=executed["passed"],
        failed_tests=executed["failed"],
        skipped_tests=executed["stats"]["skipped"],
        duration_ms=executed["duration_ms"],
        report_path=executed["report_path"],
        error_message=executed["error_message"],
    )
    db.add(run)
    return run


def _run_result(run: APITestRun, executed: dict[str, Any]) -> dict[str, Any]:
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
        "report_path": executed["report_path"],
    }
    if executed["failure_category"]:
        result["failure_category"] = executed["failure_category"]
        result["suggestion"] = FAILURE_SUGGESTIONS.get(executed["failure_category"])
    if executed["memory_hint"]:
        result["memory_hint"] = executed["memory_hint"]
    if executed["timed_out"]:
        result["error"] = f"执行超时({CASE_RUN_TIMEOUT}s)"
    return result


async def execute_case_script(
    db: AsyncSession, project: Project, case: APICase
) -> dict[str, Any]:
    """执行单条用例脚本并落库运行记录。"""
    if not case.script_path or not case.api_test_id:
        return {"case_no": case.case_no, "status": "error", "error": "该用例暂无脚本,请先生成"}
    script_abs = _APITEST_ROOT / case.script_path
    if not script_abs.exists():
        return {"case_no": case.case_no, "status": "error", "error": "脚本文件不存在,请重新生成"}

    executed = await _execute_pytest(project, script_abs=script_abs)
    executed["report_path"] = await asyncio.to_thread(
        generate_single_file_report, project.identifier, executed["identifier"]
    )
    run = _persist_run(
        db,
        project,
        api_test_id=case.api_test_id,
        executed=executed,
        execution_config={
            "case_no": case.case_no,
            "script_path": case.script_path,
            "cases": executed["case_details"],
            "failure_category": executed["failure_category"],
        },
    )
    await db.commit()

    return {"case_no": case.case_no, **_run_result(run, executed)}


def _rel_script_path(script_abs: Path) -> str:
    try:
        return script_abs.resolve().relative_to(_APITEST_ROOT.resolve()).as_posix()
    except ValueError:
        return str(script_abs)


async def _get_or_create_chat_api_test(
    db: AsyncSession, project: Project, script_abs: Path
) -> APITest:
    """对话执行的脚本没有用例库条目,按路径锚定/懒建 APITest 行作为运行记录的归属。"""
    rel = _rel_script_path(script_abs)
    row = (
        await db.execute(
            select(APITest).where(
                APITest.project_id == project.id,
                APITest.script_path.in_([str(script_abs), script_abs.as_posix(), rel]),
            )
        )
    ).scalars().first()
    if row:
        return row

    stem = script_abs.stem if script_abs.is_file() else script_abs.name
    slug = re.sub(r"[^a-zA-Z0-9_]+", "_", stem).strip("_").lower() or "script"
    if script_abs.is_dir():
        slug = f"dir_{slug or 'all'}"
    identifier = f"{project.identifier}-CHAT-{slug.upper()}"[:50]
    api_test = APITest(
        project_id=project.id,
        identifier=identifier,
        name=f"对话执行 {stem}",
        description=f"AI 助手对话中执行的脚本(自动登记),路径 {rel}",
        script_path=str(script_abs),
        script_format="pytest",
        script_language="python",
        test_config={"source": _CHAT_SOURCE_TAG, "path": rel},
        generated_by_agent="api_agent_chat",
        generation_params=None,
        total_endpoints=0,
        total_scenarios=0,
    )
    db.add(api_test)
    try:
        await db.flush()
    except IntegrityError:
        # identifier 冲突(不同文件同名): 追加路径哈希后重试一次
        await db.rollback()
        api_test.identifier = (
            f"{identifier.rstrip('-')}-{hashlib.sha1(rel.encode()).hexdigest()[:6].upper()}"
        )[:50]
        db.add(api_test)
        await db.flush()
    return api_test


async def record_chat_script_run(
    db: AsyncSession,
    project: Project,
    *,
    script_abs: Path,
    timeout: int = CASE_RUN_TIMEOUT,
) -> dict[str, Any]:
    """对话途径(run_tests/execute_api_script)执行脚本:锚定 APITest 行并落 APITestRun。"""
    script_abs = script_abs.resolve()
    if not script_abs.exists():
        return {"status": "error", "error": f"脚本路径不存在: {script_abs}"}

    api_test = await _get_or_create_chat_api_test(db, project, script_abs)
    executed = await _execute_pytest(project, script_abs=script_abs, timeout=timeout)
    executed["report_path"] = await asyncio.to_thread(
        generate_single_file_report, project.identifier, executed["identifier"]
    )
    run = _persist_run(
        db,
        project,
        api_test_id=api_test.id,
        executed=executed,
        execution_config={
            "source": _CHAT_SOURCE_TAG,
            "script_path": _rel_script_path(script_abs),
            "cases": executed["case_details"],
            "failure_category": executed["failure_category"],
        },
    )
    await db.commit()

    return _run_result(run, executed)
