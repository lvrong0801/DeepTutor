"""
AI 用例设计功能域路由

支撑四个子页面:
- 用例设计   POST/GET /tasks + GET /tasks/{id}/events (SSE)
- 测试点评审 /analysis-batches + /points/*
- 用例库     /cases/* + /stats + /modules + /cases/export
- 用例文档   /documents/* (含 Word 导入导出)
"""

import asyncio
import csv
import io
import json
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, UploadFile, File
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.api.deps import CurrentUserIdDep, DbSessionDep
from deeptutor.testlab_backend.models.testcase_gen import TCTask, TCTaskEvent
from deeptutor.testlab_backend.services.testcase_gen_service import TestcaseGenService, resolve_project
from deeptutor.testlab_backend.services import testcase_pipeline as pipeline
from deeptutor.testlab_backend.utils.exceptions import BadRequestException, NotFoundException
from deeptutor.testlab_backend.utils.file_parser import extract_text_from_upload
from deeptutor.testlab_backend.utils.web_parser import extract_text_from_url

router = APIRouter(prefix="/projects/{project_identifier}/testcase")

TASK_KINDS = {"analyze", "generate", "expert_review"}


# ---------- 请求模型 ----------

class TaskCreateRequest(BaseModel):
    kind: str = "analyze"
    objective: str = ""
    mode: str = "review"
    sources: list[dict] = Field(default_factory=list)
    count: int = 0
    case_types: list[str] = Field(default_factory=list)
    per_type_counts: dict[str, int] = Field(default_factory=dict)
    priority: str = ""
    batch_id: Optional[str] = None
    point_ids: list[str] = Field(default_factory=list)
    cases_per_point: int = 1
    # 指定归档到哪个项目版本;空则由后端按"项目当前最大版本+1"自动升一个新版本
    version: Optional[str] = None


class PointCreateRequest(BaseModel):
    batch_id: str
    scenario_id: Optional[str] = None
    module: Optional[str] = None
    title: str
    intent: Optional[str] = None
    test_category: str = "functional"
    priority_suggested: str = "P2"
    design_methods: list[str] = Field(default_factory=list)
    source_quotes: list[dict] = Field(default_factory=list)
    auto_approve: bool = False


class PointUpdateRequest(BaseModel):
    scenario_id: Optional[str] = None
    module: Optional[str] = None
    title: Optional[str] = None
    intent: Optional[str] = None
    test_category: Optional[str] = None
    priority_suggested: Optional[str] = None
    design_methods: Optional[list[str]] = None
    source_quotes: Optional[list[dict]] = None


class PointReviewRequest(BaseModel):
    ids: list[str]
    action: str
    comment: str = ""


class PointIdsRequest(BaseModel):
    ids: list[str]


class PointClearRequest(BaseModel):
    batch_id: str


class PointMoveRequest(BaseModel):
    ids: list[str]
    scenario_id: Optional[str] = None


class ExpertReviewRequest(BaseModel):
    batch_id: Optional[str] = None
    point_ids: list[str] = Field(default_factory=list)
    objective: str = ""


class CaseUpsertRequest(BaseModel):
    batch_id: Optional[str] = None
    case_no: Optional[str] = None
    title: str
    module: Optional[str] = None
    sub_module: Optional[str] = None
    feature_point: Optional[str] = None
    case_type: str = "functional"
    test_category: str = "functional"
    priority: str = "P2"
    design_methods: list[str] = Field(default_factory=list)
    preconditions: Optional[str] = None
    steps: list[dict] = Field(default_factory=list)
    expected_result: Optional[str] = None
    test_data: Optional[str] = None
    related_interface: Optional[str] = None
    remarks: Optional[str] = None
    requirement_ref: Optional[str] = None
    source_quotes: list[dict] = Field(default_factory=list)
    point_ids: list[str] = Field(default_factory=list)
    status: str = "draft"
    case_version: Optional[int] = None


class CaseStatusRequest(BaseModel):
    ids: list[str]
    status: str


class DocumentUpsertRequest(BaseModel):
    title: Optional[str] = None
    content: str = ""
    source: str = "manual"
    template_key: Optional[str] = None


class DocxExportRequest(BaseModel):
    document_id: Optional[str] = None
    title: Optional[str] = None
    content: Optional[str] = None


def _service(db: AsyncSession) -> TestcaseGenService:
    return TestcaseGenService(db)


