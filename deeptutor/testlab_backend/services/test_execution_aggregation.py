"""Web/API 场景执行的一致性边界：一次选择 = 一条运行 = 一次报告发布。

调用者在创建父运行前展开场景与脚本，本服务只保留普通字典快照，后台
不持有请求 session。原子 pytest 不写公开运行，生成报告只在全部收尾后执行。
"""

import asyncio
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4
import xml.etree.ElementTree as ET
from copy import deepcopy

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.models.api_test import APITestRun
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.web_test import WebTestRun

logger = logging.getLogger(__name__)
_ACTIVE: dict[str, asyncio.Task] = {}
_CLEANUP: dict[str, asyncio.Task] = {}
_CANCEL_HOOKS: dict[str, Any] = {}


def _identifier(prefix: str) -> str:
    return f"{prefix}-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{uuid4().hex[:6].upper()}"


def _stats(items: list[dict[str, Any]]) -> dict[str, int]:
    return {
        "total": sum(int(x.get("total") or 0) for x in items),
        "passed": sum(int(x.get("passed") or 0) for x in items),
        "failed": sum(int(x.get("failed") or 0) for x in items),
        "skipped": sum(int(x.get("skipped") or 0) for x in items),
        # 子任务并行时记录真实批次 wall time，而不是把子时长重复相加。
        "duration_ms": max((int(x.get("duration_ms") or 0) for x in items), default=0),
    }


def _normal_item(meta: dict[str, Any], raw: dict[str, Any]) -> dict[str, Any]:
    stats = raw.get("stats") or {}
    result = {
        **meta,
        "id": raw.get("identifier") or _identifier("SUB"),
        "result_identifier": raw.get("identifier"),
        "status": raw.get("status") or "failed",
        "total": int(stats.get("total") or raw.get("total") or 0),
        "passed": int(raw.get("passed") or 0),
        "failed": int(raw.get("failed") or 0),
        "skipped": int(stats.get("skipped") or raw.get("skipped") or 0),
        "duration_ms": int(raw.get("duration_ms") or 0),
        "cases": [{**meta, **case} for case in raw.get("case_details", raw.get("cases", []))],
        "error_message": raw.get("error_message"),
        "output_tail": raw.get("output_text", ""),
        "failure_category": raw.get("failure_category"),
        "junit_path": raw.get("junit_path"),
        "timed_out": bool(raw.get("timed_out")),
        "returncode": raw.get("returncode"),
        "report_path": raw.get("report_path"),
        "_report_dir": raw.get("_report_dir"),
    }
    if result["failed"] or result["timed_out"]:
        result["status"] = "failed"
    return result


async def _bounded_runner(limit: int, entries: list[tuple[dict, Any]], on_result=None) -> list[dict]:
    semaphore = asyncio.Semaphore(max(1, min(limit, 20)))

    async def invoke(meta, operation):
        async with semaphore:
            try:
                item = _normal_item(meta, await operation())
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("原子执行失败 %s", meta.get("name"))
                message = f"{type(exc).__name__}: {exc}"
                item = _normal_item(meta, {
                    "status": "failed", "failed": 1, "total": 1, "error_message": message,
                    "case_details": [{"name": meta.get("name") or meta.get("scenario_name") or "原子执行",
                                      "status": "failed", "message": message}],
                })
            # Android 取消时须保留已经实际完成的原子结果，不能把整批改写成未执行。
            if on_result is not None:
                on_result(item)
            return item

    return list(await asyncio.gather(*(invoke(meta, operation) for meta, operation in entries)))


def _round_stats(stats: dict, started) -> dict:
    return {**stats, "duration_ms": int((datetime.now(timezone.utc) - started).total_seconds() * 1000)}


def _unexecuted(meta: dict[str, Any], message: str) -> dict[str, Any]:
    """缺少脚本不是零条用例的成功；保留可核对的跳过明细。"""
    name = meta.get("scenario_name") or meta.get("name") or "未命名场景"
    return _normal_item(meta, {
        "status": "skipped", "skipped": 1, "total": 1,
        "case_details": [{"name": name, "status": "skipped", "message": message}],
        "error_message": message,
    })


