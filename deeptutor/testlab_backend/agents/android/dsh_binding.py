"""Authenticate the page's Android scenario before granting its original parent runner."""
from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from deeptutor.testlab_backend.config.settings import settings
from deeptutor.testlab_backend.models.android_test import AndroidTestScenario
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.security.permissions import can_edit_project


@dataclass(frozen=True)
class PreparedAndroidBinding:
    binding_file: Path
    session_id: str
    context: dict[str, object]


async def prepare_android_scenario_binding(
    context: dict[str, object], *, existing_session_id: str | None,
    execution_root: Path, session_factory: async_sessionmaker[AsyncSession],
) -> PreparedAndroidBinding | None:
    if not context.get("scenario_id"):
        return None
    try:
        scenario_id = UUID(str(context["scenario_id"]))
        user_id = UUID(str(context.get("user_id") or ""))
    except (TypeError, ValueError, KeyError) as error:
        raise PermissionError("Android scenario candidate is malformed") from error
    async with session_factory() as db:
        user = await db.get(User, user_id)
        project_id = str(context.get("project_id") or "")
        try:
            project = await db.get(Project, UUID(project_id)) if project_id else (await db.execute(
                select(Project).where(Project.identifier == str(context.get("project_identifier") or "")),
            )).scalar_one_or_none()
        except ValueError as error:
            raise PermissionError("Android project candidate is malformed") from error
        scenario = await db.get(AndroidTestScenario, scenario_id)
        if (user is None or not user.is_active or project is None
                or project.identifier != str(context.get("project_identifier") or project.identifier)
                or not await can_edit_project(db, user, project.id)):
            raise PermissionError("Android scenario is outside the authenticated project")
        if scenario is None or scenario.project_id != project.id or not scenario.script_path:
            raise PermissionError("selected Android scenario has no authorized script attachment")
        requested_device = str(context.get("device_id") or scenario.device_id or "default")
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", requested_device):
            raise PermissionError("Android device candidate is malformed")
        if requested_device != "default":
            from deeptutor.testlab_backend.agents.android.tools.device_tools import list_android_devices
            devices = json.loads(await list_android_devices.ainvoke({}))
            visible = [row["id"] for row in devices.get("devices", []) if row.get("status") == "device"]
            if requested_device not in visible:
                raise PermissionError("selected Android device is not connected and authorized")
        try:
            timeout = int(context.get("android_timeout_seconds") or 300)
        except (TypeError, ValueError) as error:
            raise PermissionError("Android timeout is malformed") from error
        if not 1 <= timeout <= 3600:
            raise PermissionError("Android timeout is outside its existing 1~3600 second bound")
        from deeptutor.testlab_backend.services.android_runner import workspace_root
        binding = {
            "protocol": "testlab.android.runtime.v1", "runId": str(uuid4()),
            "projectId": project.identifier, "userId": str(user.id),
            "sessionId": existing_session_id or f"session-{uuid4()}",
            "executable": shutil.which("adb") or "adb",
            "auditFile": str(workspace_root() / "runtime" / project.identifier / "adb-audit.jsonl"),
            "deviceIds": [requested_device], "scenarioIds": [str(scenario.id)],
            "scriptWorkspace": str(workspace_root()), "scriptTimeoutSeconds": timeout,
            "timeoutMs": 5000, "outputMaxBytes": 65_536, "maxConcurrent": 1,
        }
    binding_file = execution_root / "android-host-selected-binding.json"
    binding_file.write_text(json.dumps(binding, ensure_ascii=False, indent=2), encoding="utf-8")
    return PreparedAndroidBinding(binding_file=binding_file, session_id=binding["sessionId"], context={
        **context, "project_id": str(project.id), "project_identifier": project.identifier,
        "user_id": str(user.id), "scenario_id": str(scenario.id),
        "device_id": requested_device, "android_execution_bound": True,
    })
