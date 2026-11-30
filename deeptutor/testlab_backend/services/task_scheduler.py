"""定时测试任务调度器(APScheduler AsyncIOScheduler)。

- 任务模型见 models/scheduled_task.py;REST 见 api/v2/scheduled_tasks.py
- 四类聚合测试共用父运行 API；另有 api+test_scenarios 的既有 TS 编排。
- Android 调度轮次不等于业务父运行，摘要保存 parent_run_id/identifier。
- 与 pytest 子进程解耦:执行复用各模块既有 runner 服务的同一入口(与其 REST/agent 调用同源)
"""

import asyncio
import json
import logging
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.scheduled_task import ScheduledTask, ScheduledTaskRun

logger = logging.getLogger(__name__)

_scheduler: AsyncIOScheduler | None = None
# 长压测保护窗口：仅恢复超过 24 小时的调度数据库残留，不终止真实测试进程。
STALE_RUNNING_THRESHOLD = timedelta(hours=24)


def get_scheduler() -> AsyncIOScheduler:
    global _scheduler
    if _scheduler is None:
        _scheduler = AsyncIOScheduler(timezone="Asia/Shanghai")
    return _scheduler


def build_trigger(task: ScheduledTask):
    cfg = dict(task.trigger_config or {})
    if task.trigger_type == "cron":
        return CronTrigger.from_crontab(str(cfg["cron"]).strip())
    if task.trigger_type == "interval":
        for key in ("minutes", "hours", "days"):
            if cfg.get(key) is not None:
                return IntervalTrigger(**{key: int(cfg[key])})
        raise ValueError("interval 触发器需要 minutes/hours/days 之一")
    if task.trigger_type == "once":
        run_at = cfg.get("run_at")
        if isinstance(run_at, str):
            run_at = datetime.fromisoformat(run_at.replace("Z", "+00:00"))
        return DateTrigger(run_date=run_at)
    raise ValueError(f"未知触发器类型: {task.trigger_type}")


def _next_run_time(task_id: str) -> datetime | None:
    job = get_scheduler().get_job(task_id)
    return job.next_run_time if job else None


def sync_job(task: ScheduledTask) -> None:
    """把任务状态同步到调度器:active→upsert job;其余→移除。"""
    sch = get_scheduler()
    job_id = str(task.id)
    try:
        sch.remove_job(job_id)
    except Exception:
        pass
    if task.status != "active":
        return
    sch.add_job(
        execute_task,
        trigger=build_trigger(task),
        id=job_id,
        replace_existing=True,
        args=[job_id],
        max_instances=1,
        coalesce=True,
        misfire_grace_time=300,
    )


async def load_all() -> None:
    """启动时加载全部 active 任务到调度器。"""
    async with async_session_factory() as session:
        tasks = (await session.execute(select(ScheduledTask).where(ScheduledTask.status == "active"))).scalars().all()
        ok = 0
        for task in tasks:
            try:
                sync_job(task)
                task.next_run_at = _next_run_time(str(task.id))
                ok += 1
            except Exception as e:
                logger.warning("[scheduler] 任务 %s(%s) 触发器无效,跳过: %s", task.id, task.name, e)
        await session.commit()
        logger.info("[scheduler] 已装载 %s/%s 个定时任务", ok, len(tasks))


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ============================================================ 执行器(按模块+目标类型分发)


async def _exec_api_scenarios(session: AsyncSession, project: Project, task: ScheduledTask) -> list[dict]:
    from deeptutor.testlab_backend.models.api_case import APICase
    from deeptutor.testlab_backend.models.api_scenario import APIScenario
    from deeptutor.testlab_backend.models.api_test import APITestRun
    from deeptutor.testlab_backend.services.test_execution_aggregation import (
        execute_api_scenarios, wait,
    )

    scenarios = []
    for tid in task.target_ids:
        sc = await session.get(APIScenario, UUID(tid))
        if sc and sc.project_id == project.id:
            scenarios.append(sc)
    if not scenarios:
        return [{"target_id": "-", "name": "(已删除)", "status": "error", "detail": "场景不存在"}]
    cases = (await session.execute(select(APICase).where(
        APICase.project_id == project.id, APICase.scenario.in_([s.name for s in scenarios]),
    ))).scalars().all()
    result = await execute_api_scenarios(session, project, scenarios, list(cases))
    await wait(result["run_id"])
    run = await session.get(APITestRun, UUID(result["run_id"]))
    if not run:
        raise RuntimeError("聚合 API 运行未找到最终记录")
    return _parent_summary(run, scenarios)