def _junit(project_identifier: str, identifier: str, items: list[dict], kind: str) -> str | None:
    """把每个原子 XML 的 testcase 原样保留在唯一父 JUnit 中。"""
    from deeptutor.testlab_backend.services import allure_report

    root = ET.Element("testsuites")
    counters = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    elapsed = 0.0
    for item in items:
        path_value = item.pop("_junit_abs", None)
        if not path_value:
            continue
        try:
            original = ET.parse(path_value).getroot()
        except (OSError, ET.ParseError) as exc:
            logger.warning("原子 JUnit 不完整，不登记伪结果: %s (%s)", path_value, exc)
            continue
        for suite in ([original] if original.tag == "testsuite" else original.findall("testsuite")):
            suite.set("name", f"{item.get('scenario_name') or item.get('name')}/{suite.get('name', '')}")
            for key in counters:
                counters[key] += int(suite.get(key, 0))
            elapsed += float(suite.get("time", 0) or 0)
            root.append(suite)
    if not len(root):
        return None
    for key, value in counters.items():
        root.set(key, str(value))
    root.set("time", str(elapsed))
    output = allure_report._root(kind) / "allure-reports" / project_identifier / identifier
    output.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(root).write(output / "junit.xml", encoding="utf-8", xml_declaration=True)
    return f"allure-reports/{project_identifier}/{identifier}/junit.xml"


def _terminal_web_progress(
    run: WebTestRun, *, completed_steps: list[str] | None = None, next_step: str | None = None,
) -> dict[str, Any]:
    """Keep completed evidence, but never leave a terminal run's phase/current step running."""
    config = dict(run.execution_config or {})
    previous = config.get("progress") or {}
    return {
        **previous,
        "phase": run.status,
        "completed_steps": (
            completed_steps if completed_steps is not None
            else list(previous.get("completed_steps") or ["运行已结案并写入数据库"])
        ),
        "current_step": None,
        "blocking_issue": run.error_message,
        "next_step": next_step or "读取阻塞原因和实际失败项，修复后重新验收；禁止重复提交同一运行",
    }


async def _finalise(run_id: UUID, factory, project_id: UUID, kind: str, items: list[dict], started) -> None:
    from deeptutor.testlab_backend.services.allure_report import generate_single_file_report

    model = WebTestRun if kind == "webtest" else APITestRun
    async with factory() as session:
        run = await session.get(model, run_id)
        project = await session.get(Project, project_id)
        if not run or not project:
            return
        config = dict(run.execution_config or {})
        if kind == "webtest":
            config["progress"] = {
                "phase": "reporting",
                "completed_steps": ["后台 pytest 执行已结束，正在汇总真实结果"],
                "current_step": "生成公开报告并保存逐用例结果",
                "blocking_issue": None,
            }
            run.execution_config = config
            session.add(run)
            await session.commit()
            # Detach later report/result mutations from the ORM-held checkpoint;
            # otherwise the final assignment can compare equal and emit no UPDATE.
            config = deepcopy(config)
        executions = [execution for group in items for execution in group.get("executions", [group])]
        if kind != "apitest" or any(x.get("_junit_abs") for x in executions):
            junit = await asyncio.to_thread(_junit, project.identifier, run.identifier, deepcopy(executions), kind)
        else:
            junit = None
        if junit:
            config["junit_path"] = junit
        children = [x["result_identifier"] for x in executions
                    if x.get("result_identifier") and x.get("status") != "skipped"]
        # 这是整次操作唯一一次公开 Allure 发布；失败子项也有结果用于诊断。
        report = await asyncio.to_thread(
            generate_single_file_report, project.identifier, run.identifier, kind,
            result_run_identifiers=children,
        ) if children else None
        # _junit_abs 是仅供 _junit() 消费的绝对路径 Path 对象（positioned at item
        # top level for webtest, nested under executions for apitest）；必须在
        # deepcopy(items) 落盘 execution_config 之前从每一个层级弹掉，
        # 否则 JSONB UPDATE 直接 TypeError: WindowsPath is not JSON serializable。
        for index, item in enumerate(items):
            item["scenario_index"] = index
            item.pop("_junit_abs", None)
            for execution in item.get("executions", []):
                execution.pop("_junit_abs", None)
        config.update({
            "scenarios": deepcopy(items),
            "cases": [case for x in items for case in x.get("cases", [])],
        })
        stats = _round_stats(_stats(items), started)
        run.total_tests, run.passed_tests = stats["total"], stats["passed"]
        run.failed_tests, run.skipped_tests = stats["failed"], stats["skipped"]
        run.duration_ms = stats["duration_ms"]
        run.report_path = report
        run.status = ("failed" if not items or any(x["status"] in ("failed", "error") for x in items)
                      else "completed")
        run.error_message = "\n".join(x["error_message"] for x in items if x.get("error_message")) or None
        if kind == "webtest":
            config["progress"] = _terminal_web_progress(
                run,
                completed_steps=["pytest 执行已结束", "公开报告与运行结果已完成收尾"],
                next_step=(
                    "读取真实报告，修复失败用例后重新验收"
                    if run.status != "completed" else "本运行已完成，按实际计数报告验收结果"
                ),
            )
        run.execution_config = config
        session.add(run)
        await session.commit()


