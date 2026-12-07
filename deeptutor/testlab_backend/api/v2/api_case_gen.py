"""
API 用例设计与用例库路由

- 生成任务:POST/GET /projects/{pid}/api-case-gen/tasks + SSE events + cancel
- 用例库:GET/POST /projects/{pid}/api-cases,GET/PATCH/DELETE 单条
- 执行:POST /projects/{pid}/api-cases/{id}/run(跑 workspace/apitest 脚本并写 api_test_runs)
- 脚本:GET /projects/{pid}/api-cases/{id}/script,POST .../regenerate-script
"""

import asyncio
import json
import logging
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select

from deeptutor.testlab_backend.api.deps import CurrentUserIdDep, DbSessionDep, PaginationDep
from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.models.api_case import APICase
from deeptutor.testlab_backend.models.api_endpoint import APIEndpoint
from deeptutor.testlab_backend.models.api_scenario import APIScenario
from deeptutor.testlab_backend.models.folder import Folder
from deeptutor.testlab_backend.models.folder_type import FolderType
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.project_member import ProjectMember
from deeptutor.testlab_backend.services import api_case_pipeline as pipeline
from deeptutor.testlab_backend.services import api_case_runner as case_runner
from deeptutor.testlab_backend.services import api_case_script_regen as script_regen
from deeptutor.testlab_backend.services import case_gen_state
from deeptutor.testlab_backend.services.scenario_order import (
    next_scenario_position,
    reorder_scenario_group,
)
from deeptutor.testlab_backend.services.test_execution_aggregation import execute_api_scenarios
from deeptutor.testlab_backend.services.testcase_gen_service import resolve_project

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/projects/{project_identifier}")


# ---------- 请求体 ----------


class GenTaskCreate(BaseModel):
    endpoint_ids: list[str] = Field(default_factory=list)
    mode: str = Field(default="single", pattern="^(single|combined|incremental)$")
    notes: str | None = None
    scenario_name: str | None = Field(None, max_length=200)
    scenario_folder_id: str | None = None
    user_id: str | None = None


class CaseUpdate(BaseModel):
    title: str | None = None
    module: str | None = None
    sub_module: str | None = None
    scenario: str | None = None
    feature_point: str | None = None
    case_type: str | None = None
    priority: str | None = None
    preconditions: str | None = None
    steps: list[dict[str, Any]] | None = None
    expected_result: str | None = None
    test_data: str | None = None
    related_interface: str | None = None
    remarks: str | None = None
    status: str | None = None


class CaseDelete(BaseModel):
    ids: list[str] = Field(min_length=1)


class CaseScriptUpdate(BaseModel):
    """API 用例脚本编辑保存请求体(对齐 web-tests 编辑 WEB_TEST_SCRIPT attachment 的体验)"""

    content: str = Field(min_length=0)


async def _require_task_project_access(db, user_id: UUID, project) -> None:
    member = (await db.execute(select(ProjectMember).where(
        ProjectMember.project_id == project.id, ProjectMember.user_id == user_id,
    ))).scalar_one_or_none()
    if project.created_by != user_id and member is None:
        raise HTTPException(status_code=403, detail="无权访问该项目生成任务")


async def _require_task_project(db, user_id: UUID, project, task_id: str) -> None:
    await _require_task_project_access(db, user_id, project)
    if not await case_gen_state.task_in_project(task_id, project.id):
        raise HTTPException(status_code=404, detail="任务不存在或不属于本项目")


def _case_out(c: APICase, ep_statuses: dict[str, str] | None = None) -> dict[str, Any]:
    endpoint_changed = False
    if ep_statuses:
        endpoint_changed = any(
            ep_statuses.get(eid) in ("changed", "removed") for eid in (c.endpoint_ids or [])
        )
    return {
        "id": str(c.id),
        "case_no": c.case_no,
        "title": c.title,
        "module": c.module,
        "sub_module": c.sub_module,
        "scenario": c.scenario,
        "feature_point": c.feature_point,
        "case_type": c.case_type,
        "priority": c.priority,
        "preconditions": c.preconditions,
        "steps": c.steps,
        "expected_result": c.expected_result,
        "test_data": c.test_data,
        "related_interface": c.related_interface,
        "remarks": c.remarks,
        "status": c.status,
        "is_scenario": c.is_scenario,
        "endpoint_ids": c.endpoint_ids,
        "script_path": c.script_path,
        "script_stale": c.script_stale,
        "endpoint_changed": endpoint_changed,
        "task_id": c.task_id,
        "created_at": c.created_at.isoformat() if c.created_at else None,
        "updated_at": c.updated_at.isoformat() if c.updated_at else None,
    }


