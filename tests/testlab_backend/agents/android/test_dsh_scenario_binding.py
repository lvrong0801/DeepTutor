import asyncio
import json
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from deeptutor.testlab_backend.agents.android.dsh_binding import prepare_android_scenario_binding
from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import DshAgentAssets, _platform_prompt
from deeptutor.testlab_backend.models.android_test import AndroidTestScenario
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.project_member import ProjectMember
from deeptutor.testlab_backend.models.user import User

async def _exercise(tmp_path, monkeypatch):
    from deeptutor.testlab_backend.config.settings import settings
    monkeypatch.setattr(settings, "android_workspace_root", str(tmp_path / "workspace"))
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        user, outsider, project_id, scenario_id, other_id = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
        async with factory() as db:
            db.add(User(id=user, email="android@local.invalid", username="android", password_hash="not-a-password"))
            db.add(User(id=outsider, email="other@local.invalid", username="other", password_hash="not-a-password"))
            db.add(Project(id=project_id, identifier="ANDROID-LOCAL", name="isolated", created_by=user))
            db.add(ProjectMember(project_id=project_id, user_id=user, role="member"))
            db.add(AndroidTestScenario(id=scenario_id, project_id=project_id, identifier="AS-ONE", name="selected", script_path="saved-object.spec.ts", device_id="default"))
            db.add(AndroidTestScenario(id=other_id, project_id=project_id, identifier="AS-NONE", name="without-script"))
            await db.commit()
        context = {"project_identifier": "ANDROID-LOCAL", "user_id": str(user), "scenario_id": str(scenario_id)}
        bound = await prepare_android_scenario_binding(context, existing_session_id=None, execution_root=tmp_path, session_factory=factory)
        assert bound is not None
        grant = json.loads(bound.binding_file.read_text(encoding="utf-8"))
        assert grant["scenarioIds"] == [str(scenario_id)] and grant["projectId"] == "ANDROID-LOCAL"
        assert "script_path" not in grant and "saved-object.spec.ts" not in bound.binding_file.read_text(encoding="utf-8")
        assert await prepare_android_scenario_binding({}, existing_session_id=None, execution_root=tmp_path, session_factory=factory) is None
        for changed in (
            {**context, "user_id": str(outsider)},
            {**context, "scenario_id": str(uuid4())},
            {**context, "scenario_id": str(other_id)},
            {**context, "device_id": "../../arbitrary"},
        ):
            with pytest.raises(PermissionError):
                await prepare_android_scenario_binding(changed, existing_session_id=None, execution_root=tmp_path, session_factory=factory)
        prompt = _platform_prompt(DshAgentAssets(agent_slug="android_agent", prompt_base_file=None, prompt_loader=lambda: "ANDROID"), False, bound.context)
        assert str(scenario_id) in prompt and "AndroidTestRun" in prompt and "附件对象名" in prompt
        assert str(scenario_id) not in _platform_prompt(DshAgentAssets(agent_slug="android_agent", prompt_base_file=None, prompt_loader=lambda: "ANDROID"), False, context)
    finally:
        await engine.dispose()

def test_android_binding_checks_owner_scenario_and_device(tmp_path, monkeypatch):
    asyncio.run(_exercise(tmp_path, monkeypatch))