async def _get_visible_task(db: AsyncSession, project_id: UUID, task_id: UUID) -> TCTask:
    task = await db.get(TCTask, task_id)
    if not task or task.project_id != project_id:
        raise NotFoundException(message="任务不存在", resource_type="TCTask")
    return task


def _task_to_dict(task: TCTask) -> dict:
    return {
        "id": str(task.id),
        "kind": task.kind,
        "status": task.status,
        "payload": task.payload or {},
        "result": task.result or {},
        "error": task.error,
        "created_at": task.created_at.isoformat() if task.created_at else None,
        "updated_at": task.updated_at.isoformat() if task.updated_at else None,
    }


# ---------- 任务 ----------


@router.post("/sources/parse-file", summary="解析来源文件为文本")
async def parse_source_file(
    project_identifier: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
    file: UploadFile = File(...),
):
    """供用例设计的生成来源上传:Word/PDF/Excel/CSV/文本/图片 → 纯文本(不落库)

    PDF 走多模态视觉识别(逐页转写,表格/扫描件准确度更高),其余类型保持既有解析。
    """
    await resolve_project(db, project_identifier)
    raw = await file.read()
    filename = file.filename or ""
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return await extract_text_from_upload(
        filename, raw, pdf_mode="vision" if ext == ".pdf" else "text"
    )


class UrlParseRequest(BaseModel):
    url: str


