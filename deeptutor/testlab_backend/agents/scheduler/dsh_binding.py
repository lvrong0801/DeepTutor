"""Server-owned binding for the original run_task_now / ScheduledTaskRun chain."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.scheduled_task import ScheduledTask
from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.security.permissions import can_edit_project


@dataclass(frozen=True)
class PreparedSchedulerBinding:
    binding_file: Path
    session_id: str
    context: dict[str, object]


async def prepare_scheduler_task_binding(
    context: dict[str, object], *, existing_session_id: str | None,
    execution_root: Path, session_factory: async_sessionmaker[AsyncSession],
) -> PreparedSchedulerBinding | None:
    candidate = context.get("schedule_id")
    if candidate in (None, ""):
        return None
    try:
        task_id, user_id = UUID(str(candidate)), UUID(str(context.get("user_id") or ""))
    except (TypeError, ValueError) as error:
        raise PermissionError("Scheduled task candidate is malformed") from error
    session_id = existing_session_id or f"session-{uuid4()}"
    async with session_factory() as db:
        user = await db.get(User, user_id)
        if user is None or not user.is_active:
            raise PermissionError("authenticated scheduler user is unavailable")
        project_id = str(context.get("project_id") or "")
        try:
            project = await db.get(Project, UUID(project_id)) if project_id else (await db.execute(
                select(Project).where(Project.identifier == str(context.get("project_identifier") or "")),
            )).scalar_one_or_none()
        except ValueError as error:
            raise PermissionError("scheduler project candidate is malformed") from error
        if (project is None or project.identifier != str(context.get("project_identifier") or project.identifier)
                or not await can_edit_project(db, user, project.id)):
            raise PermissionError("scheduled task is outside the authenticated project")
        task = await db.get(ScheduledTask, task_id)
        if task is None or task.project_id != project.id or task.status != "active":
            raise PermissionError("selected scheduled task is unavailable")
        # Other modules keep their existing runner until their own business
        # binding has been accepted. A trigger is not an authorization bypass.
        if task.module != "api" or task.target_type != "test_scenarios" or not task.target_ids:
            raise PermissionError("this scheduled task type has no native DSH execution binding")
        binding = {
            "protocol": "testlab.scheduler.runtime.v1", "runId": str(uuid4()),
            "projectId": project.identifier, "userId": str(user.id),
            "sessionId": session_id, "taskId": str(task.id), "targetType": task.target_type,
        }
    binding_file = execution_root / "scheduler-host-selected-binding.json"
    binding_file.write_text(json.dumps(binding, ensure_ascii=False, indent=2), encoding="utf-8")
    return PreparedSchedulerBinding(binding_file=binding_file, session_id=session_id, context={
        **context, "project_id": str(project.id), "project_identifier": project.identifier,
        "user_id": str(user.id), "schedule_id": str(task.id), "scheduler_execution_bound": True,
    })