def web_run_status(run: WebTestRun) -> dict[str, Any]:
    """Expose persisted execution evidence; submission and passing are distinct."""
    config = dict(run.execution_config or {})
    terminal = run.status in {"completed", "failed", "cancelled", "error"}
    progress = dict(config.get("progress") or {})
    if terminal:
        progress.update(_terminal_web_progress(run, next_step=progress.get("next_step")))
    else:
        progress.setdefault("phase", "executing")
        progress.setdefault("completed_steps", ["已登记独立后台运行"] if config.get("execution_started") else [])
        progress.setdefault("current_step", config.get("batch_name") or run.identifier)
        progress.setdefault("blocking_issue", run.error_message)
    scenarios = [{
        "web_test_id": item.get("web_test_id"),
        "name": item.get("scenario_name") or item.get("name"),
        "status": item.get("status") or (run.status if terminal else "pending"),
        "total": item.get("total"),
        "passed": item.get("passed"),
        "failed": item.get("failed"),
        "skipped": item.get("skipped"),
        "error_message": item.get("error_message"),
    } for item in config.get("scenarios") or config.get("selected_scenarios") or []]
    next_step = progress.get("next_step")
    if not next_step:
        next_step = (
            "读取阻塞原因和实际失败项，修复后重新验收；禁止重复提交同一运行"
            if terminal else "继续查询本 run_id，或先处理其他不依赖本结果的用例；不要重复提交"
        )
    return {
        "success": run.status == "completed" if terminal else None,
        "execution_id": str(run.id), "run_id": str(run.id), "identifier": run.identifier,
        "status": run.status, "web_test_id": str(run.web_test_id) if run.web_test_id else None,
        "scenario_name": config.get("batch_name"),
        "execution_started": bool(config.get("execution_started")),
        "progress": progress,
        "completed_steps": progress.get("completed_steps") or [],
        "current_step": progress.get("current_step"),
        "blocking_issue": progress.get("blocking_issue") or run.error_message,
        "error_message": run.error_message,
        "total": run.total_tests, "passed": run.passed_tests,
        "failed": run.failed_tests, "skipped": run.skipped_tests,
        "duration_ms": run.duration_ms, "report_path": run.report_path,
        "junit_path": config.get("junit_path"), "scenarios": scenarios,
        "selection": config.get("selection"),
        "next_step": next_step,
    }


async def _execute_web(run: WebTestRun, project_id: UUID, project_identifier: str,
                       tests: list[dict], config: dict, factory) -> None:
    from deeptutor.testlab_backend.services import web_case_runner, web_typescript_runner
    from deeptutor.testlab_backend.services.webtest_workspace import webtest_root

    started = datetime.now(timezone.utc)
    entries, skipped = [], []
    for test in tests:
        meta = {k: v for k, v in test.items() if k != "script_path"}
        if test.get("script_language") == "python":
            script = web_case_runner.resolve_script(test.get("script_path") or "")
            if not script:
                skipped.append(_unexecuted(meta, "套件脚本不存在，请重新生成"))
                continue
            operation = lambda script=script, test=test: web_case_runner._execute_pytest(
                SimpleProject(project_identifier), script_abs=script,
                base_url=config.get("base_url") or test.get("base_url"),
                headless=bool(config.get("headless", True)),
                timeout=int(config.get("timeout", web_case_runner.WEB_RUN_TIMEOUT)),
                selection=config.get("selection"),
            )
        elif test.get("script_language") in ("typescript", "javascript") and test.get("script_path"):
            operation = lambda test=test: web_typescript_runner.execute_typescript(
                test, config, project_identifier,
            )
        else:
            skipped.append(_unexecuted(meta, "套件脚本不存在或脚本语言不受支持，请重新生成"))
            continue
        entries.append((meta, operation))
    items = skipped + await _bounded_runner(4, entries)
    for item in items:
        if item.get("junit_path"):
            item["_junit_abs"] = webtest_root() / item["junit_path"]
        item.pop("junit_path", None)
    await _finalise(run.id, factory, project_id, "webtest", items, started)


