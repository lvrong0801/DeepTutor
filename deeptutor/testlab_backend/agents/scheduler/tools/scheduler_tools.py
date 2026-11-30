"""定时任务 agent 工具(直连 DB + task_scheduler 同步 job,返回 JSON 字符串)"""

import json
import re
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from langchain_core.tools import tool
from sqlalchemy import select

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.models.api_case import APICase
from deeptutor.testlab_backend.models.api_scenario import APIScenario
from deeptutor.testlab_backend.models.dataset import Dataset
from deeptutor.testlab_backend.models.perf_test import PerfScenario
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.scheduled_task import ScheduledTask, ScheduledTaskRun
from deeptutor.testlab_backend.models.test_scenario import TestScenario
from deeptutor.testlab_backend.models.web_function import WebSubFunction
from deeptutor.testlab_backend.services import task_scheduler
from deeptutor.testlab_backend.services.schedule_validation import (
    MODULE_TARGETS, validate_name, validate_schedule,
)


def parse_frequency(freq: str) -> tuple[str, dict]:
    """自然语言频率 → (trigger_type, trigger_config)。

    支持:每N分钟 / 每N小时 / 每N天 / 每天 HH:MM / 每周{日一二三四五六}{HH:MM}(可省时间)
    cron:任意5段表达式 / 仅一次 ISO 时间(如 2026-11-01 09:30)
    """
    f = (freq or "").strip()
    m = re.fullmatch(r"每(\d+)\s*(分钟|小时|天)", f)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        return "interval", {{"分钟": "minutes", "小时": "hours", "天": "days"}[unit]: n}
    m = re.fullmatch(r"每天\s*(\d{1,2}):(\d{1,2})", f)
    if m:
        return "cron", {"cron": f"{int(m.group(2))} {int(m.group(1))} * * *"}
    m = re.fullmatch(r"每周([日一二三四五六])\s*(?:(\d{1,2}):(\d{1,2}))?", f)
    if m:
        day_map = {"日": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6}
        minute = int(m.group(3) or 0)
        hour = int(m.group(2) or 3)
        return "cron", {"cron": f"{minute} {hour} * * {day_map[m.group(1)]}"}
    if f.lower().startswith("cron"):
        expr = f.split(":", 1)[-1].strip()
        return "cron", {"cron": expr}
    if f.startswith("仅一次") or f.startswith("一次"):
        prefix = "仅一次" if f.startswith("仅一次") else "一次"
        iso = f[len(prefix):].strip()
        dt = datetime.fromisoformat(iso.replace(" ", "T", 1))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return "once", {"run_at": dt.isoformat()}
    raise ValueError(f"无法识别的频率写法: {freq!r}(支持 每N分钟/小时/天、每天HH:MM、每周X HH:MM、cron:表达式、仅一次 ISO 时间)")


async def _resolve_project(session, project_identifier: str) -> Project | None:
    return (
        await session.execute(select(Project).where(Project.identifier == project_identifier))
    ).scalar_one_or_none()


def _out(t: ScheduledTask) -> dict[str, Any]:
    return {
        "id": str(t.id),
        "name": t.name,
        "module": t.module,
        "target_type": t.target_type,
        "target_ids": t.target_ids or [],
        "target_config": t.target_config or {},
        "trigger_type": t.trigger_type,
        "trigger_config": t.trigger_config or {},
        "max_rounds": t.max_rounds,
        "rounds_done": t.rounds_done,
        "status": t.status,
        "next_run_at": t.next_run_at.isoformat() if t.next_run_at else None,
        "last_run_at": t.last_run_at.isoformat() if t.last_run_at else None,
        "last_status": t.last_status,
    }