async def _resolve_exec_env(session: AsyncSession, project: Project, cfg: dict) -> tuple[str, dict]:
    """test_scenarios 执行的 base_url/variables 解析:dataset_name 优先,其次显式配置。"""
    base_url = (cfg.get("base_url") or "").rstrip("/")
    variables = dict(cfg.get("variables") or {})
    ds_name = cfg.get("dataset_name")
    if ds_name:
        from deeptutor.testlab_backend.models.dataset import Dataset

        ds = (
            await session.execute(
                select(Dataset).where(
                    Dataset.project_id == project.id, Dataset.module == "api", Dataset.name == ds_name
                )
            )
        ).scalars().first()
        content = ds.content if ds else None
        if isinstance(content, str):
            try:
                content = json.loads(content)
            except ValueError:
                content = {}
        if isinstance(content, dict):
            if not base_url and content.get("url"):
                base_url = str(content["url"]).rstrip("/")
            for key in ("username", "password"):
                if content.get(key) is not None:
                    variables.setdefault(key, content[key])
    return base_url, variables


async def _exec_test_scenarios(session: AsyncSession, project: Project, task: ScheduledTask) -> list[dict]:
    from deeptutor.testlab_backend.models.test_scenario import TestScenario
    from deeptutor.testlab_backend.services.scenario_execution_engine import ScenarioExecutionEngine

    base_url, variables = await _resolve_exec_env(session, project, task.target_config or {})
    engine = ScenarioExecutionEngine(session)
    summary = []
    for tid in task.target_ids:
        sc = await session.get(TestScenario, UUID(tid))
        if not sc or sc.project_id != project.id:
            summary.append({"target_id": tid, "name": "(已删除)", "status": "error", "detail": "编排场景不存在"})
            continue
        try:
            run = await engine.execute(scenario_id=sc.id, variables=variables, base_url=base_url)
            ok = run.status == "completed" and run.failed_steps == 0
            summary.append({
                "target_id": tid, "name": f"{sc.identifier} {sc.name}",
                "status": "passed" if ok else "failed",
                "detail": f"步骤 {run.passed_steps} 过 / {run.failed_steps} 失败({run.identifier})",
            })
        except Exception as e:  # noqa: BLE001
            summary.append({"target_id": tid, "name": sc.name, "status": "error", "detail": str(e)[:300]})
    return summary


async def _exec_web(session: AsyncSession, project: Project, task: ScheduledTask) -> list[dict]:
    from deeptutor.testlab_backend.models.web_function import WebSubFunction
    from deeptutor.testlab_backend.models.web_test import WebTest, WebTestRun
    from deeptutor.testlab_backend.services.test_execution_aggregation import execute_web_suites, wait

    sub_functions = []
    for tid in task.target_ids:
        sf = await session.get(WebSubFunction, UUID(tid))
        if sf and sf.project_id == project.id:
            sub_functions.append(sf)
        else:
            return [{"target_id": tid, "name": "(已删除)", "status": "error", "detail": "子功能不存在"}]
    if not sub_functions:
        return [{"target_id": "-", "name": "-", "status": "error", "detail": "未选择 Web 子功能"}]
    suites = (await session.execute(select(WebTest).where(
        WebTest.project_id == project.id,
        WebTest.sub_function_id.in_([sf.id for sf in sub_functions]),
    ))).scalars().all()
    execution_config = {**(task.target_config or {}), "headless": True}
    if not suites:
        return [{"target_id": str(sf.id), "name": sf.display_name,
                 "status": "error", "detail": "夹内无测试套件"} for sf in sub_functions]
    result = await execute_web_suites(session, project, list(suites), execution_config=execution_config)
    await wait(result["run_id"])
    run = await session.get(WebTestRun, UUID(result["run_id"]))
    if not run:
        raise RuntimeError("聚合 Web 运行未找到最终记录")
    return _parent_summary(run, sub_functions)



