"""Android 测试场景管理 API。"""

from typing import Optional

from fastapi import APIRouter, Query
from pydantic import BaseModel

from uuid import UUID
from fastapi import HTTPException, status
from sqlalchemy import select
from deeptutor.testlab_backend.api.deps import AndroidTestServiceDep, CurrentUserIdDep, DbSessionDep, PaginationDep
from deeptutor.testlab_backend.models.android_test import AndroidTestScenario, AndroidTestRun
from deeptutor.testlab_backend.models.attachment import Attachment
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.services import android_operation, android_runner
from deeptutor.testlab_backend.services.test_execution_aggregation import cancel, wait
from deeptutor.testlab_backend.schemas.common import SuccessResponse


class CreateAndroidScenarioRequest(BaseModel):
    """创建 Android 测试场景请求。"""

    name: str
    description: Optional[str] = None
    priority: str = "P1"
    tags: Optional[list[str]] = None
    folder_id: Optional[str] = None
    app_package: Optional[str] = None
    device_id: Optional[str] = None
    apk_path: Optional[str] = None
    custom_config: Optional[dict] = None


router = APIRouter(prefix="/projects/{project_identifier}/android-tests")


@router.post("/scenarios", response_model=SuccessResponse, summary="创建 Android 测试场景")
async def create_android_scenario(
    project_identifier: str,
    request: CreateAndroidScenarioRequest,
    service: AndroidTestServiceDep,
):
    result = await service.create_scenario(project_identifier=project_identifier, **request.model_dump())
    return SuccessResponse(data=result, message="Android 测试场景创建成功")


@router.get("/scenarios", response_model=SuccessResponse, summary="获取 Android 测试场景列表")
async def list_android_scenarios(
    project_identifier: str,
    service: AndroidTestServiceDep,
    pagination: PaginationDep,
    search: Optional[str] = Query(None, description="搜索关键词"),
):
    result = await service.list_scenarios(
        project_identifier=project_identifier,
        offset=(pagination.p - 1) * pagination.page_size,
        limit=pagination.page_size,
        search=search,
    )
    return SuccessResponse(data=result)


class AndroidScenarioOrderItem(BaseModel):
    id: str
    sort_order: str | None = None


class AndroidScenarioOrderRequest(BaseModel):
    items: list[AndroidScenarioOrderItem]


@router.put("/scenarios/order", response_model=SuccessResponse, summary="原子保存 Android 项目场景顺序")
async def reorder_android_scenarios(
    project_identifier: str,
    request: AndroidScenarioOrderRequest,
    service: AndroidTestServiceDep,
):
    result = await service.reorder_scenarios(
        project_identifier=project_identifier,
        items=[item.model_dump(mode="json") for item in request.items],
    )
    return SuccessResponse(data=result)


@router.get("/scenarios/{scenario_id}", response_model=SuccessResponse, summary="获取 Android 测试场景详情")
async def get_android_scenario(scenario_id: str, service: AndroidTestServiceDep):
    result = await service.get_scenario(scenario_id)
    return SuccessResponse(data=result)


@router.delete("/scenarios/{scenario_id}", response_model=SuccessResponse, summary="删除 Android 测试场景")
async def delete_android_scenario(scenario_id: str, service: AndroidTestServiceDep):
    await service.delete_scenario(scenario_id)
    return SuccessResponse(data={"deleted": True}, message="Android 测试场景删除成功")


class BindScriptRequest(BaseModel):
    attachment_id: str


class ExecuteRequest(BaseModel):
    scenario_ids: list[str]
    device_id: str | None = None
    timeout: int = 300


async def _project(db, identifier: str) -> Project:
    row = (await db.execute(select(Project).where(Project.identifier == identifier))).scalar_one_or_none()
    if not row:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "项目不存在")
    return row


@router.get("/script-attachments")
async def list_script_attachments(project_identifier: str, current_user_id: CurrentUserIdDep, db: DbSessionDep):
    """列出本项目 Agent 生成的可绑定脚本，不暴露其他项目或其他类型的附件。"""
    from pathlib import Path

    project = await _project(db, project_identifier)
    prefix = f"android-tests/{project_identifier}/script/"
    attachments = (await db.execute(select(Attachment).where(
        Attachment.project_id == project.id,
        Attachment.object_name.startswith(prefix),
    ).order_by(Attachment.created_at.desc()).limit(200))).scalars().all()
    items = [
        {"attachment_id": str(item.id), "file_name": item.file_name,
         "object_name": item.object_name, "description": item.description,
         "created_at": item.created_at.isoformat() if item.created_at else None}
        for item in attachments
        if Path(item.file_name).suffix.lower() in android_runner.SCRIPT_SUFFIXES
    ]
    return {"items": items, "total": len(items)}