@tool
async def list_scheduled_tasks(project_identifier: str, module: str = "") -> str:
    """列出项目的定时任务(可选按模块 api/web/perf/android 过滤)。返回每条的 id/名称/模块/目标类型/触发配置/轮次进度/状态/下次执行时间/上次结果。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        module: 按模块过滤,可选 api/web/perf/android
    """
    async with async_session_factory() as session:
        project = await _resolve_project(session, project_identifier)
        if not project:
            return json.dumps({"success": False, "error": f"项目 {project_identifier} 不存在"}, ensure_ascii=False)
        conds = [ScheduledTask.project_id == project.id]
        if module:
            conds.append(ScheduledTask.module == module)
        rows = (
            await session.execute(select(ScheduledTask).where(*conds).order_by(ScheduledTask.created_at.desc()))
        ).scalars().all()
        return json.dumps({"success": True, "total": len(rows), "items": [_out(t) for t in rows]}, ensure_ascii=False, indent=2)


@tool
async def list_targets(project_identifier: str, module: str) -> str:
    """列出某模块的全部可选执行目标(供建任务前挑选 id)。

    Args:
        project_identifier: 项目标识
        module: api(api_scenarios+test_scenarios+datasets) / web(sub_functions) / perf(scenarios)
    """
    async with async_session_factory() as session:
        project = await _resolve_project(session, project_identifier)
        if not project:
            return json.dumps({"success": False, "error": f"项目 {project_identifier} 不存在"}, ensure_ascii=False)
        out: dict[str, list] = {}
        if module == "api":
            rows = (
                await session.execute(select(APIScenario).where(APIScenario.project_id == project.id))
            ).scalars().all()
            out["api_scenarios"] = [{"id": str(s.id), "name": s.name} for s in rows]
            tss = (
                await session.execute(
                    select(TestScenario).where(TestScenario.project_id == project.id).order_by(TestScenario.identifier)
                )
            ).scalars().all()
            out["test_scenarios"] = [
                {"id": str(s.id), "name": f"{s.identifier} {s.name}", "steps": s.total_steps} for s in tss
            ]
            dss = (
                await session.execute(
                    select(Dataset).where(Dataset.project_id == project.id, Dataset.module == "api")
                )
            ).scalars().all()
            out["json_datasets"] = [{"name": d.name} for d in dss if d.kind == "json"]
        elif module == "web":
            rows = (
                await session.execute(
                    select(WebSubFunction).where(WebSubFunction.project_id == project.id).order_by(WebSubFunction.identifier)
                )
            ).scalars().all()
            out["sub_functions"] = [
                {"id": str(s.id), "name": s.display_name, "identifier": s.identifier, "cases": s.total_test_cases}
                for s in rows
            ]
        elif module == "perf":
            rows = (
                await session.execute(
                    select(PerfScenario).where(PerfScenario.project_id == project.id).order_by(PerfScenario.identifier)
                )
            ).scalars().all()
            out["scenarios"] = [{"id": str(s.id), "name": s.name, "identifier": s.identifier, "kind": s.category} for s in rows]
        elif module == "android":
            from deeptutor.testlab_backend.models.android_test import AndroidTestScenario
            rows = (await session.execute(select(AndroidTestScenario).where(
                AndroidTestScenario.project_id == project.id,
            ).order_by(AndroidTestScenario.identifier))).scalars().all()
            out["scenarios"] = [{"id": str(s.id), "name": s.name, "identifier": s.identifier,
                                 "device_id": s.device_id, "has_script": bool(s.script_path)} for s in rows]
        else:
            return json.dumps({"success": False, "error": f"未知模块: {module}"}, ensure_ascii=False)
        return json.dumps({"success": True, "module": module, **out}, ensure_ascii=False, indent=2)


