"""Read-only progress transport for ephemeral, authenticated API agent tools."""
from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy import select

from deeptutor.testlab_backend.api.deps import CurrentUserIdDep, DbSessionDep
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.project_member import ProjectMember
from deeptutor.testlab_backend.services import case_gen_state
from deeptutor.testlab_backend.services.api_case_pipeline import task_manager

router = APIRouter()


@router.get("/api-case-gen-tasks/{task_id}/progress", include_in_schema=False)
async def task_progress(
    task_id: str,
    request: Request,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
    after: int = Query(0, ge=0),
):
    state = await case_gen_state.read_events(task_id, after)
    if state is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    if not await case_gen_state.is_internal_task_actor(db, request, user_id):
        from uuid import UUID

        project = (
            await db.execute(select(Project).where(Project.id == UUID(state["project_id"])))
        ).scalar_one_or_none()
        if project is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        membership = (
            await db.execute(select(ProjectMember).where(
                ProjectMember.project_id == project.id,
                ProjectMember.user_id == user_id,
            ))
        ).scalar_one_or_none()
        if project.created_by != user_id and membership is None:
            raise HTTPException(status_code=403, detail="无权读取该项目任务")
    summary = next((e for e in reversed(state["events"]) if e.get("type") == "summary"), None)
    return {**state, "runner_active": task_manager.has_runner(task_id), "summary": summary}