async def _exec_perf(session: AsyncSession, project: Project, task: ScheduledTask) -> list[dict]:
    from deeptutor.testlab_backend.models.perf_test import PerfScenario
    from deeptutor.testlab_backend.services import perf_runner

    scenarios = []
    for tid in task.target_ids:
        sc = await session.get(PerfScenario, UUID(tid))
        if not sc or sc.project_id != project.id:
            return [{"target_id": tid, "name": "(已删除或跨项目)", "status": "error",
                     "detail": "压测场景不存在或不属于当前项目"}]
        scenarios.append(sc)
    if not scenarios:
        return [{"target_id": "-", "name": "-", "status": "error", "detail": "未选择压测场景"}]
    result, wait = await perf_runner.start_runs(session, project, scenarios)
    await wait(result["run_id"])
    run = await session.get(engine_run(), UUID(result["run_id"]))
    if not run:
        raise RuntimeError("聚合性能运行未找到最终记录")
    return _parent_summary(run, scenarios, performance=True)


def engine_run():
    from deeptutor.testlab_backend.models.perf_test import PerfRun
    return PerfRun


def _child_summary_status(child: dict) -> str:
    if child.get("failed") or child.get("status") in ("failed", "error"):
        return "failed"
    return "skipped" if child.get("status") in ("skipped", "cancelled") else "passed"


def _parent_summary(run: Any, scenarios: list, *, performance: bool = False) -> list[dict]:
    """一轮调度关联唯一业务父运行；保留父状态及逐场景的真实结果。"""
    if not run:
        raise RuntimeError("聚合运行未找到最终记录")
    stored = run.config if performance else run.execution_config
    children = (stored or {}).get("scenarios") or []
    total = run.total_tests if not performance else (run.metrics or {}).get("total_requests", 0)
    failed = run.failed_tests if not performance else (run.metrics or {}).get("failed", 0)
    result = []
    summary_total = (run.metrics or {}).get("total_requests", 0) if performance else total
    parent_status = "passed" if run.status == "completed" and not failed else "failed"
    result.append({"target_id": "-", "name": "本次操作", "status": parent_status,
                   "detail": f"聚合运行 {run.identifier}；共 {summary_total} 项，失败/错误 {failed} 项",
                   "parent_run_id": str(run.id), "parent_run_identifier": run.identifier})
    for scenario in scenarios:
        # Web 快照的子功能 ID 即调度目标；WebTestRun 统计仍是逐用例计数。
        target_id = next(
            (str(child.get("scenario_id")) for child in children
             if child.get("scenario_id") == str(scenario.id)
             or child.get("web_test_id") == str(scenario.id)),
            str(scenario.id),
        )
        matched = [
            item for item in children
            if item.get("scenario_id") == target_id
            or (not item.get("scenario_id") and item.get("web_test_id") == str(scenario.id))
        ]
        statuses = [_child_summary_status(item) for item in matched]
        if not matched:
            status = "error"
        elif "failed" in statuses:
            status = "failed"
        elif all(item == "skipped" for item in statuses):
            status = "skipped"
        else:
            status = "passed"
        errors = [str(item["error_message"]) for item in matched if item.get("error_message")]
        result.append({
            "target_id": target_id,
            "name": scenario.display_name if hasattr(scenario, "display_name") else scenario.name,
            "status": status,
            "detail": "；".join(dict.fromkeys(errors)) or f"聚合运行 {run.identifier}；逐场景明详见同一份报告",
            "parent_run_id": str(run.id), "parent_run_identifier": run.identifier,
        })
    if not result:
        result.append({"target_id": "-", "name": "(未选择场景)", "status": "error",
                       "detail": "未发现可执行场景", "parent_run_id": str(run.id),
                       "parent_run_identifier": run.identifier})
    return result