async def _endpoint_change_statuses(db, case: APICase) -> dict[str, str]:
    ids = [UUID(x) for x in (case.endpoint_ids or []) if x]
    if not ids:
        return {}
    rows = (
        await db.execute(select(APIEndpoint.id, APIEndpoint.change_status).where(APIEndpoint.id.in_(ids)))
    ).all()
    return {str(rid): status_ for rid, status_ in rows}


# ---------- 生成任务 ----------


@router.post("/api-case-gen/tasks", summary="创建 API 用例生成任务")
async def create_gen_task(
    project_identifier: str,
    body: GenTaskCreate,
    request: Request,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    member = (await db.execute(select(ProjectMember).where(
        ProjectMember.project_id == project.id, ProjectMember.user_id == user_id,
    ))).scalar_one_or_none()
    if project.created_by != user_id and member is None:
        raise HTTPException(status_code=403, detail="无权创建该项目生成任务")
    endpoint_ids = list(body.endpoint_ids)
    if body.mode == "incremental" and not endpoint_ids:
        # 增量模式未指定接口时,扫描全部接口,只覆盖新增或规格已变更的
        rows = (
            await db.execute(
                select(APIEndpoint.id).where(
                    APIEndpoint.project_id == project.id,
                    APIEndpoint.change_status.in_(["new", "changed"]),
                ).order_by(APIEndpoint.path)
            )
        ).all()
        endpoint_ids = [str(r[0]) for r in rows]
        if not endpoint_ids:
            raise HTTPException(status_code=400, detail="没有新增或变更的接口需要生成用例")
    if not endpoint_ids:
        raise HTTPException(status_code=400, detail="请先选择至少一个接口")
    if len(set(endpoint_ids)) != len(endpoint_ids):
        raise HTTPException(status_code=400, detail="接口 ID 列表包含重复项")
    try:
        endpoint_uuids = [UUID(value) for value in endpoint_ids]
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="接口 ID 格式无效") from exc
    count = (
        await db.execute(
            select(func.count()).select_from(APIEndpoint).where(
                APIEndpoint.project_id == project.id,
                APIEndpoint.id.in_(endpoint_uuids),
            )
        )
    ).scalar_one()
    if count != len(endpoint_ids):
        raise HTTPException(status_code=400, detail="存在不属于本项目的接口 ID")
    effective_user = user_id
    if body.user_id:
        try:
            supplied_user = UUID(body.user_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="生成任务身份无效") from exc
        internal = await case_gen_state.is_internal_task_actor(db, request, user_id)
        if supplied_user != user_id and supplied_user != project.created_by:
            raise HTTPException(status_code=403, detail="生成任务身份不属于当前项目")
        if supplied_user != user_id and not internal:
            raise HTTPException(status_code=403, detail="仅可信内部工具可使用项目创建者身份创建任务")
        effective_user = supplied_user
    if body.scenario_name:
        scenes = (
            await db.execute(
                select(APIScenario).where(
                    APIScenario.project_id == project.id,
                    APIScenario.name == body.scenario_name,
                )
            )
        ).scalars().all()
        if len(scenes) != 1:
            raise HTTPException(status_code=400, detail="目标场景不存在或不唯一")
        if body.scenario_folder_id:
            try:
                folder_id = UUID(body.scenario_folder_id)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="场景文件夹 ID 格式无效") from exc
            folder = await db.get(Folder, folder_id)
            if (
                folder is None or folder.project_id != project.id
                or folder.folder_type != FolderType.API_SCENARIO
            ):
                raise HTTPException(status_code=400, detail="场景文件夹不存在或不属于本项目")
    info = await pipeline.create_task(
        project.id, effective_user,
        {
            "endpoint_ids": endpoint_ids, "mode": body.mode, "notes": body.notes,
            **({"scenario_name": body.scenario_name,
                "scenario_folder_id": body.scenario_folder_id} if body.scenario_name else {}),
        },
    )
    return info