@tool
async def create_scheduled_task(
    project_identifier: str,
    name: str,
    module: str,
    target_type: str,
    target_ids: str,
    frequency: str,
    max_rounds: int | None = None,
    dataset_name: str | None = None,
    device_id: str | None = None,
    timeout: int = 300,
) -> str:
    """创建定时任务,立即开始调度。

    Args:
        project_identifier: 项目标识
        name: 任务名(项目内唯一)
        module: api/web/perf/android
        target_type: api→api_scenarios(场景用例) 或 test_scenarios(编排TS);web→sub_functions;perf→scenarios
        target_ids: 目标 id,逗号分隔
        frequency: 频率,如「每10分钟」「每2小时」「每天 03:30」「每周一 09:00」「cron:0 3 * * *」「仅一次 2026-11-01 10:00」
        max_rounds: 轮次上限,留空不限(跑满自动转 completed)
        dataset_name: 仅 api+test_scenarios 可用:环境数据集名(读 url/账号)
    """
    targets = MODULE_TARGETS.get(module)
    if not targets or target_type not in targets:
        return json.dumps({"success": False, "error": f"module={module} 支持的 target_type: {list(MODULE_TARGETS)}{targets}"}, ensure_ascii=False)
    failed = validate_name(name)
    if failed:
        return json.dumps({"success": False, "error": "; ".join(failed)}, ensure_ascii=False)
    if max_rounds is not None and (
        type(max_rounds) is not int or max_rounds < 1
    ):
        return json.dumps({"success": False, "error": "max_rounds 必须为正整数或留空"}, ensure_ascii=False)
    ids = [x.strip() for x in target_ids.split(",") if x.strip()]
    if not ids:
        return json.dumps({"success": False, "error": "target_ids 为空"}, ensure_ascii=False)
    try:
        trigger_type, trigger_config = parse_frequency(frequency)
        task_scheduler.build_trigger(SimpleNamespace(
            trigger_type=trigger_type, trigger_config=trigger_config,
        ))
    except (TypeError, ValueError, KeyError) as e:
        return json.dumps({"success": False, "error": f"触发器配置无效: {e}"}, ensure_ascii=False)

    async with async_session_factory() as session:
        try:
            project = await _resolve_project(session, project_identifier)
            if not project:
                return json.dumps({"success": False, "error": f"项目 {project_identifier} 不存在"}, ensure_ascii=False)
            clash = (
                await session.execute(
                    select(ScheduledTask).where(ScheduledTask.project_id == project.id, ScheduledTask.name == name.strip())
                )
            ).scalar_one_or_none()
            if clash:
                return json.dumps({"success": False, "error": f"任务「{name}」已存在"}, ensure_ascii=False)

            cfg: dict[str, Any] = {}
            if dataset_name:
                cfg["dataset_name"] = dataset_name
            if module == "android":
                cfg["timeout"] = timeout
                if device_id:
                    cfg["device_id"] = device_id.strip()
            failed = await validate_schedule(
                session, project, module=module, target_type=target_type,
                target_ids=ids, target_config=cfg, trigger_type=trigger_type,
            )
            if failed:
                return json.dumps({"success": False, "error": "; ".join(failed)}, ensure_ascii=False)
            task = ScheduledTask(
                project_id=project.id,
                name=name.strip(),
                module=module,
                target_type=target_type,
                target_ids=ids,
                target_config=cfg,
                trigger_type=trigger_type,
                trigger_config=trigger_config,
                max_rounds=max_rounds,
                status="active",
                created_by=project.created_by,
            )
            session.add(task)
            await session.commit()
            await session.refresh(task)
        except Exception as e:  # noqa: BLE001
            await session.rollback()
            return json.dumps({"success": False, "error": f"创建失败: {e}"}, ensure_ascii=False)

    try:
        task_scheduler.sync_job(task)
    except (TypeError, ValueError) as e:
        return json.dumps({"success": False, "error": f"触发器配置无效: {e}"}, ensure_ascii=False)
    return json.dumps({
        "success": True,
        "message": f"任务「{task.name}」已创建并纳入调度",
        "data": _out(task),
    }, ensure_ascii=False, indent=2)


