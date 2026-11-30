import asyncio
import json
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from deeptutor.testlab_backend.agents.scheduler.dsh_binding import prepare_scheduler_task_binding
from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import DshAgentAssets, DshRunControl, _platform_prompt
from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import _scheduler_plugin_rows
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.project_member import ProjectMember
from deeptutor.testlab_backend.models.scheduled_task import ScheduledTask
from deeptutor.testlab_backend.models.user import User

async def _exercise(tmp_path):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        member, outsider, project_id, task_id, other_task_id = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
        common = dict(project_id=project_id, target_type="test_scenarios", target_ids=[str(uuid4())],
                      trigger_type="once", trigger_config={}, max_rounds=1, rounds_done=0,
                      status="active", created_by=member)
        async with factory() as db:
            db.add(User(id=member, email="schedule@local.invalid", username="schedule", password_hash="not-a-password"))
            db.add(User(id=outsider, email="outsider@local.invalid", username="outsider", password_hash="not-a-password"))
            db.add(Project(id=project_id, identifier="SCHED-LOCAL", name="isolated", created_by=member))
            db.add(ProjectMember(project_id=project_id, user_id=member, role="member"))
            db.add(ScheduledTask(id=task_id, name="selected", module="api", **common))
            db.add(ScheduledTask(id=other_task_id, name="other", module="api", **common))
            await db.commit()
        context = {"project_identifier": "SCHED-LOCAL", "user_id": str(member), "schedule_id": str(task_id)}
        binding = await prepare_scheduler_task_binding(context, existing_session_id=None, execution_root=tmp_path, session_factory=factory)
        assert binding is not None
        grant = json.loads(binding.binding_file.read_text(encoding="utf-8"))
        assert grant["projectId"] == "SCHED-LOCAL" and grant["taskId"] == str(task_id)
        assert "target_config" not in grant and not set(grant) & {"base_url", "llm_api_key"}
        assert await prepare_scheduler_task_binding({}, existing_session_id=None, execution_root=tmp_path, session_factory=factory) is None
        for changed in (
            {**context, "user_id": str(outsider)},
            {**context, "schedule_id": str(uuid4())},
        ):
            with pytest.raises(PermissionError):
                await prepare_scheduler_task_binding(changed, existing_session_id=None, execution_root=tmp_path, session_factory=factory)
        rows = _scheduler_plugin_rows(DshRunControl(origin="isolated-test", scheduler_binding_file=binding.binding_file), binding.context, tmp_path)
        assert len(rows) == 1
        runtime = json.loads((tmp_path / "scheduler-runtime-binding.json").read_text(encoding="utf-8"))
        assert runtime["taskId"] == str(task_id)
        assert "schedulerPeerURLs" in (tmp_path / "scheduler-preload.cjs").read_text(encoding="utf-8")
        assert _scheduler_plugin_rows(DshRunControl(origin="isolated-test"), {}, tmp_path) == []
        with pytest.raises(ValueError, match="ownership differs"):
            _scheduler_plugin_rows(DshRunControl(origin="isolated-test", scheduler_binding_file=binding.binding_file), {
                **binding.context, "project_identifier": "SCHED-OTHER", "project_id": str(uuid4()),
            }, tmp_path)
        prompt = _platform_prompt(DshAgentAssets(agent_slug="scheduler_agent", prompt_base_file=None, prompt_loader=lambda: "SCHED"), False, binding.context)
        assert str(task_id) in prompt and "已触发" in prompt and "不等于执行已通过" in prompt
        assert str(task_id) not in _platform_prompt(DshAgentAssets(agent_slug="scheduler_agent", prompt_base_file=None, prompt_loader=lambda: "SCHED"), False, {"schedule_id": str(task_id)})
    finally:
        await engine.dispose()

def test_scheduler_binding_authenticates_selection_and_installs_native_host(tmp_path):
    asyncio.run(_exercise(tmp_path))