async def _exec_android(session: AsyncSession, project: Project, task: ScheduledTask) -> list[dict]:
    from deeptutor.testlab_backend.models.android_test import AndroidTestRun, AndroidTestScenario
    from deeptutor.testlab_backend.services.android_operation import execute_android_scenarios
    from deeptutor.testlab_backend.services.test_execution_aggregation import wait

    cfg = task.target_config or {}
    timeout = int(cfg.get("timeout", 300))
    if not 1 <= timeout <= 3600:
        raise ValueError("Android 调度 timeout 范围为 1~3600 秒")
    scenarios = [row for row in (await session.execute(select(AndroidTestScenario).where(
        AndroidTestScenario.project_id == project.id,
        AndroidTestScenario.id.in_([UUID(tid) for tid in task.target_ids]),
    ))).scalars()]
    by_id = {str(row.id): row for row in scenarios}
    if len(by_id) != len(set(task.target_ids)):
        return [{"target_id": tid, "name": "(已删除或跨项目)", "status": "error",
                 "detail": "Android 场景不存在或不属于当前项目"}
                for tid in dict.fromkeys(task.target_ids) if tid not in by_id]
    result = await execute_android_scenarios(session, project, [by_id[tid] for tid in dict.fromkeys(task.target_ids)], execution_config=cfg)
    await wait(result["run_id"])
    run = await session.get(AndroidTestRun, UUID(result["run_id"]))
    return _parent_summary(run, [by_id[tid] for tid in dict.fromkeys(task.target_ids)])


_EXECUTORS = {
    ("api", "api_scenarios"): _exec_api_scenarios,
    ("api", "test_scenarios"): _exec_test_scenarios,
    ("web", "sub_functions"): _exec_web,
    ("perf", "scenarios"): _exec_perf,
    ("android", "scenarios"): _exec_android,
}


async def claim_run(session: AsyncSession, task_id: str) -> ScheduledTaskRun | None:
    """在数据库中认领一轮，行锁与唯一约束覆盖 REST/Agent/APScheduler/多 worker。
    running 保留完整 24 小时；之后只记录调度轮次中断，不重跑其原轮次。
    陈旧轮次的判定不代表实际测试进程已终止，恢复前仍需核对执行证据。
    """
    task = (await session.execute(select(ScheduledTask).where(
        ScheduledTask.id == UUID(task_id)).with_for_update())).scalar_one_or_none()
    if not task or task.status != "active":
        return None
    running = (await session.execute(select(ScheduledTaskRun).where(
        ScheduledTaskRun.task_id == task.id, ScheduledTaskRun.status == "running",
    ).with_for_update())).scalars().first()
    now = _now()
    if running:
        # 仅处理调度数据库中的崩溃残留，不按时长停止真实压测进程；恢复仍需核对执行证据。
        started_at = running.started_at
        if started_at is None:
            started_at = now
            running.started_at = now
        started = started_at if started_at.tzinfo else started_at.replace(tzinfo=timezone.utc)
        if now - started <= STALE_RUNNING_THRESHOLD:
            return None
        running.status = "error"
        running.finished_at = now
        running.summary = [{"target_id": "-", "name": "-", "status": "error",
                            "detail": "前一轮超过 24 小时未完成，仅将调度数据库中的轮次按中断结案；"
                                      "未终止实际测试进程，未自动重跑原轮次"}]
        task.last_status = "error"
        task.last_run_at = running.started_at
        task.rounds_done = max(task.rounds_done, running.round_no)
    next_round = task.rounds_done + 1
    if task.max_rounds and next_round > task.max_rounds:
        return None
    if task.trigger_type == "once" and next_round > 1:
        return None
    run_row = ScheduledTaskRun(task_id=task.id, round_no=next_round,
                               status="running", started_at=now)
    # 认领即占住轮次号。收尾从该记录的 round_no 推导进度，不能再次 +1。
    task.rounds_done = next_round
    session.add(run_row)
    try:
        # 先落实 ORM default，防止未初始化的 round_no 被唯一索引 NULL 语义放行。
        await session.flush()
        if run_row.round_no is None:
            raise IntegrityError("round_no 未初始化", params=None, orig=ValueError("round_no is NULL"))
        await session.commit()
        await session.refresh(run_row)
    except IntegrityError as exc:
        await session.rollback()
        logger.info("[scheduler] 任务 %s 的轮次已被其他入口认领: %s", task_id, exc.orig)
        return None
    return run_row