class SimpleProject:
    """原子执行只需项目标识，不共享 ORM/请求生命周期。"""
    def __init__(self, identifier: str):
        self.identifier = identifier


async def _create_run(db, run, operation, factory, cancel_hook=None) -> dict:
    actual_factory = factory or async_session_factory
    # 开始时间必须在首个提交中持久化，不能只依赖后续进度提交补写。
    # start_time 仅作为没有 started_at/finished_at 字段的历史模型计时。
    if hasattr(run, "started_at"):
        run.started_at = datetime.now(timezone.utc)
    else:
        run.start_time = datetime.now(timezone.utc)
    if isinstance(run, WebTestRun) and hasattr(run, "execution_config"):
        from deeptutor.testlab_backend.services.web_case_runner import _LOCAL_OWNER, _OWNER_STARTED_AT

        run.execution_config = {
            **(run.execution_config or {}),
            "owner": _LOCAL_OWNER,
            "owner_started_at": _OWNER_STARTED_AT,
            "execution_started": True,
            "progress": {
                "phase": "executing",
                "completed_steps": ["已锁定套件和执行地址，已登记独立后台运行"],
                "current_step": (run.execution_config or {}).get("batch_name") or run.identifier,
                "blocking_issue": None,
            },
        }
    db.add(run)
    await db.commit()
    await db.refresh(run)
    task = asyncio.create_task(operation, name=f"aggregate-{run.identifier}")
    key = str(run.id)
    _ACTIVE[key] = task
    if cancel_hook is not None:
        _CANCEL_HOOKS[key] = cancel_hook

    async def cleanup(finished):
        try:
            # 正常成功的专属收尾已经保存明细、指标与报告，无须再开数据库会话查询。
            if not finished.cancelled() and finished.exception() is None:
                return
            async with actual_factory() as session:
                current = await session.get(type(run), run.id)
                if not current:
                    return
                if finished.cancelled():
                    # Android/Perf 的专属收尾已经补过部分结果时，公共清理只兜底终态。
                    if current.status != "cancelled":
                        current.status = "cancelled"
                        current.error_message = "用户取消；未完成的子执行不生成伪结果。"
                elif finished.exception() is not None:
                    error = finished.exception()
                    logger.error("聚合执行失败 run=%s", run.identifier, exc_info=error)
                    current.status = "failed"
                    current.error_message = f"{type(error).__name__}: {error}"
                else:
                    return
                if isinstance(current, WebTestRun):
                    current.execution_config = {
                        **(current.execution_config or {}),
                        "progress": _terminal_web_progress(current),
                    }
                    session.add(current)
                finished_at = datetime.now(timezone.utc)
                if hasattr(current, "finished_at"):
                    current.finished_at = finished_at
                # Android/Perf 没有 start_time，Web/API 也没有 started_at；
                # 不能在原任务异常后再用 None 计算耗时制造二次异常。
                started = (getattr(current, "started_at", None)
                           or getattr(current, "start_time", None)
                           or getattr(run, "start_time", None))
                if started is not None:
                    # SQLite returns naive datetimes for timezone-aware columns;
                    # PostgreSQL returns aware ones. Keep the cleanup idempotent.
                    normalized_started = started.replace(tzinfo=timezone.utc) if started.tzinfo is None else started.astimezone(timezone.utc)
                    current.duration_ms = max(0, int((finished_at - normalized_started).total_seconds() * 1000))
                await session.commit()
        except Exception:
            logger.exception("聚合终态清理失败 run=%s", run.identifier)
        finally:
            _ACTIVE.pop(key, None)
            _CLEANUP.pop(key, None)
            _CANCEL_HOOKS.pop(key, None)

    def settle(finished):
        # 持有清理协程的强引用，cancel/wait 必须等数据库收尾而不只等子进程结束。
        _CLEANUP[key] = asyncio.create_task(cleanup(finished))

    task.add_done_callback(settle)
    return {"run_id": key, "identifier": run.identifier, "status": "running", "scope": "operation"}


