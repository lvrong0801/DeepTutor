"""API specification history and explicitly authorized contract exploration."""

import asyncio
from datetime import datetime, timezone
import logging

from uuid import UUID

logger = logging.getLogger(__name__)
from fastapi import APIRouter, HTTPException
from sqlalchemy import select

from deeptutor.testlab_backend.api.deps import CurrentUserDep, DbSessionDep
from deeptutor.testlab_backend.models.api_contract import APIContractExplorationRun, APISpecVersion
from deeptutor.testlab_backend.models.dataset import Dataset
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.schemas.api_contract import ContractExplorationRequest
from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.security.permissions import can_edit_project, can_view_project
from deeptutor.testlab_backend.services.contract_exploration import (
    authorized_headers, filtered_spec, run_exploration, validate_policy,
)
from deeptutor.testlab_backend.services.subprocess_utils import ToolExecutionError
from deeptutor.testlab_backend.config.database import async_session_factory

router = APIRouter()


async def project_or_404(db, identifier: str, user: User) -> Project:
    project = (await db.execute(select(Project).where(Project.identifier == identifier))).scalar_one_or_none()
    if not project or not await can_edit_project(db, user, project.id):
        raise HTTPException(status_code=404, detail="项目不存在或当前用户不是项目成员")
    return project


async def readable_exploration_or_404(db, run_id: str, user: User) -> APIContractExplorationRun:
    try:
        identifier = UUID(run_id)
    except (ValueError, AttributeError, TypeError) as exc:
        raise HTTPException(status_code=404, detail="契约探索记录不存在或当前用户不可访问") from exc
    row = await db.get(APIContractExplorationRun, identifier)
    if not row or not await can_view_project(db, user, row.project_id):
        raise HTTPException(status_code=404, detail="契约探索记录不存在或当前用户不可访问")
    return row


@router.get("/projects/{project_identifier}/api-spec-versions")
async def spec_versions(project_identifier: str, current_user: CurrentUserDep, db: DbSessionDep):
    project = (await db.execute(select(Project).where(Project.identifier == project_identifier))).scalar_one_or_none()
    if not project or not await can_view_project(db, current_user, project.id):
        raise HTTPException(status_code=404, detail="项目不存在或当前用户不可访问")
    rows = (await db.execute(select(APISpecVersion).where(
        APISpecVersion.project_id == project.id,
    ).order_by(APISpecVersion.created_at.desc()).limit(100))).scalars().all()
    return [{"id": str(row.id), "content_hash": row.content_hash, "source": row.source,
             "state": row.state, "contract_check": row.contract_check,
             "created_at": row.created_at.isoformat() if row.created_at else None} for row in rows]


async def _finish_exploration(run_id: UUID, request: ContractExplorationRequest,
                              spec: dict, headers: dict[str, str]) -> None:
    started = datetime.now(timezone.utc)
    try:
        validate_policy(request)
        report = await run_exploration(request, spec, headers=headers)
        status, error = report["status"], None
    except (ToolExecutionError, ValueError) as exc:
        report, status, error = None, "error", str(exc)
        logger.error("Authorized contract exploration failed: %s", error)
    except Exception:
        report, status, error = None, "error", "探索执行异常，未产生可验收结果"
        logger.exception("Unexpected contract exploration failure: %s", run_id)
    finally:
        finished_at = datetime.now(timezone.utc)
        async with async_session_factory() as db:
            row = await db.get(APIContractExplorationRun, run_id)
            if row is not None:
                row.status, row.report, row.error_message = status, report, error
                row.finished_at = finished_at
                # SQLite used by isolated regression stores naive datetimes; the
                # persisted duration is always calculated from the actual start.
                row_start = started if row.created_at is None else (
                    row.created_at.replace(tzinfo=timezone.utc)
                    if row.created_at.tzinfo is None else row.created_at
                )
                row.duration_ms = max(0, int((finished_at - row_start).total_seconds() * 1000))
                await db.commit()


@router.post("/projects/{project_identifier}/api-contract-explorations", status_code=202)
async def authorize_exploration(
    project_identifier: str, request: ContractExplorationRequest,
    current_user: CurrentUserDep, db: DbSessionDep,
):
    """Create a real run only after resolving the explicitly selected test credentials."""
    project = await project_or_404(db, project_identifier, current_user)
    version = await db.get(APISpecVersion, request.spec_version_id)
    if not version or version.project_id != project.id or version.state != "confirmed" or not version.contract_check:
        raise HTTPException(status_code=409, detail="只能选择当前项目已确认且有契约检查报告的规格修订")
    if version.contract_check.get("status") not in {"baseline", "unchanged", "reviewed", "approved"}:
        raise HTTPException(status_code=409, detail="该规格版本没有可执行的契约检查结论")
    dataset = await db.get(Dataset, UUID(request.auth_dataset_id))
    if not dataset or dataset.project_id != project.id or dataset.module != "api":
        raise HTTPException(status_code=409, detail="请选择本项目 API 测试数据集中的明确账号/凭证")
    try:
        headers = authorized_headers(dataset.content)
        validate_policy(request)
        # Validate operation selection before committing a queued run.
        filtered_spec(version.spec, request.operations, request.base_url)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    run = APIContractExplorationRun(
        project_id=project.id, spec_version_id=version.id, environment=request.environment,
        base_url=request.base_url, auth_dataset_id=request.auth_dataset_id,
        operations=request.operations,
        policy={**request.model_dump(mode="json"), "tool": "schemathesis", "credentials_in_report": False},
        status="queued", created_by=current_user.id,
    )
    db.add(run)
    await db.commit()
    task = asyncio.create_task(_finish_exploration(run.id, request, version.spec, headers))
    task.add_done_callback(lambda completed: completed.exception() if not completed.cancelled() else None)
    return {"id": str(run.id), "status": run.status, "message": "已启动受控探索；结果以运行记录为准"}


@router.get("/api-contract-explorations/{run_id}")
async def exploration_result(run_id: str, current_user: CurrentUserDep, db: DbSessionDep):
    row = await readable_exploration_or_404(db, run_id, current_user)
    return {"id": str(row.id), "status": row.status, "operations": row.operations,
            "policy": row.policy, "report": row.report, "error_message": row.error_message,
            "duration_ms": row.duration_ms, "created_at": row.created_at.isoformat() if row.created_at else None,
            "finished_at": row.finished_at.isoformat() if row.finished_at else None}