@tool
async def update_scheduled_task(
    project_identifier: str,
    task_id: str,
    name: str | None = None,
    frequency: str | None = None,
    max_rounds: int | None = None,
    dataset_name: str | None = None,
) -> str:
    """修改当前项目的定时任务(只传要改的字段)。frequency 写法同创建。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        task_id: 任务 id
        name: 新名称
        frequency: 新频率(每N分钟/小时/天、每天HH:MM、每周X HH:MM、cron:表达式、仅一次 ISO 时间)
        max_rounds: 新轮次上限(传 0 表示改为不限)
        dataset_name: 环境数据集(传空串清除)
    """
    async with async_session_factory() as session:
        try:
            task = await session.get(ScheduledTask, UUID(task_id))
            project = await _resolve_project(session, project_identifier)
            if not task or not project or task.project_id != project.id:
                return json.dumps({"success": False, "error": "任务不存在或不属于当前项目"}, ensure_ascii=False)
            active = (await session.execute(select(ScheduledTaskRun.id).where(
                ScheduledTaskRun.task_id == task.id, ScheduledTaskRun.status == "running",
            ))).scalar_one_or_none()
            if active:
                return json.dumps({"success": False, "error": "任务正在执行，完成后再修改配置"}, ensure_ascii=False)
            errors = validate_name(name if name is not None else task.name)
            if max_rounds is not None and type(max_rounds) is not int:
                errors.append("max_rounds 必须为正整数或 0(不限轮次)")
            if max_rounds is not None and type(max_rounds) is int and max_rounds < 0:
                errors.append("max_rounds 不能为负数")
            if (max_rounds is not None and type(max_rounds) is int
                    and max_rounds > 0 and max_rounds < task.rounds_done):
                errors.append("max_rounds 不能小于已执行轮次")
            trigger_type, trigger_config = task.trigger_type, task.trigger_config or {}
            if frequency is not None:
                try:
                    trigger_type, trigger_config = parse_frequency(frequency)
                    task_scheduler.build_trigger(SimpleNamespace(
                        trigger_type=trigger_type, trigger_config=trigger_config,
                    ))
                except (TypeError, ValueError, KeyError) as e:
                    errors.append(f"触发器配置无效: {e}")
            cfg = dict(task.target_config or {})
            if dataset_name is not None:
                if dataset_name:
                    cfg["dataset_name"] = dataset_name
                else:
                    cfg.pop("dataset_name", None)
            errors.extend(await validate_schedule(
                session, project, module=task.module, target_type=task.target_type,
                target_ids=task.target_ids or [], target_config=cfg,
                trigger_type=trigger_type,
            ))
            if name is not None and name.strip() != task.name:
                clash = (await session.execute(select(ScheduledTask).where(
                    ScheduledTask.project_id == project.id,
                    ScheduledTask.name == name.strip(),
                    ScheduledTask.id != task.id,
                ))).scalar_one_or_none()
                if clash:
                    errors.append(f"任务「{name.strip()}」已存在")
            if errors:
                return json.dumps({"success": False, "error": "; ".join(dict.fromkeys(errors))}, ensure_ascii=False)
            if name is not None:
                task.name = name.strip()
            task.trigger_type, task.trigger_config = trigger_type, trigger_config
            task.target_config = cfg
            if max_rounds is not None:
                task.max_rounds = max_rounds or None
            if task.status == "completed":
                task.status = "active"
            await session.commit()
        except ValueError:
            return json.dumps({"success": False, "error": "任务 id 非法"}, ensure_ascii=False)
        except Exception as e:  # noqa: BLE001
            await session.rollback()
            return json.dumps({"success": False, "error": f"修改失败: {e}"}, ensure_ascii=False)

    task_scheduler.sync_job(task)
    task.next_run_at = task_scheduler._next_run_time(str(task.id))
    async with async_session_factory() as session:
        row = await session.get(ScheduledTask, UUID(task_id))
        row.next_run_at = task.next_run_at
        await session.commit()
    return json.dumps({"success": True, "message": "已保存", "data": _out(task)}, ensure_ascii=False, indent=2)


@tool
async def toggle_scheduled_task(project_identifier: str, task_id: str) -> str:
    """暂停/恢复当前项目任务(active ↔ paused;completed 不可恢复需改配置)。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        task_id: 任务 id
    """
    async with async_session_factory() as session:
        try:
            task = await session.get(ScheduledTask, UUID(task_id))
            project = await _resolve_project(session, project_identifier)
            if not task or not project or task.project_id != project.id:
                return json.dumps({"success": False, "error": "任务不存在或不属于当前项目"}, ensure_ascii=False)
            if task.status == "completed":
                return json.dumps({"success": False, "error": "任务已跑完全部轮次,请修改配置后重启"}, ensure_ascii=False)
            task.status = "paused" if task.status == "active" else "active"
            await session.commit()
        except Exception as e:  # noqa: BLE001
            await session.rollback()
            return json.dumps({"success": False, "error": f"失败: {e}"}, ensure_ascii=False)
    task_scheduler.sync_job(task)
    return json.dumps({"success": True, "message": f"已切换为 {task.status}", "data": _out(task)}, ensure_ascii=False, indent=2)


