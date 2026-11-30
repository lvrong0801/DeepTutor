"""定时测试任务 REST(跨模块调度:api/web/perf 场景按 cron/interval/once 执行)"""

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from deeptutor.testlab_backend.api.deps import CurrentUserIdDep, DbSessionDep
from deeptutor.testlab_backend.models.api_case import APICase
from deeptutor.testlab_backend.models.api_scenario import APIScenario
from deeptutor.testlab_backend.models.dataset import Dataset
from deeptutor.testlab_backend.models.folder import Folder
from deeptutor.testlab_backend.models.perf_test import PerfScenario
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.scheduled_task import ScheduledTask, ScheduledTaskRun
from deeptutor.testlab_backend.models.test_scenario import TestScenario
from deeptutor.testlab_backend.models.web_function import WebSubFunction
from deeptutor.testlab_backend.services.testcase_gen_service import resolve_project
from deeptutor.testlab_backend.services import task_scheduler
from deeptutor.testlab_backend.services.schedule_validation import (
    MODULE_TARGETS, validate_name, validate_schedule,
)

router = APIRouter(prefix="/projects/{project_identifier}/scheduled-tasks", tags=["定时任务"])

class TaskIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    module: str
    target_type: str
    target_ids: list[str] = Field(min_length=1)
    target_config: dict = Field(default_factory=dict)
    trigger_type: str  # cron/interval/once
    trigger_config: dict
    max_rounds: Optional[int] = Field(None, ge=1)


class TaskPatch(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    target_ids: Optional[list[str]] = None
    target_config: Optional[dict] = None
    trigger_type: Optional[str] = None
    trigger_config: Optional[dict] = None
    max_rounds: Optional[int] = Field(None, ge=1)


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
        "created_at": t.created_at.isoformat() if t.created_at else None,
    }


def _run_out(r: ScheduledTaskRun, with_summary: bool = False) -> dict[str, Any]:
    out = {
        "id": str(r.id),
        "round_no": r.round_no,
        "status": r.status,
        "started_at": r.started_at.isoformat() if r.started_at else None,
        "finished_at": r.finished_at.isoformat() if r.finished_at else None,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }
    if with_summary:
        out["summary"] = r.summary or []
    return out


def _validate_task_id(task_id: str) -> UUID:
    try:
        return UUID(task_id)
    except ValueError as e:
        raise HTTPException(404, "任务不存在") from e


async def _first_fire(trigger_type: str, trigger_config: dict):
    probe = SimpleNamespace(trigger_type=trigger_type, trigger_config=trigger_config)
    try:
        trig = task_scheduler.build_trigger(probe)
    except Exception as e:
        raise HTTPException(400, f"触发器配置无效: {e}") from e
    return trig.get_next_fire_time(None, datetime.now(timezone.utc))


# ============================================================ 目标选项(创建向导用)


# 模块/目标类型 → 文件夹类型(用于执行目标按文件夹分组展示)
_TARGET_FOLDER_TYPE = {
    ("api", "api_scenarios"): "api_scenario",
    ("api", "test_scenarios"): "scenario_test",
    ("web", "sub_functions"): "web_test",
    ("perf", "scenarios"): "perf_scenario",
}