async def cancel(run_id: str) -> bool:
    task = _ACTIVE.get(str(run_id))
    if not task or task.done():
        return False
    hook = _CANCEL_HOOKS.get(str(run_id))
    if hook is not None:
        await asyncio.shield(hook())
    task.cancel()
    await wait(run_id)
    return True


async def wait(run_id: str) -> None:
    key = str(run_id)
    task = _ACTIVE.get(key)
    if task:
        await asyncio.gather(task, return_exceptions=True)
    # Done callbacks register the DB cleanup after the task's awaiters resume.
    # Yield once so wait() cannot return while a failed run still says running.
    await asyncio.sleep(0)
    cleanup = _CLEANUP.get(key)
    if cleanup:
        await asyncio.gather(cleanup, return_exceptions=True)


async def _lock_web_execution(db, config: dict, snapshots: list[dict], run: WebTestRun | None = None) -> None:
    """Serialize run creation with cleanup; may be shared by the sync runner."""
    from sqlalchemy.ext.asyncio import AsyncSession
    if not isinstance(db, AsyncSession):
        return
    from sqlalchemy import select
    from deeptutor.testlab_backend.models.web_function import WebSubFunction
    from deeptutor.testlab_backend.models.web_test import WebTest
    from deeptutor.testlab_backend.services.web_artifact_cleanup import ACTIVE_RUN_STATUSES

    if db.bind is None or db.bind.dialect.name not in {"postgresql", "sqlite"}:
        raise ValueError("Web 执行会话不支持清理互斥")
    if config.get("skip_active") and db.bind.dialect.name != "postgresql":
        return  # Exclude the pending run from the caller's legacy SQLite transaction.
    project_id = config["project_id"]
    current_project = await db.scalar(select(Project).where(Project.id == project_id).with_for_update())
    if current_project is None:
        raise ValueError("项目不存在")
    if run is not None:
        run.project_id = project_id
    if not config.get("skip_active") and await db.scalar(select(WebTestRun.id).where(
        WebTestRun.project_id == project_id, WebTestRun.status.in_(ACTIVE_RUN_STATUSES),
    )) is not None:
        raise ValueError("项目已有正在等待或执行的 Web 运行")
    for index, snapshot in enumerate(snapshots):
        current = await db.scalar(select(WebTest).where(WebTest.id == snapshot["web_test_id"]).with_for_update())
        if current is None:
            raise ValueError("套件已清理，请重新生成后再执行")
        if run is not None and len(snapshots) == 1:
            run.web_test_id = current.id
        if current.sub_function_id is not None and await db.scalar(
            select(WebSubFunction).where(WebSubFunction.id == current.sub_function_id).with_for_update()
        ) is None:
            raise ValueError("场景已删除，请重新确认执行范围")


async def execute_web_suites(db, project: Project, tests: list, *, execution_config: dict | None = None,
                             session_factory=None) -> dict:
    from deeptutor.testlab_backend.services.web_case_runner import WEB_RUN_TIMEOUT, normalize_base_url

    if not tests:
        raise ValueError("至少选择一个 Web 场景")
    config = dict(execution_config or {})
    if config.get("persist_base_url") and not config.get("base_url"):
        raise ValueError("持久化执行地址时必须提供有效的 base_url")
    if (config.get("selection") or {}).get("selection_mode") == "single_case" and len(tests) != 1:
        raise ValueError("精确单用例执行只能对应一个套件，不能退回整套或多场景执行")
    snapshots = []
    for test in tests:
        base_url = config.get("base_url") or test.base_url
        if base_url:
            base_url = normalize_base_url(base_url)
        if config.get("persist_base_url"):
            test.base_url = base_url
            db.add(test)
        snapshots.append({
            "web_test_id": str(test.id),
            "scenario_id": str(test.sub_function_id) if test.sub_function_id else None,
            "scenario_name": test.name, "script_path": test.script_path,
            "script_language": test.script_language or "typescript",
            "base_url": base_url,
        })
    config.update({
        "base_url": snapshots[0]["base_url"] if len(tests) == 1 else config.get("base_url"),
        "headless": bool(config.get("headless", True)),
        "timeout": int(config.get("timeout", WEB_RUN_TIMEOUT)),
    })
    factory = session_factory or async_session_factory
    run = WebTestRun(
        project_id=project.id,
        web_test_id=tests[0].id if len(tests) == 1 else None,
        identifier=_identifier("WTR"), status="running",
        execution_config={**config, "scope": "operation", "selected_scenarios": snapshots,
                          "batch_name": " / ".join(t.name for t in tests), "scenarios": [], "cases": []},
    )
    from deeptutor.testlab_backend.services.web_case_runner import recover_web_runs
    recovered = await recover_web_runs(db)
    if recovered["recovered"]:
        await db.commit()
    await _lock_web_execution(db, {"project_id": project.id}, snapshots)
    return await _create_run(
        db, run, _execute_web(run, project.id, project.identifier, snapshots, config, factory), factory,
    )