@router.put("/scenarios/{scenario_id}/script")
async def bind_scenario_script(project_identifier: str, scenario_id: str, request: BindScriptRequest,
                               current_user_id: CurrentUserIdDep, db: DbSessionDep, service: AndroidTestServiceDep):
    project = await _project(db, project_identifier)
    try:
        scenario_uuid = UUID(scenario_id)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Android 场景不存在") from exc
    scenario = await db.get(AndroidTestScenario, scenario_uuid)
    if not scenario or scenario.project_id != project.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Android 场景不存在")
    try:
        attachment = await db.get(Attachment, UUID(request.attachment_id))
    except (ValueError, TypeError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "脚本附件标识无效") from exc
    if not attachment or attachment.project_id != project.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "脚本附件不存在或不属于本项目")
    from pathlib import Path

    if Path(attachment.file_name).suffix.lower() not in android_runner.SCRIPT_SUFFIXES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Android 执行脚本仅支持 TypeScript/JavaScript")
    if not attachment.object_name.startswith(f"android-tests/{project_identifier}/script/"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "该项目附件不是 Android 测试脚本")
    scenario.script_path = attachment.object_name
    await db.commit()
    await db.refresh(scenario)
    return service._to_dict(scenario)


@router.post("/runs")
async def execute_scenarios(project_identifier: str, request: ExecuteRequest,
                            current_user_id: CurrentUserIdDep, db: DbSessionDep):
    project = await _project(db, project_identifier)
    scenarios = []
    if not request.scenario_ids:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "至少选择一个 Android 场景")
    for scenario_id in dict.fromkeys(request.scenario_ids):
        try:
            scenario = await db.get(AndroidTestScenario, UUID(scenario_id))
        except ValueError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Android 场景标识无效") from exc
        if not scenario or scenario.project_id != project.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "场景不存在或不属于当前项目")
        scenarios.append(scenario)
    if not 1 <= request.timeout <= 3600:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "timeout 范围为 1~3600 秒")
    return await android_operation.execute_android_scenarios(
        db, project, scenarios, execution_config={"device_id": request.device_id, "timeout": request.timeout},
    )


def _run_out(run: AndroidTestRun) -> dict:
    return {"id": str(run.id), "run_id": str(run.id), "identifier": run.identifier, "status": run.status,
            "scenario_id": str(run.scenario_id) if run.scenario_id else None,
            "total_tests": run.total_tests, "passed_tests": run.passed_tests,
            "failed_tests": run.failed_tests, "skipped_tests": run.skipped_tests,
            "execution_config": run.execution_config or {}, "error_message": run.error_message,
            "duration_ms": run.duration_ms, "report_path": run.report_path,
            "created_at": run.created_at.isoformat() if run.created_at else None}


@router.get("/runs")
async def list_runs(project_identifier: str, current_user_id: CurrentUserIdDep, db: DbSessionDep):
    project = await _project(db, project_identifier)
    rows = (await db.execute(select(AndroidTestRun).where(AndroidTestRun.project_id == project.id)
                             .order_by(AndroidTestRun.created_at.desc()).limit(500))).scalars().all()
    return {"total": len(rows), "items": [_run_out(row) for row in rows]}


@router.get("/runs/{run_id}")
async def get_run(project_identifier: str, run_id: str, current_user_id: CurrentUserIdDep, db: DbSessionDep):
    project = await _project(db, project_identifier)
    try:
        run_uuid = UUID(run_id)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Android 运行标识无效") from exc
    run = await db.get(AndroidTestRun, run_uuid)
    if not run or run.project_id != project.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Android 运行记录不存在")
    return _run_out(run)


@router.post("/runs/{run_id}/cancel")
async def cancel_run(project_identifier: str, run_id: str, current_user_id: CurrentUserIdDep, db: DbSessionDep):
    project = await _project(db, project_identifier)
    try:
        run_uuid = UUID(run_id)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Android 运行标识无效") from exc
    run = await db.get(AndroidTestRun, run_uuid)
    if not run or run.project_id != project.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Android 运行记录不存在")
    if run.status != "running":
        raise HTTPException(status.HTTP_409_CONFLICT, "运行已结束，无法取消")
    await cancel(run_id)
    await wait(run_id)
    await db.refresh(run)
    return {"cancelled": True, "status": run.status}