@router.get("/targets", summary="各模块可选执行目标列表")
async def list_targets(
    project_identifier: str,
    module: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    out: dict[str, list] = {}
    if module == "api":
        scs = (
            await db.execute(
                select(APIScenario).where(APIScenario.project_id == project.id).order_by(APIScenario.created_at.desc())
            )
        ).scalars().all()
        out["api_scenarios"] = [
            {"id": str(s.id), "name": s.name, "folder_id": str(s.folder_id) if s.folder_id else None}
            for s in scs
        ]
        tss = (
            await db.execute(
                select(TestScenario).where(TestScenario.project_id == project.id).order_by(TestScenario.identifier)
            )
        ).scalars().all()
        out["test_scenarios"] = [
            {"id": str(s.id), "name": f"{s.identifier} {s.name}", "steps": s.total_steps,
             "folder_id": str(s.folder_id) if s.folder_id else None}
            for s in tss
        ]
        dss = (
            await db.execute(
                select(Dataset).where(Dataset.project_id == project.id, Dataset.module == "api")
            )
        ).scalars().all()
        out["datasets"] = [{"name": d.name, "kind": d.kind} for d in dss if d.kind == "json"]
    elif module == "web":
        sfs = (
            await db.execute(
                select(WebSubFunction).where(WebSubFunction.project_id == project.id).order_by(WebSubFunction.identifier)
            )
        ).scalars().all()
        out["sub_functions"] = [
            {"id": str(s.id), "name": s.display_name, "identifier": s.identifier, "cases": s.total_test_cases,
             "folder_id": str(s.folder_id) if s.folder_id else None}
            for s in sfs
        ]
    elif module == "perf":
        rows = (
            await db.execute(
                select(PerfScenario).where(PerfScenario.project_id == project.id).order_by(PerfScenario.identifier)
            )
        ).scalars().all()
        out["scenarios"] = [
            {"id": str(s.id), "name": s.name, "identifier": s.identifier, "kind": s.category,
             "folder_id": str(s.folder_id) if s.folder_id else None}
            for s in rows
        ]
    elif module == "android":
        from deeptutor.testlab_backend.models.android_test import AndroidTestScenario
        rows = (await db.execute(select(AndroidTestScenario).where(
            AndroidTestScenario.project_id == project.id,
        ).order_by(AndroidTestScenario.identifier))).scalars().all()
        out["scenarios"] = [{"id": str(s.id), "name": s.name, "identifier": s.identifier,
                             "device_id": s.device_id, "has_script": bool(s.script_path)}
                            for s in rows]
    else:
        raise HTTPException(400, f"未知模块: {module}")

    # 文件夹树:该平台 module 涉及的目标类型文件夹,供前端「文件夹→场景」勾选器使用
    folder_types = {
        _TARGET_FOLDER_TYPE[(module, t)]
        for t in MODULE_TARGETS.get(module, ())
        if (module, t) in _TARGET_FOLDER_TYPE
    }
    if folder_types:
        folders = (
            await db.execute(
                select(Folder).where(
                    Folder.project_id == project.id,
                    Folder.folder_type.in_(folder_types),
                )
            )
        ).scalars().all()
        out["folders"] = [
            {
                "id": str(f.id),
                "name": f.name,
                "parent_id": str(f.parent_id) if f.parent_id else None,
                "folder_type": f.folder_type.value
                if hasattr(f.folder_type, "value")
                else f.folder_type,
            }
            for f in folders
        ]
    return out


# ============================================================ 任务 CRUD


@router.get("", summary="定时任务列表")
async def list_tasks(
    project_identifier: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
    module: Optional[str] = None,
):
    project = await resolve_project(db, project_identifier)
    conds = [ScheduledTask.project_id == project.id]
    if module:
        conds.append(ScheduledTask.module == module)
    rows = (
        await db.execute(select(ScheduledTask).where(*conds).order_by(ScheduledTask.created_at.desc()))
    ).scalars().all()
    return {"items": [_out(t) for t in rows], "total": len(rows)}


@router.post("", status_code=201, summary="创建定时任务")
async def create_task(
    project_identifier: str,
    body: TaskIn,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    errors = validate_name(body.name) + await validate_schedule(
        db, project, module=body.module, target_type=body.target_type,
        target_ids=body.target_ids, target_config=body.target_config,
        trigger_type=body.trigger_type,
    )
    if errors:
        raise HTTPException(400, {"errors": errors})
    clash = (
        await db.execute(
            select(ScheduledTask).where(ScheduledTask.project_id == project.id, ScheduledTask.name == body.name.strip())
        )
    ).scalar_one_or_none()
    if clash:
        raise HTTPException(409, f"任务「{body.name}」已存在")
    next_run = await _first_fire(body.trigger_type, body.trigger_config)
    task = ScheduledTask(
        project_id=project.id,
        name=body.name.strip(),
        module=body.module,
        target_type=body.target_type,
        target_ids=body.target_ids,
        target_config=body.target_config,
        trigger_type=body.trigger_type,
        trigger_config=body.trigger_config,
        max_rounds=body.max_rounds,
        status="active",
        next_run_at=next_run,
        created_by=user_id,
    )
    db.add(task)
    await db.commit()
    task_scheduler.sync_job(task)
    task.next_run_at = task_scheduler._next_run_time(str(task.id)) or next_run
    await db.commit()
    return _out(task)


@router.patch("/{task_id}", summary="修改定时任务")
async def update_task(
    project_identifier: str,
    task_id: str,
    body: TaskPatch,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    task = await db.get(ScheduledTask, _validate_task_id(task_id))
    if not task or task.project_id != project.id:
        raise HTTPException(404, "任务不存在")
    active = (await db.execute(select(ScheduledTaskRun.id).where(
        ScheduledTaskRun.task_id == task.id, ScheduledTaskRun.status == "running",
    ))).scalar_one_or_none()
    if active:
        raise HTTPException(409, "任务正在执行，完成后再修改配置")
    data = body.model_dump(exclude_unset=True)
    merged = {
        "name": data.get("name", task.name),
        "target_ids": data.get("target_ids", task.target_ids),
        "target_config": data.get("target_config", task.target_config),
        "trigger_type": data.get("trigger_type", task.trigger_type),
        "trigger_config": data.get("trigger_config", task.trigger_config),
    }
    errors = validate_name(merged["name"]) + await validate_schedule(
        db, project, module=task.module, target_type=task.target_type,
        target_ids=merged["target_ids"], target_config=merged["target_config"],
        trigger_type=merged["trigger_type"],
    )
    if "max_rounds" in data and data["max_rounds"] is not None and data["max_rounds"] < task.rounds_done:
        errors.append("max_rounds 不能小于已执行轮次")
    if errors:
        raise HTTPException(400, {"errors": errors})
    if "name" in data:
        clash = (
            await db.execute(select(ScheduledTask).where(
                ScheduledTask.project_id == project.id,
                ScheduledTask.name == merged["name"].strip(),
                ScheduledTask.id != task.id,
            ))
        ).scalar_one_or_none()
        if clash:
            raise HTTPException(409, f"任务「{merged['name'].strip()}」已存在")
    if "trigger_type" in data or "trigger_config" in data:
        # 在改当前对象前校验新触发器，失败时不留下内存中的半成品。
        next_run = await _first_fire(merged["trigger_type"], merged["trigger_config"] or {})
    else:
        next_run = task.next_run_at
    for k, v in data.items():
        setattr(task, k, v)
    task.name = merged["name"].strip()
    if task.status == "completed":
        task.status = "active"  # 修改配置即复活(轮次不重置)
    task.next_run_at = next_run
    await db.commit()
    task_scheduler.sync_job(task)
    task.next_run_at = task_scheduler._next_run_time(str(task.id)) or task.next_run_at
    await db.commit()
    return _out(task)


@router.post("/{task_id}/toggle", summary="暂停/恢复任务")
async def toggle_task(
    project_identifier: str,
    task_id: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    task = await db.get(ScheduledTask, _validate_task_id(task_id))
    if not task or task.project_id != project.id:
        raise HTTPException(404, "任务不存在")
    if task.status == "completed":
        raise HTTPException(409, "任务已跑完全部轮次,请修改后重启")
    task.status = "paused" if task.status == "active" else "active"
    await db.commit()
    task_scheduler.sync_job(task)
    task.next_run_at = task_scheduler._next_run_time(str(task.id)) if task.status == "active" else None
    await db.commit()
    return _out(task)


@router.post("/{task_id}/run-now", summary="立即执行一轮")
async def run_now(
    project_identifier: str,
    task_id: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    task = await db.get(ScheduledTask, _validate_task_id(task_id))
    if not task or task.project_id != project.id:
        raise HTTPException(404, "任务不存在")
    if task.status != "active":
        raise HTTPException(409, "任务已暂停或已完成，不能启动新轮次")
    claimed = await task_scheduler.claim_run(db, str(task.id))
    if not claimed:
        raise HTTPException(409, "已有活动轮次或该轮已被其他入口认领")
    asyncio.create_task(task_scheduler.execute_task(str(task.id), run_id=str(claimed.id)))
    return {"started": True, "round_no": claimed.round_no, "schedule_run_id": str(claimed.id)}


@router.delete("/{task_id}", summary="删除定时任务(执行历史一并删除)")
async def delete_task(
    project_identifier: str,
    task_id: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    task = await db.get(ScheduledTask, _validate_task_id(task_id))
    if not task or task.project_id != project.id:
        raise HTTPException(404, "任务不存在")
    try:
        task_scheduler.get_scheduler().remove_job(str(task.id))
    except Exception:
        pass
    name = task.name
    await db.delete(task)
    await db.commit()
    return {"deleted": True, "name": name}


# ============================================================ 执行历史


@router.get("/{task_id}/runs", summary="任务执行历史")
async def list_runs(
    project_identifier: str,
    task_id: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    project = await resolve_project(db, project_identifier)
    task = await db.get(ScheduledTask, _validate_task_id(task_id))
    if not task or task.project_id != project.id:
        raise HTTPException(404, "任务不存在")
    total = (
        await db.execute(
            select(func.count(ScheduledTaskRun.id)).where(ScheduledTaskRun.task_id == task.id)
        )
    ).scalar_one()
    rows = (
        await db.execute(
            select(ScheduledTaskRun)
            .where(ScheduledTaskRun.task_id == task.id)
            .order_by(ScheduledTaskRun.round_no.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars().all()
    return {"total": total, "items": [_run_out(r) for r in rows]}


@router.get("/{task_id}/runs/{run_id}", summary="单轮详情(含 summary)")
async def get_run(
    project_identifier: str,
    task_id: str,
    run_id: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    task = await db.get(ScheduledTask, _validate_task_id(task_id))
    if not task or task.project_id != project.id:
        raise HTTPException(404, "任务不存在")
    row = await db.get(ScheduledTaskRun, UUID(run_id))
    if not row or row.task_id != task.id:
        raise HTTPException(404, "执行记录不存在")
    return _run_out(row, with_summary=True)