async def execute_api_scenarios(db, project: Project, scenarios: list, cases: list, *,
                                session_factory=None) -> dict:
    from deeptutor.testlab_backend.services import api_case_runner

    selected = [{"scenario_id": str(s.id), "scenario_name": s.name} for s in scenarios]
    scenario_names = {s.name for s in scenarios}
    valid_cases = [c for c in cases if c.scenario in scenario_names]
    snapshots = [{"scenario_id": next(str(s.id) for s in scenarios if s.name == c.scenario),
                  "scenario_name": c.scenario, "case_id": str(c.id), "case_no": c.case_no,
                  "name": c.title, "script_path": c.script_path} for c in valid_cases]
    run = APITestRun(project_id=project.id,
        api_test_id=valid_cases[0].api_test_id if len(valid_cases) == 1 and len(scenarios) == 1 else None,
        identifier=_identifier("ATR"), status="running",
        execution_config={"scope": "operation", "selected_scenarios": selected,
                          "batch_name": " / ".join(s.name for s in scenarios), "scenarios": [], "cases": []})

    from deeptutor.testlab_backend.services import allure_report
    root = api_case_runner._APITEST_ROOT.resolve()
    factory = session_factory or async_session_factory

    async def operation():
        started = datetime.now(timezone.utc)
        entries, executions = [], []
        for case in snapshots:
            meta = {k: v for k, v in case.items() if k != "script_path"}
            if not case["script_path"]:
                message = "该用例暂无脚本，请先生成"
                executions.append(_normal_item(meta, {
                    "status": "skipped", "skipped": 1,
                    "case_details": [{"name": case["name"], "status": "skipped", "message": message}],
                    "error_message": message,
                }))
                continue
            script = (root / case["script_path"]).resolve()
            try:
                inside = script.is_file() and script.is_relative_to(root)
            except AttributeError:
                inside = script.is_file() and (root in script.parents or root == script)
            if not inside:
                message = "脚本文件不存在或路径非法"
                executions.append(_normal_item(meta, {
                    "status": "failed", "failed": 1, "total": 1,
                    "case_details": [{"name": case["name"], "status": "failed", "message": message}],
                    "error_message": message,
                }))
                continue
            entries.append((meta, lambda script=script: api_case_runner._execute_pytest(
                SimpleProject(project.identifier), script_abs=script)))
        executions.extend(await _bounded_runner(4, entries))
        executions.sort(key=lambda x: (x.get("scenario_name") or "", x.get("case_no") or ""))
        for execution in executions:
            if execution.get("junit_path"):
                execution["_junit_abs"] = allure_report._root("apitest") / execution["junit_path"]
            execution.pop("junit_path", None)
        items = []
        for scenario in selected:
            children = [x for x in executions if x["scenario_id"] == scenario["scenario_id"]]
            item = _normal_item(scenario, _stats(children))
            item["total_cases"] = len(children)
            item.update({
                "status": ("skipped" if children and all(x["status"] == "skipped" for x in children)
                           else "failed" if not children or any(x["status"] == "failed" for x in children)
                           else "completed"),
                "cases": [case for child in children for case in child["cases"]],
                "executions": children,
                "scenario_index": len(items),
                "error_message": "\n".join(x["error_message"] for x in children if x.get("error_message")) or None,
            })
            if not children:
                message = "场景下暂无用例"
                item.update(_stats([_unexecuted(scenario, message)]), error_message=message,
                            cases=[{"name": scenario["scenario_name"], "status": "skipped", "message": message}])
            items.append(item)
        await _finalise(run.id, factory, project.id, "apitest", items, started)

    return await _create_run(db, run, operation(), factory)