@router.get("/api-case-gen/tasks", summary="持久化生成任务列表")
async def list_gen_tasks(
    project_identifier: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    await _require_task_project_access(db, user_id, project)
    return {"tasks": await case_gen_state.list_tasks(project.id)}


@router.post("/api-case-gen/tasks/{task_id}/cancel", summary="取消生成任务")
async def cancel_gen_task(
    project_identifier: str,
    task_id: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    await _require_task_project(db, user_id, project, task_id)
    if not pipeline.task_manager.request_cancel(task_id):
        raise HTTPException(status_code=400, detail="任务不存在或已结束")
    return {"id": task_id, "status": "cancelled"}


@router.get("/api-case-gen/tasks/{task_id}/events", summary="生成任务事件流(SSE)")
async def gen_task_events(
    project_identifier: str,
    task_id: str,
    request: Request,
    user_id: CurrentUserIdDep,
    last_event_id: int = Query(0, alias="last_event_id"),
):
    async with async_session_factory() as db:
        project = await resolve_project(db, project_identifier)
        await _require_task_project(db, user_id, project, task_id)
    persisted = await case_gen_state.read_events(task_id)
    if persisted is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    entry = pipeline.task_manager.get(task_id)
    queue = pipeline.task_manager.subscribe(task_id) if entry is not None else None

    async def stream():
        try:
            last = last_event_id
            while True:
                state = await case_gen_state.read_events(task_id, after=last)
                if state is None:
                    return
                for frame in state["events"]:
                    last = int(frame["seq"])
                    yield f"id: {last}\ndata: {json.dumps(frame, ensure_ascii=False)}\n\n"
                if state["status"] in ("done", "error", "cancelled") or await request.is_disconnected():
                    return
                if queue is None:
                    await asyncio.sleep(1)
                    continue
                try:
                    await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            if entry is not None and queue is not None:
                pipeline.task_manager.unsubscribe(task_id, queue)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------- 用例库 ----------


@router.get("/api-cases", summary="API 用例列表")
async def list_api_cases(
    project_identifier: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
    pagination: PaginationDep,
    status_filter: str | None = Query(None, alias="status"),
    priority: str | None = None,
    case_type: str | None = None,
    module: str | None = None,
    scenario: str | None = None,
    is_scenario: bool | None = None,
    search: str | None = None,
):
    project = await resolve_project(db, project_identifier)
    conds = [APICase.project_id == project.id]
    if status_filter:
        conds.append(APICase.status == status_filter)
    if priority:
        conds.append(APICase.priority == priority)
    if case_type:
        conds.append(APICase.case_type == case_type)
    if module:
        conds.append(APICase.module == module)
    if scenario:
        conds.append(APICase.scenario == scenario)
    if is_scenario is not None:
        conds.append(APICase.is_scenario == is_scenario)
    if search:
        like = f"%{search}%"
        conds.append(or_(
            APICase.title.ilike(like),
            APICase.case_no.ilike(like),
            APICase.scenario.ilike(like),
        ))

    total = (
        await db.execute(select(func.count()).select_from(APICase).where(*conds))
    ).scalar_one()
    rows = (
        await db.execute(
            select(APICase)
            .where(*conds)
            .order_by(APICase.case_no.asc())
            .offset(pagination.offset)
            .limit(pagination.limit)
        )
    ).scalars().all()

    result = [_case_out(c, await _endpoint_change_statuses(db, c)) for c in rows]
    return {"items": result, "total": total, "page": pagination.p, "page_size": pagination.page_size}


@router.get("/api-cases/scenarios", summary="项目内已使用的测试场景列表")
async def list_case_scenarios(
    project_identifier: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    rows = (
        await db.execute(
            select(APICase.scenario)
            .where(APICase.project_id == project.id, APICase.scenario.isnot(None))
            .distinct()
            .order_by(APICase.scenario)
        )
    ).scalars().all()
    return {"items": [s for s in rows if s]}


# ---------- 场景实体(场景设计页) ----------


class ScenarioUpdate(BaseModel):
    name: str | None = None
    folder_id: str | None = None


class ScenarioBatchMove(BaseModel):
    ids: list[str] = Field(min_length=1)
    folder_id: str | None = None


class ScenarioOrderItem(BaseModel):
    id: str
    sort_order: str | None = None


class ScenarioOrderRequest(BaseModel):
    folder_id: str
    items: list[ScenarioOrderItem] = Field(min_length=2)


@router.put("/api-scenarios/order", summary="原子保存 API 文件夹内场景顺序")
async def reorder_api_scenarios(
    project_identifier: str,
    body: ScenarioOrderRequest,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    return await reorder_scenario_group(
        db,
        model=APIScenario,
        project_identifier=project_identifier,
        items=[item.model_dump(mode="json") for item in body.items],
        scope="folder",
        folder_id=body.folder_id,
    )


@router.get("/api-scenarios", summary="API 场景列表(场景设计页)")
async def list_api_scenarios(
    project_identifier: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
    folder_id: str | None = None,
    search: str | None = None,
):
    project = await resolve_project(db, project_identifier)
    conds = [APIScenario.project_id == project.id]
    if folder_id:
        conds.append(APIScenario.folder_id == UUID(folder_id))
    if search:
        conds.append(APIScenario.name.ilike(f"%{search}%"))
    scenarios = (
        await db.execute(
            select(APIScenario).where(*conds).order_by(
                APIScenario.sort_order.asc().nulls_last(),
                APIScenario.created_at.desc(),
                APIScenario.id,
            )
        )
    ).scalars().all()
    if not scenarios:
        return {"items": [], "total": 0}

    stats_rows = (
        await db.execute(
            select(
                APICase.scenario,
                func.count(),
                func.count(APICase.script_path),
                func.max(APICase.created_at),
            )
            .select_from(APICase)
            .join(APIScenario, APICase.scenario == APIScenario.name)
            .where(APIScenario.id.in_([s.id for s in scenarios]), APICase.project_id == project.id)
            .group_by(APICase.scenario)
        )
    ).all()
    stats = {r[0]: (r[1], r[2], r[3]) for r in stats_rows}

    prio_rows = (
        await db.execute(
            select(APICase.scenario, APICase.priority)
            .select_from(APICase)
            .join(APIScenario, APICase.scenario == APIScenario.name)
            .where(APIScenario.id.in_([s.id for s in scenarios]), APICase.project_id == project.id)
            .group_by(APICase.scenario, APICase.priority)
        )
    ).all()
    prio_map: dict[str, set] = {}
    for s_name, prio in prio_rows:
        prio_map.setdefault(s_name, set()).add(prio)
    prio_rank = ["P0", "P1", "P2", "P3"]

    items = [
        {
            "id": str(s.id),
            "name": s.name,
            "folder_id": str(s.folder_id) if s.folder_id else None,
            "sort_order": s.sort_order,
            "total_cases": stats.get(s.name, (0, 0, None))[0],
            "with_script_count": stats.get(s.name, (0, 0, None))[1],
            "priorities": [p for p in prio_rank if p in prio_map.get(s.name, set())],
            "latest_case_at": (stats.get(s.name, (0, 0, None))[2].isoformat() if stats.get(s.name, (0, 0, None))[2] else None),
            "created_at": s.created_at.isoformat() if s.created_at else None,
        }
        for s in scenarios
    ]
    return {"items": items, "total": len(items)}


@router.patch("/api-scenarios/{scenario_id}", summary="更新 API 场景(改名/移动)")
async def update_api_scenario(
    project_identifier: str,
    scenario_id: str,
    body: ScenarioUpdate,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    scenario = await db.get(APIScenario, UUID(scenario_id))
    if not scenario or scenario.project_id != project.id:
        raise HTTPException(status_code=404, detail="场景不存在")

    if body.name and body.name != scenario.name:
        new_name = body.name.strip()[:200]
        if not new_name:
            raise HTTPException(status_code=400, detail="场景名不能为空")
        clash = (
            await db.execute(
                select(APIScenario).where(
                    APIScenario.project_id == project.id,
                    APIScenario.name == new_name,
                    APIScenario.id != scenario.id,
                )
            )
        ).scalar_one_or_none()
        if clash:
            raise HTTPException(status_code=409, detail="已存在同名场景")
        # 级联改名:用例行的 scenario 字符串跟随实体
        cases = (
            await db.execute(
                select(APICase).where(
                    APICase.project_id == project.id, APICase.scenario == scenario.name
                )
            )
        ).scalars().all()
        for case in cases:
            case.scenario = new_name
        scenario.name = new_name

    if "folder_id" in body.model_fields_set:
        target = UUID(body.folder_id) if body.folder_id else None
        if target != scenario.folder_id:
            scenario.folder_id = target
            await db.flush()
            scenario.sort_order = await next_scenario_position(db, model=APIScenario, scene=scenario)

    await db.commit()
    return {
        "id": str(scenario.id),
        "name": scenario.name,
        "folder_id": str(scenario.folder_id) if scenario.folder_id else None,
    }


@router.post("/api-scenarios/batch-move", summary="批量归纳 API 场景到文件夹")
async def batch_move_api_scenarios(
    project_identifier: str,
    body: ScenarioBatchMove,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    try:
        ids = [UUID(value) for value in body.ids]
        target = UUID(body.folder_id) if body.folder_id else None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="场景或文件夹 ID 无效") from exc
    if len(set(ids)) != len(ids):
        raise HTTPException(status_code=400, detail="批量移动列表包含重复场景")
    project = await resolve_project(db, project_identifier)
    # 项目锁必须先于场景锁，保持与整组排序和单个移动一致的锁顺序。
    await db.execute(select(Project).where(Project.id == project.id).with_for_update())
    rows = (
        await db.execute(
            select(APIScenario).where(
                APIScenario.id.in_(ids),
            ).order_by(APIScenario.id).with_for_update()
        )
    ).scalars().all()
    if len(rows) != len(ids) or any(row.project_id != project.id for row in rows):
        raise HTTPException(status_code=404, detail="存在不属于本项目的场景 ID")
    if len({str(row.folder_id) for row in rows}) > 1 or rows[0].folder_id is None:
        raise HTTPException(status_code=400, detail="批量移动必须从同一个直属文件夹发起")
    # 与整组排序、单个移动统一先锁项目再锁目标组员；不能靠聚合查询上的 FOR UPDATE。
    next_position = await next_scenario_position(
        db, model=APIScenario,
        scene=APIScenario(project_id=rows[0].project_id, folder_id=target),
    )
    for row in sorted(rows, key=lambda item: (item.sort_order is None, item.sort_order or 0, str(item.id))):
        row.folder_id = target
        row.sort_order = next_position
        next_position += 1
    await db.commit()
    return {"moved": len(rows), "folder_id": body.folder_id}


@router.delete("/api-scenarios/{scenario_id}", summary="删除 API 场景")
async def delete_api_scenario(
    project_identifier: str,
    scenario_id: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    scenario = await db.get(APIScenario, UUID(scenario_id))
    if not scenario or scenario.project_id != project.id:
        raise HTTPException(status_code=404, detail="场景不存在")
    # 非空保护:场景名下还有用例时不许删(与文件夹删除同风格,防止用例失去归属)
    case_count = (
        await db.execute(
            select(func.count(APICase.id)).where(
                APICase.project_id == project.id, APICase.scenario == scenario.name
            )
        )
    ).scalar_one()
    if case_count:
        raise HTTPException(
            status_code=409,
            detail=f"场景「{scenario.name}」下仍有 {case_count} 条用例,请先删除或移动这些用例再删除场景",
        )
    name = scenario.name
    await db.delete(scenario)
    await db.commit()
    return {"deleted": True, "id": scenario_id, "name": name}


@router.get("/api-cases/{case_id}", summary="API 用例详情")
async def get_api_case(
    project_identifier: str,
    case_id: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    case = await db.get(APICase, UUID(case_id))
    if not case or case.project_id != project.id:
        raise HTTPException(status_code=404, detail="用例不存在")
    return _case_out(case, await _endpoint_change_statuses(db, case))


@router.patch("/api-cases/{case_id}", summary="编辑 API 用例")
async def update_api_case(
    project_identifier: str,
    case_id: str,
    body: CaseUpdate,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    case = await db.get(APICase, UUID(case_id))
    if not case or case.project_id != project.id:
        raise HTTPException(status_code=404, detail="用例不存在")

    data = body.model_dump(exclude_unset=True)
    script_fields = {"title", "preconditions", "steps", "expected_result", "test_data", "related_interface"}
    script_dirty = bool(script_fields & data.keys())
    for key, value in data.items():
        setattr(case, key, value)
    if script_dirty and case.script_path:
        case.script_stale = True
    await db.commit()
    # commit 会过期 ORM 属性,_case_out 取字段会同步懒加载触发 asyncpg MissingGreenlet(2026-10-30 实案)
    await db.refresh(case)
    return _case_out(case, await _endpoint_change_statuses(db, case))


@router.post("/api-cases/delete", summary="批量删除 API 用例")
async def delete_api_cases(
    project_identifier: str,
    body: CaseDelete,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    ids = [UUID(x) for x in body.ids]
    rows = (
        await db.execute(
            select(APICase).where(APICase.project_id == project.id, APICase.id.in_(ids))
        )
    ).scalars().all()
    for row in rows:
        await db.delete(row)
    await db.commit()
    return {"deleted": len(rows)}


# ---------- 脚本 ----------


@router.get("/api-cases/{case_id}/script", summary="查看用例脚本")
async def get_case_script(
    project_identifier: str,
    case_id: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    case = await db.get(APICase, UUID(case_id))
    if not case or case.project_id != project.id:
        raise HTTPException(status_code=404, detail="用例不存在")
    if not case.script_path:
        raise HTTPException(status_code=404, detail="该用例暂无脚本")
    path = pipeline._APITEST_ROOT / case.script_path
    if not path.exists():
        raise HTTPException(status_code=404, detail="脚本文件不存在,请重新生成")
    return {"script_path": case.script_path, "content": path.read_text(encoding="utf-8")}


@router.patch("/api-cases/{case_id}/script", summary="编辑保存用例脚本(Monaco)")
async def update_case_script(
    project_identifier: str,
    case_id: str,
    body: CaseScriptUpdate,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    """把前端 Monaco 编辑器里的脚本文本写回 workspace/apitest/<script_path>。

    对齐 web-tests EnhancedTestArtifactsPanel 保存 WEB_TEST_SCRIPT attachment 的体验:
    - 写回文件 disk(UTF-8)
    - 把 case.script_stale 复位为 False(脚本已是人工编辑后的最新版本,不再"待更新")
    """
    project = await resolve_project(db, project_identifier)
    case = await db.get(APICase, UUID(case_id))
    if not case or case.project_id != project.id:
        raise HTTPException(status_code=404, detail="用例不存在")
    if not case.script_path:
        raise HTTPException(status_code=404, detail="该用例暂无脚本,请先生成")

    # 防目录穿越:script_path 必须落在 _APITEST_ROOT 之内
    root = pipeline._APITEST_ROOT.resolve()
    path = (root / case.script_path).resolve()
    if root not in path.parents and path != root:
        raise HTTPException(status_code=400, detail="非法 script_path")

    # 父目录可能尚未存在(极端情况:文件被外部清理)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body.content, encoding="utf-8")

    case.script_stale = False
    await db.flush()
    await db.commit()
    logger.info("api case script updated case_id=%s script_path=%s", case_id, case.script_path)

    return {
        "case_id": case_id,
        "script_path": case.script_path,
        "script_stale": False,
        "size": len(body.content.encode("utf-8")),
    }


@router.post("/api-cases/{case_id}/regenerate-script", summary="重新生成用例脚本")
async def regenerate_case_script(
    project_identifier: str,
    case_id: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    case = await db.get(APICase, UUID(case_id))
    if not case or case.project_id != project.id:
        raise HTTPException(status_code=404, detail="用例不存在")
    script_path = await script_regen.regenerate_case_script_service(db, project, case)
    return {"case_id": case_id, "script_path": script_path}


# ---------- 执行 ----------


@router.post("/api-cases/{case_id}/run", summary="执行用例脚本")
async def run_api_case(
    project_identifier: str,
    case_id: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    case = await db.get(APICase, UUID(case_id))
    if not case or case.project_id != project.id:
        raise HTTPException(status_code=404, detail="用例不存在")
    result = await case_runner.execute_case_script(db, project, case)
    if "run_id" not in result:
        raise HTTPException(status_code=400, detail=result.get("error", "执行失败"))
    if result.get("error"):
        raise HTTPException(status_code=504, detail=result["error"])
    result.pop("case_no", None)
    return result


class ScenarioBatchRunRequest(BaseModel):
    """API 场景批量执行请求"""

    scenario_ids: list[str] = Field(min_length=1)


class ScenarioGenerateRequest(BaseModel):
    """场景「AI 生成测试」请求(对齐 web 侧 generate-tests 语义).

    - existing: 以场景所涉接口补场景用例——继续扩当前场景 coverage
    - merge:   扩散到项目内未选接口,生成的跨接口用例并入当前场景(场景合并场景)
    - new:     生成当前场景未覆盖的新场景用例 + 场景实体(用项目全部接口挑选新业务流)
    """

    strategy: str = Field(default="existing", pattern="^(existing|merge|new)$")
    notes: str | None = Field(default=None, max_length=2000)
    endpoint_ids: list[str] | None = None


@router.post(
    "/api-scenarios/{scenario_id}/generate-tests",
    summary="AI 生成 API 场景测试用例(策略化)",
)
async def generate_tests_for_api_scenario(
    project_identifier: str,
    scenario_id: str,
    body: ScenarioGenerateRequest,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    try:
        sid = UUID(scenario_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"非法 scenario_id: {scenario_id}")
    scenario = await db.get(APIScenario, sid)
    if not scenario or scenario.project_id != project.id:
        raise HTTPException(status_code=404, detail="场景不存在或不属于本项目")

    # ---- 1. 解析接口范围 ----
    if body.endpoint_ids:
        # 用户显式指定
        try:
            endpoint_uuids = [UUID(x) for x in body.endpoint_ids]
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="endpoint_ids 含非法 UUID")
        rows = (
            await db.execute(
                select(APIEndpoint).where(
                    APIEndpoint.project_id == project.id,
                    APIEndpoint.id.in_(endpoint_uuids),
                )
            )
        ).scalars().all()
        if len(rows) != len(endpoint_uuids):
            raise HTTPException(status_code=400, detail="存在不属于本项目的接口 ID")
        endpoint_ids = [str(ep.id) for ep in rows]
    elif body.strategy == "new":
        # new:用项目全部接口让管线自己挑新业务流
        rows = (
            await db.execute(
                select(APIEndpoint.id).where(APIEndpoint.project_id == project.id).order_by(APIEndpoint.path)
            )
        ).all()
        endpoint_ids = [str(r[0]) for r in rows]
    else:
        # existing/merge:从场景既有用例反查,merge 时再扩散到项目内未覆盖接口
        rows = (
            await db.execute(
                select(APICase.endpoint_ids).where(
                    APICase.project_id == project.id, APICase.scenario == scenario.name
                )
            )
        ).scalars().all()
        ep_set: set[str] = set()
        for arr in rows:
            for x in arr or []:
                ep_set.add(str(x))
        if body.strategy == "merge":
            more = (
                await db.execute(
                    select(APIEndpoint.id).where(APIEndpoint.project_id == project.id)
                )
            ).scalars().all()
            ep_set.update(str(x) for x in more)
        if not ep_set:
            # 冷启动:场景未关联任何接口——回退到项目全量
            rows2 = (
                await db.execute(
                    select(APIEndpoint.id).where(APIEndpoint.project_id == project.id)
                )
            ).all()
            ep_set = {str(r[0]) for r in rows2}
        if not ep_set:
            raise HTTPException(status_code=400, detail="项目内暂无接口,请先在「接口管理」导入 OpenAPI")
        endpoint_ids = sorted(ep_set)

    if not endpoint_ids:
        raise HTTPException(status_code=400, detail="没有可用于生成用例的接口")

    # ---- 2. 场景定向 payload ----
    # new 策略:场景名沿用当前实体(目标即本场景),但 notes 引导管线产出跨接口业务流;
    # folder 定向取自当前场景所在文件夹。三策略统一落到 target_scenario_name = 当前场景。
    payload: dict[str, Any] = {
        "endpoint_ids": endpoint_ids,
        "mode": "single",
        "notes": (body.notes or "").strip() or None,
        "scenario_name": scenario.name,
        "scenario_folder_id": str(scenario.folder_id) if scenario.folder_id else None,
    }
    if body.strategy == "new":
        payload["notes"] = (
            f"本次目标是为「{scenario.name}」生成未覆盖的新场景链路用例——优先选项目内未在该场景出现过的接口,"
            "按基本流+备选流串成跨接口业务流程,scope=scenario。" + (f"\n用户补充:{body.notes.strip()}" if body.notes else "")
        ).strip()
        payload["mode"] = "combined"  # 引导跨接口场景设计

    info = await pipeline.create_task(project.id, user_id, payload)
    return {
        "task_id": info["id"],
        "strategy": body.strategy,
        "scenario": {"id": str(scenario.id), "name": scenario.name},
        "endpoint_count": len(endpoint_ids),
        "message": "生成任务已启动,请在前端「用例设计」页查看实时进度",
    }


@router.post("/api-scenarios/batch-run", summary="批量执行场景下全部用例")
async def batch_run_api_scenarios(
    project_identifier: str,
    payload: ScenarioBatchRunRequest,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    """勾选 N 个场景 → 并发触发这些场景下所有用例(含无脚本,会在 runner 内校验并返回错误)。

    HTTP 返回一个公开父运行；单场景的多用例及多场景都不会各建公开报告。
    """
    project = await resolve_project(db, project_identifier)
    scenario_uuids: list[UUID] = []
    for sid in payload.scenario_ids:
        try:
            scenario_uuids.append(UUID(sid))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail=f"非法 scenario_id: {sid}")

    # 查这些场景下所有用例(场景名在 APICase.scenario 字段,通过 api_scenarios.name 关联)
    scen_stmt = select(APIScenario).where(
        APIScenario.id.in_(scenario_uuids), APIScenario.project_id == project.id
    )
    scen_rows = (await db.execute(scen_stmt)).scalars().all()
    if not scen_rows:
        raise HTTPException(status_code=404, detail="场景不存在或不属于本项目")
    scenario_names = [s.name for s in scen_rows]

    case_stmt = select(APICase).where(
        APICase.project_id == project.id, APICase.scenario.in_(scenario_names)
    )
    cases = (await db.execute(case_stmt)).scalars().all()
    parent = await execute_api_scenarios(db, project, list(scen_rows), list(cases))

    triggered: list[dict[str, Any]] = []
    skipped_no_script = 0
    for case in cases:
        if not case.script_path:
            skipped_no_script += 1
            triggered.append(
                {
                    "case_id": str(case.id),
                    "case_no": case.case_no,
                    "title": case.title,
                    "scenario": case.scenario,
                    "status": "skipped",
                    "reason": "no_script",
                }
            )
            continue
        # 原子脚本由父运行统一编排，不再每条用例启动公开任务。
        triggered.append(
            {
                "case_id": str(case.id),
                "case_no": case.case_no,
                "title": case.title,
                "scenario": case.scenario,
                "status": "queued",
            }
        )

    return {
        **parent,
        "scenarios": [{"id": str(s.id), "name": s.name} for s in scen_rows],
        "total_cases": len(cases),
        "triggered": len(cases) - skipped_no_script,
        "skipped_no_script": skipped_no_script,
        "items": triggered,
    }