async def execute_task(task_id: str, *, session: AsyncSession | None = None,
                       run_id: str | None = None) -> dict:
    """先同步认领再创建后台任务，返回值真实说明是否启动而非猜测轮次。"""
    own_session = session is None
    session = session or async_session_factory()
    async with (session if own_session else nullcontext(session)) as db:
        task = await db.get(ScheduledTask, UUID(task_id))
        if run_id:
            run_row = await db.get(ScheduledTaskRun, UUID(run_id))
            if (not task or not run_row or run_row.task_id != task.id
                    or run_row.status != "running"):
                return {"started": False, "reason": "调度轮次不存在、已结束或不属于该任务"}
        else:
            run_row = await claim_run(db, task_id)
        if not run_row:
            return {"started": False, "reason": "任务停用、已有活动轮次或同轮已被认领"}
        project = await db.get(Project, task.project_id) if task else None
        if not task or not project:
            return {"started": False, "reason": "任务或项目不存在"}
        executor = _EXECUTORS.get((task.module, task.target_type))
        try:
            if executor is None:
                summary = [{"target_id": "-", "name": "-", "status": "error",
                            "detail": f"不支持的执行目标: {task.module}/{task.target_type}"}]
            else:
                summary = await executor(session, project, task)
        except Exception as e:  # noqa: BLE001
            logger.exception("[scheduler] 任务 %s 执行异常", task_id)
            summary = [{"target_id": "-", "name": "-", "status": "error", "detail": str(e)[:300]}]

        statuses = {it["status"] for it in summary}
        final = ("failed" if "failed" in statuses else "error"
                 if "error" in statuses or not statuses else "passed")

        run_row.status = final
        run_row.finished_at = _now()
        run_row.summary = summary

        task.rounds_done = max(task.rounds_done, run_row.round_no)
        task.last_run_at = run_row.started_at
        task.last_status = final
        if task.max_rounds and task.rounds_done >= task.max_rounds:
            task.status = "completed"
            try:
                get_scheduler().remove_job(str(task.id))
                task.next_run_at = None
            except Exception:
                pass
            logger.info("[scheduler] 任务 %s 已完成全部 %s 轮", task.name, task.max_rounds)
        elif task.trigger_type == "once":
            task.status = "completed"
            task.next_run_at = None
        else:
            task.next_run_at = _next_run_time(str(task.id))
        await session.commit()
        logger.info("[scheduler] 任务 %s 第 %s 轮结束: %s", task.name, run_row.round_no, final)
        return {"started": True, "round_no": run_row.round_no, "run_id": str(run_row.id),
                "status": final}


def start() -> None:
    sch = get_scheduler()
    if not sch.running:
        sch.start()
    _register_system_maintenance(sch)


def shutdown() -> None:
    if _scheduler is not None and _scheduler.running:
        _scheduler.shutdown(wait=False)


# ============================================================ 系统驻留任务
# 非数据库驱动的后台维护任务,随 APScheduler 一起启动。


def _register_system_maintenance(sch: AsyncIOScheduler) -> None:
    """把系统级维护任务注册到调度器(幂等)。"""
    # weekly web/.next Turbopack 编译缓存清理:见 services/dev_cache_cleaner.clean_if_needed
    sch.add_job(
        clean_web_cache_job,
        trigger=CronTrigger(day_of_week="mon", hour=6, minute=30),
        id="system.clean_web_cache",
        name="每周清理 web/.next 编译缓存(>2GB)",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )


async def clean_web_cache_job() -> None:
    """系统任务:清理 web/.next 大缓存;服务在跑则自动重启探活。"""
    import json

    from deeptutor.testlab_backend.services.dev_cache_cleaner import clean_if_needed

    try:
        result = await asyncio.to_thread(clean_if_needed)
        logger.info("[system.clean_web_cache] %s (耗时 %ss)",
                    result["message"], result["elapsed_s"])
        # 完整结果写入 backend 结构化日志,便于在平台日志里检索
        if result.get("action") != "skip":
            logger.info("[system.clean_web_cache] detail=%s",
                        json.dumps(result, ensure_ascii=False))
    except Exception:  # noqa: BLE001
        logger.exception("[system.clean_web_cache] 清理失败")