@router.post("/sources/parse-url", summary="抓取网页并提取文本与交互元素")
async def parse_source_url(
    project_identifier: str,
    body: UrlParseRequest,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    """供用例设计的生成来源:抓取公开网页 → 正文文本 + 交互元素清单(不落库)"""
    await resolve_project(db, project_identifier)
    return await extract_text_from_url(body.url)


@router.post("/tasks", summary="创建生成/评审任务", status_code=201)
async def create_task(
    project_identifier: str,
    body: TaskCreateRequest,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    if body.kind not in TASK_KINDS:
        raise BadRequestException(message=f"不支持的任务类型: {body.kind}")
    project = await resolve_project(db, project_identifier)
    payload = body.model_dump(exclude={"kind"})
    task = await pipeline.create_task(project.id, user_id, body.kind, payload)
    return _task_to_dict(task)


@router.get("/tasks", summary="任务列表(任务中心)")
async def list_tasks(
    project_identifier: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
    limit: int = Query(10, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    project = await resolve_project(db, project_identifier)
    base_where = [TCTask.project_id == project.id, TCTask.user_id == user_id]
    total = (
        await db.execute(
            select(func.count()).select_from(TCTask).where(*base_where)
        )
    ).scalar_one()
    rows = (
        await db.execute(
            select(TCTask)
            .where(*base_where)
            .order_by(TCTask.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()
    return {"tasks": [_task_to_dict(t) for t in rows], "total": total}


@router.get("/tasks/{task_id}", summary="任务详情")
async def get_task(
    project_identifier: str,
    task_id: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    task = await _get_visible_task(db, project.id, UUID(task_id))
    return _task_to_dict(task)


@router.post("/tasks/{task_id}/cancel", summary="取消任务")
async def cancel_task(
    project_identifier: str,
    task_id: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    task = await _get_visible_task(db, project.id, UUID(task_id))
    await pipeline.cancel_task(task)
    fresh = await _get_visible_task(db, project.id, UUID(task_id))
    return _task_to_dict(fresh)


@router.post("/tasks/{task_id}/retry", summary="重试任务")
async def retry_task(
    project_identifier: str,
    task_id: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    task = await _get_visible_task(db, project.id, UUID(task_id))
    if pipeline.task_manager.has_runner(task.id):
        raise BadRequestException(message="任务正在执行中")
    await pipeline.retry_task(task)
    return {"id": task_id, "status": "pending"}


@router.get("/tasks/{task_id}/events", summary="任务事件流(SSE)")
async def task_events(
    project_identifier: str,
    task_id: str,
    request: Request,
    user_id: CurrentUserIdDep,
    last_event_id: int = Query(0, alias="last_event_id"),
):
    from deeptutor.testlab_backend.config.database import async_session_factory

    async with async_session_factory() as db:
        project = await resolve_project(db, project_identifier)
        task_uuid = UUID(task_id)
        await _get_visible_task(db, project.id, task_uuid)

    queue = pipeline.task_manager.subscribe(task_uuid)

    async def stream():
        last = last_event_id
        terminal = False
        # 重放已持久化事件
        async with async_session_factory() as session:
            rows = (
                await session.execute(
                    select(TCTaskEvent)
                    .where(TCTaskEvent.task_id == task_uuid, TCTaskEvent.seq > last)
                    .order_by(TCTaskEvent.seq)
                )
            ).scalars().all()
            for row in rows:
                frame = {"seq": row.seq, "type": row.type, **(row.data or {})}
                last = row.seq
                terminal = row.type in pipeline.TERMINAL_EVENTS
                yield f"id: {row.seq}\ndata: {json.dumps(frame, ensure_ascii=False)}\n\n"
            current = await session.get(TCTask, task_uuid)
            if current and current.status in ("done", "error", "cancelled"):
                terminal = True

        if terminal and not pipeline.task_manager.has_runner(task_uuid):
            return

        while True:
            if await request.is_disconnected():
                return
            try:
                seq, frame = await asyncio.wait_for(queue.get(), timeout=20)
            except asyncio.TimeoutError:
                if not pipeline.task_manager.has_runner(task_uuid):
                    return
                yield ": ping\n\n"
                continue
            if seq <= last:
                continue
            last = seq
            yield f"id: {seq}\ndata: {json.dumps(frame, ensure_ascii=False)}\n\n"
            if frame.get("type") in pipeline.TERMINAL_EVENTS:
                return

    async def cleanup_gen():
        try:
            async for chunk in stream():
                yield chunk
        finally:
            pipeline.task_manager.unsubscribe(task_uuid, queue)

    return StreamingResponse(
        cleanup_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------- 分析批次与场景 ----------


@router.get("/analysis-batches", summary="分析批次列表")
async def list_batches(
    project_identifier: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
    limit: int = Query(30, ge=1, le=100),
):
    project = await resolve_project(db, project_identifier)
    batches = await _service(db).list_batches(project.id, limit)
    return {"batches": batches}


class BatchVersionRequest(BaseModel):
    case_version: Optional[int] = None  # 指定版本号;None=清除版本标记


@router.get("/versions", summary="项目在用用例版本列表")
async def list_versions(
    project_identifier: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    return {"versions": await _service(db).list_versions(project.id)}


@router.put("/analysis-batches/{batch_id}/version", summary="更新批次归档版本")
async def update_batch_version(
    project_identifier: str,
    batch_id: str,
    body: BatchVersionRequest,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    return await _service(db).update_batch_version(project.id, UUID(batch_id), body.case_version)


@router.get("/analysis-batches/{batch_id}", summary="批次详情(含场景)")
async def get_batch(
    project_identifier: str,
    batch_id: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    return await _service(db).get_batch_detail(project.id, UUID(batch_id))


@router.delete("/analysis-batches/{batch_id}", status_code=204, summary="删除批次")
async def delete_batch(
    project_identifier: str,
    batch_id: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    await _service(db).delete_batch(project.id, UUID(batch_id))
    return Response(status_code=204)


@router.get("/scenarios/{scenario_id}", summary="场景详情")
async def get_scenario(
    project_identifier: str,
    scenario_id: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    return await _service(db).get_scenario(project.id, UUID(scenario_id))


@router.delete("/scenarios/{scenario_id}", status_code=204, summary="删除场景")
async def delete_scenario(
    project_identifier: str,
    scenario_id: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    await _service(db).delete_scenario(project.id, UUID(scenario_id))
    return Response(status_code=204)


# ---------- 测试点 ----------


@router.get("/points", summary="测试点列表")
async def list_points(
    project_identifier: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
    batch_id: Optional[str] = None,
    scenario_id: Optional[str] = None,
    review_state: Optional[str] = None,
    test_category: Optional[str] = None,
    case_version: Optional[int] = Query(None, ge=1),
    q: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    project = await resolve_project(db, project_identifier)
    items, total = await _service(db).list_points(
        project.id,
        batch_id=UUID(batch_id) if batch_id else None,
        scenario_id=UUID(scenario_id) if scenario_id else None,
        review_state=review_state,
        test_category=test_category,
        case_version=case_version,
        q=q,
        limit=limit,
        offset=offset,
    )
    return {"points": items, "total": total}


@router.post("/points", status_code=201, summary="手工新增测试点")
async def create_point(
    project_identifier: str,
    body: PointCreateRequest,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    return await _service(db).create_point(project.id, body.model_dump())


@router.put("/points/{point_id}", summary="编辑测试点")
async def update_point(
    project_identifier: str,
    point_id: str,
    body: PointUpdateRequest,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    data = body.model_dump(exclude_unset=True)
    return await _service(db).update_point(project.id, UUID(point_id), data)


@router.post("/points/review", summary="批量评审测试点")
async def review_points(
    project_identifier: str,
    body: PointReviewRequest,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    ids = [UUID(i) for i in body.ids]
    updated = await _service(db).review_points(project.id, ids, body.action, body.comment)
    return {"updated": updated}


@router.post("/points/delete", summary="批量删除测试点")
async def delete_points(
    project_identifier: str,
    body: PointIdsRequest,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    deleted = await _service(db).delete_points(project.id, [UUID(i) for i in body.ids])
    return {"deleted": deleted}


@router.post("/points/clear", summary="清空批次内全部测试点")
async def clear_points(
    project_identifier: str,
    body: PointClearRequest,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    deleted = await _service(db).clear_points(project.id, UUID(body.batch_id))
    return {"deleted": deleted}


@router.post("/points/move", summary="移动测试点到其他场景")
async def move_points(
    project_identifier: str,
    body: PointMoveRequest,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    scenario_id = UUID(body.scenario_id) if body.scenario_id else None
    updated = await _service(db).move_points(project.id, [UUID(i) for i in body.ids], scenario_id)
    return {"updated": updated}


@router.post("/points/expert-review", status_code=201, summary="发起专家评审任务")
async def expert_review_points(
    project_identifier: str,
    body: ExpertReviewRequest,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    if not body.batch_id and not body.point_ids:
        raise BadRequestException(message="请指定评审批次或测试点")
    task = await pipeline.create_task(
        project.id,
        user_id,
        "expert_review",
        body.model_dump(exclude_none=True),
    )
    return _task_to_dict(task)


# ---------- 用例库 ----------


@router.get("/cases", summary="用例库列表")
async def list_cases(
    project_identifier: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
    batch_id: Optional[str] = None,
    module: Optional[str] = None,
    case_type: Optional[str] = None,
    test_category: Optional[str] = None,
    priority: Optional[str] = None,
    status: Optional[str] = None,
    stale: bool = False,
    case_version: Optional[int] = Query(None, ge=1),
    q: Optional[str] = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    project = await resolve_project(db, project_identifier)
    items, total = await _service(db).list_cases(
        project.id,
        batch_id=UUID(batch_id) if batch_id else None,
        module=module,
        case_type=case_type,
        test_category=test_category,
        priority=priority,
        status=status,
        stale=stale,
        case_version=case_version,
        q=q,
        limit=limit,
        offset=offset,
    )
    return {"cases": items, "total": total}


@router.get("/cases/export", summary="导出用例(xlsx/csv/json)")
async def export_cases(
    project_identifier: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
    format: str = Query("xlsx", pattern="^(xlsx|csv|json)$"),
    ids: Optional[str] = Query(None, description="逗号分隔的用例 ID,不传则导出全部"),
    case_version: Optional[int] = Query(None, ge=1, description="按版本号导出该版本全部用例"),
):
    project = await resolve_project(db, project_identifier)
    svc = _service(db)
    if ids:
        id_list = [UUID(i.strip()) for i in ids.split(",") if i.strip()]
        cases = await svc.get_cases_by_ids(project.id, id_list)
    else:
        cases, _ = await svc.list_cases(project.id, case_version=case_version, limit=500)

    if format == "json":
        return Response(
            content=json.dumps({"cases": cases, "count": len(cases)}, ensure_ascii=False, indent=2),
            media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="testcases.json"'},
        )

    category_labels = {
        "functional": "功能", "ui": "界面", "api": "接口",
        "performance": "性能", "security": "安全",
    }
    type_labels = {
        "functional": "正常", "boundary": "边界", "exception": "异常",
        "scenario": "场景", "ui": "界面", "api": "接口",
        "performance": "性能", "security": "安全",
    }
    headers = [
        "用例编号", "所属模块", "二级菜单", "功能点", "用例类型", "优先级",
        "测试目的", "前置条件", "测试步骤", "预期结果", "测试数据",
        "关联接口/依赖", "备注",
    ]
    rows_out = []
    for i, c in enumerate(cases):
        steps_text = "\n".join(
            f"{s.get('step', si + 1)}. {s.get('action', '')}"
            for si, s in enumerate(c.get("steps") or [])
        )
        category = category_labels.get(c.get("test_category") or "", c.get("test_category") or "")
        case_type = type_labels.get(c.get("case_type") or "", c.get("case_type") or "")
        remarks = c.get("remarks") or ""
        if c.get("design_methods"):
            remarks = (remarks + (";" if remarks else "") + "设计方法:" + "/".join(c["design_methods"]))
        if c.get("requirement_ref"):
            remarks = (remarks + (";" if remarks else "") + f"关联需求:{c['requirement_ref']}")
        rows_out.append([
            c.get("case_no") or f"TC-{i + 1:03d}",
            c.get("module") or "",
            c.get("sub_module") or "",
            c.get("feature_point") or "",
            f"{category}/{case_type}" if case_type else category,
            c.get("priority") or "",
            c.get("title") or "",
            c.get("preconditions") or "",
            steps_text,
            c.get("expected_result") or "",
            c.get("test_data") or "",
            c.get("related_interface") or "",
            remarks,
        ])

    if format == "csv":
        buf = io.StringIO()
        buf.write("﻿")  # BOM for Excel 中文
        writer = csv.writer(buf)
        writer.writerow(headers)
        writer.writerows(rows_out)
        return Response(
            content=buf.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="testcases.csv"'},
        )

    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "测试用例"
    ws.append(headers)
    for row in rows_out:
        ws.append(row)
    for col, width in zip("ABCDEFGHIJKLM", [12, 14, 14, 20, 12, 8, 40, 30, 60, 40, 30, 24, 20]):
        ws.column_dimensions[col].width = width
    out = io.BytesIO()
    wb.save(out)
    return Response(
        content=out.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="testcases.xlsx"'},
    )


@router.get("/cases/{case_id}", summary="用例详情")
async def get_case(
    project_identifier: str,
    case_id: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    return await _service(db).get_case(project.id, UUID(case_id))


@router.post("/cases", status_code=201, summary="手工新建用例")
async def create_case(
    project_identifier: str,
    body: CaseUpsertRequest,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    return await _service(db).create_case(project.id, user_id, body.model_dump())


@router.put("/cases/{case_id}", summary="编辑用例")
async def update_case(
    project_identifier: str,
    case_id: str,
    body: CaseUpsertRequest,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    return await _service(db).update_case(project.id, UUID(case_id), body.model_dump())


@router.post("/cases/status", summary="批量更新用例状态")
async def set_case_status(
    project_identifier: str,
    body: CaseStatusRequest,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    updated = await _service(db).set_case_status(project.id, [UUID(i) for i in body.ids], body.status)
    return {"updated": updated}


@router.post("/cases/delete", summary="批量删除用例")
async def delete_cases(
    project_identifier: str,
    body: PointIdsRequest,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    deleted = await _service(db).delete_cases(project.id, [UUID(i) for i in body.ids])
    return {"deleted": deleted}


@router.get("/stats", summary="用例库统计")
async def get_stats(
    project_identifier: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
    case_version: Optional[int] = Query(None, ge=1),
):
    project = await resolve_project(db, project_identifier)
    return await _service(db).stats(project.id, case_version)


@router.get("/modules", summary="模块列表")
async def list_modules(
    project_identifier: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    return {"modules": await _service(db).list_modules(project.id)}


# ---------- 用例文档 ----------

DOCUMENT_TEMPLATES = [
    {
        "key": "case-suite",
        "name": "用例集说明文档",
        "description": "描述一组测试用例的范围、策略与执行约定",
        "content": "# 用例集说明\n\n## 1. 范围\n\n\n## 2. 测试策略\n\n\n## 3. 用例清单\n\n| 编号 | 标题 | 优先级 | 状态 |\n| ---- | ---- | ------ | ---- |\n|      |      |        |      |\n\n## 4. 执行约定\n\n",
    },
    {
        "key": "test-plan",
        "name": "测试计划文档",
        "description": "测试目标、范围、资源、进度与风险",
        "content": "# 测试计划\n\n## 1. 测试目标\n\n\n## 2. 测试范围\n\n### 2.1 包含\n\n### 2.2 不包含\n\n## 3. 资源与分工\n\n## 4. 进度安排\n\n## 5. 风险与应对\n\n",
    },
    {
        "key": "test-report",
        "name": "测试报告模板",
        "description": "执行结果汇总、缺陷统计与结论建议",
        "content": "# 测试报告\n\n## 1. 概述\n\n\n## 2. 执行情况\n\n| 指标 | 数量 |\n| ---- | ---- |\n| 用例总数 |  |\n| 已执行 |  |\n| 通过 |  |\n| 失败 |  |\n\n## 3. 缺陷统计\n\n## 4. 结论与建议\n\n",
    },
]


@router.get("/documents/templates", summary="文档模板列表")
async def list_document_templates(
    project_identifier: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    await resolve_project(db, project_identifier)
    return {"templates": DOCUMENT_TEMPLATES}


@router.get("/documents", summary="文档列表")
async def list_documents(
    project_identifier: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    return {"documents": await _service(db).list_documents(project.id)}


@router.post("/documents", status_code=201, summary="新建文档")
async def create_document(
    project_identifier: str,
    body: DocumentUpsertRequest,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    return await _service(db).create_document(project.id, user_id, body.model_dump())


@router.get("/documents/{document_id}", summary="文档详情")
async def get_document(
    project_identifier: str,
    document_id: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    return await _service(db).get_document(project.id, UUID(document_id))


@router.put("/documents/{document_id}", summary="保存文档")
async def update_document(
    project_identifier: str,
    document_id: str,
    body: DocumentUpsertRequest,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    data = body.model_dump(exclude_unset=True)
    return await _service(db).update_document(project.id, UUID(document_id), data)


@router.delete("/documents/{document_id}", status_code=204, summary="删除文档")
async def delete_document(
    project_identifier: str,
    document_id: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    await _service(db).delete_document(project.id, UUID(document_id))
    return Response(status_code=204)


@router.post("/documents/import/docx", status_code=201, summary="导入 Word 文档")
async def import_docx(
    project_identifier: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
    file: UploadFile = File(...),
):
    project = await resolve_project(db, project_identifier)
    if not file.filename or not file.filename.lower().endswith(".docx"):
        raise BadRequestException(message="仅支持 .docx 文件")
    try:
        import docx
    except ImportError:
        raise BadRequestException(message="服务端未安装 python-docx,无法导入 Word")
    raw = await file.read()
    document = docx.Document(io.BytesIO(raw))
    lines: list[str] = []
    for para in document.paragraphs:
        text = para.text.rstrip()
        style = (para.style.name or "") if para.style else ""
        if style.startswith("Heading"):
            try:
                level = int(style.split()[-1])
            except ValueError:
                level = 2
            lines.append(f"{'#' * min(level, 6)} {text}")
        elif text:
            lines.append(text)
        else:
            lines.append("")
    content = "\n\n".join(lines).strip()
    title = file.filename.rsplit(".", 1)[0]
    return await _service(db).create_document(
        project.id,
        user_id,
        {"title": title, "content": content, "source": "import"},
    )


@router.post("/documents/export/docx", summary="导出为 Word")
async def export_docx(
    project_identifier: str,
    body: DocxExportRequest,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await resolve_project(db, project_identifier)
    title, content = body.title, body.content
    if body.document_id:
        doc = await _service(db).get_document(project.id, UUID(body.document_id))
        title = title or doc.get("title") or "未命名文档"
        content = content if content is not None else doc.get("content") or ""
    if content is None:
        raise BadRequestException(message="缺少导出内容")
    try:
        import docx
    except ImportError:
        raise BadRequestException(message="服务端未安装 python-docx,无法导出 Word")

    document = docx.Document()
    if title:
        document.add_heading(title, level=0)
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        level = 0
        while level < len(stripped) and stripped[level] == "#":
            level += 1
        if 0 < level <= 6 and stripped[level:].startswith(" "):
            document.add_heading(stripped[level:].strip(), level=min(level, 4))
        else:
            document.add_paragraph(stripped)
    out = io.BytesIO()
    document.save(out)
    filename = f"{(title or 'document')[:60]}.docx"
    return Response(
        content=out.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + __import__("urllib.parse", fromlist=["quote"]).quote(filename),
        },
    )