@tool
async def run_task_now(project_identifier: str, task_id: str) -> str:
    """立即执行当前项目任务一轮(计入轮次,后台异步执行,用 list_task_runs 查结果)。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        task_id: 任务 id
    """
    try:
        task_uuid = UUID(task_id)
    except (ValueError, TypeError):
        return json.dumps({"success": False, "error": "任务 id 非法"}, ensure_ascii=False)
    async with async_session_factory() as session:
        task = await session.get(ScheduledTask, task_uuid)
        project = await _resolve_project(session, project_identifier)
        if not task or not project or task.project_id != project.id:
            return json.dumps({"success": False, "error": "任务不存在或不属于当前项目"}, ensure_ascii=False)
        if task.status != "active":
            return json.dumps({"success": False, "error": "任务已暂停或已完成"}, ensure_ascii=False)
        claimed = await task_scheduler.claim_run(session, task_id)
        if not claimed:
            return json.dumps({"success": False, "error": "已有活动轮次或该轮已被其他入口认领"}, ensure_ascii=False)
        round_no = claimed.round_no
    import asyncio

    asyncio.create_task(task_scheduler.execute_task(task_id, run_id=str(claimed.id)))
    return json.dumps({"success": True, "message": f"第 {round_no} 轮已触发,执行中",
                       "schedule_run_id": str(claimed.id)}, ensure_ascii=False)


@tool
async def delete_scheduled_task(project_identifier: str, task_id: str) -> str:
    """删除当前项目定时任务(连带执行历史删除,不可恢复——提示词须先向用户复述确认)。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        task_id: 任务 id
    """
    async with async_session_factory() as session:
        try:
            task = await session.get(ScheduledTask, UUID(task_id))
            project = await _resolve_project(session, project_identifier)
            if not task or not project or task.project_id != project.id:
                return json.dumps({"success": False, "error": "任务不存在或不属于当前项目"}, ensure_ascii=False)
            name = task.name
            await session.delete(task)
            await session.commit()
        except Exception as e:  # noqa: BLE001
            await session.rollback()
            return json.dumps({"success": False, "error": f"删除失败: {e}"}, ensure_ascii=False)
    try:
        task_scheduler.get_scheduler().remove_job(str(task_id))
    except Exception:
        pass
    return json.dumps({"success": True, "message": f"任务「{name}」已删除(含历史)"}, ensure_ascii=False)


@tool
async def list_task_runs(project_identifier: str, task_id: str, limit: int = 10) -> str:
    """查询当前项目某任务的最近 N 轮执行历史(含每轮 summary 明细)。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        task_id: 任务 id
        limit: 条数,默认 10
    """
    try:
        task_uuid = UUID(task_id)
    except (ValueError, TypeError):
        return json.dumps({"success": False, "error": "任务 id 非法"}, ensure_ascii=False)
    async with async_session_factory() as session:
        task = await session.get(ScheduledTask, task_uuid)
        project = await _resolve_project(session, project_identifier)
        if not task or not project or task.project_id != project.id:
            return json.dumps({"success": False, "error": "任务不存在或不属于当前项目"}, ensure_ascii=False)
        rows = (
            await session.execute(
                select(ScheduledTaskRun)
                .where(ScheduledTaskRun.task_id == task.id)
                .order_by(ScheduledTaskRun.round_no.desc())
                .limit(max(1, min(limit, 50)))
            )
        ).scalars().all()
        items = [
            {
                "id": str(r.id),
                "round_no": r.round_no,
                "status": r.status,
                "started_at": r.started_at.isoformat() if r.started_at else None,
                "finished_at": r.finished_at.isoformat() if r.finished_at else None,
                "summary": r.summary or [],
            }
            for r in rows
        ]
        return json.dumps({"success": True, "task": _out(task), "items": items}, ensure_ascii=False, indent=2)
