"""Server-authorized, read-only binding to an existing SQLite InfraTarget."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from deeptutor.testlab_backend.models.infra_target import InfraTarget
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.security.permissions import can_edit_project


@dataclass(frozen=True)
class PreparedInfraBinding:
    binding_file: Path
    session_id: str
    context: dict[str, object]


async def prepare_infra_sql_binding(
    context: dict[str, object], *, existing_session_id: str | None,
    execution_root: Path, session_factory: async_sessionmaker[AsyncSession],
) -> PreparedInfraBinding | None:
    if not context.get("infra_target_id"):
        return None
    try:
        target_id, user_id = UUID(str(context["infra_target_id"])), UUID(str(context.get("user_id") or ""))
    except (TypeError, ValueError, KeyError) as error:
        raise PermissionError("Infra target candidate is malformed") from error
    async with session_factory() as db:
        user = await db.get(User, user_id)
        project_id = str(context.get("project_id") or "")
        try:
            project = await db.get(Project, UUID(project_id)) if project_id else (await db.execute(
                select(Project).where(Project.identifier == str(context.get("project_identifier") or "")),
            )).scalar_one_or_none()
        except ValueError as error:
            raise PermissionError("Infra project candidate is malformed") from error
        target = await db.get(InfraTarget, target_id)
        if (user is None or not user.is_active or project is None
                or project.identifier != str(context.get("project_identifier") or project.identifier)
                or not await can_edit_project(db, user, project.id)):
            raise PermissionError("Infra target is outside the authenticated project")
        if target is None or target.project_id != project.id or target.kind != "sqlite" or target.allow_write:
            raise PermissionError("only an existing read-only SQLite target can use this native DSH slice")
        try:
            database = Path(target.database).resolve(strict=True)
        except (OSError, ValueError) as error:
            raise PermissionError("selected SQLite file is unavailable") from error
        if not database.is_file():
            raise PermissionError("selected SQLite target is not a regular file")
        binding = {
            "protocol": "testlab.infra.runtime.v1", "runId": str(uuid4()),
            "projectId": project.identifier, "userId": str(user.id),
            "sessionId": existing_session_id or f"session-{uuid4()}",
            "targetId": str(target.id), "targetName": target.name,
            # This exact directory is derived from the already registered file;
            # the model can select neither a path nor a different database.
            "workspaceRoot": str(database.parent), "databaseFile": str(database),
            "queryMaxBytes": 8192,
        }
    binding_file = execution_root / "infra-host-selected-binding.json"
    binding_file.write_text(json.dumps(binding, ensure_ascii=False, indent=2), encoding="utf-8")
    return PreparedInfraBinding(binding_file=binding_file, session_id=binding["sessionId"], context={
        **context, "project_id": str(project.id), "project_identifier": project.identifier,
        "user_id": str(user.id), "infra_target_id": str(target.id),
        "infra_target_name": target.name, "infra_execution_bound": True,
    })
