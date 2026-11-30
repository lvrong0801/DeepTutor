import asyncio
import json
import sqlite3
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from deeptutor.testlab_backend.agents.infra.dsh_binding import prepare_infra_sql_binding
from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import DshAgentAssets, _platform_prompt
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.infra_target import InfraTarget
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.project_member import ProjectMember
from deeptutor.testlab_backend.models.user import User

async def _exercise(tmp_path):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sqlite3.connect(tmp_path / "only-authorized.sqlite").close()
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        user, outsider, project_id, target_id, other_target_id = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
        async with factory() as db:
            db.add(User(id=user, email="infra@local.invalid", username="infra", password_hash="not-a-password"))
            db.add(User(id=outsider, email="outsider@local.invalid", username="outsider", password_hash="not-a-password"))
            db.add(Project(id=project_id, identifier="INFRA-LOCAL", name="isolated", created_by=user))
            db.add(ProjectMember(project_id=project_id, user_id=user, role="member"))
            db.add(InfraTarget(id=target_id, project_id=project_id, identifier="IT-SQLITE", name="authorized", kind="sqlite", database=str(tmp_path / "only-authorized.sqlite"), allow_write=False))
            db.add(InfraTarget(id=other_target_id, project_id=project_id, identifier="IT-PG", name="not-this-slice", kind="postgres", host="127.0.0.1"))
            await db.commit()
        context = {"project_identifier": "INFRA-LOCAL", "user_id": str(user), "infra_target_id": str(target_id)}
        bound = await prepare_infra_sql_binding(context, existing_session_id=None, execution_root=tmp_path, session_factory=factory)
        assert bound is not None
        grant = json.loads(bound.binding_file.read_text(encoding="utf-8"))
        assert grant["targetId"] == str(target_id) and grant["targetName"] == "authorized"
        assert grant["queryMaxBytes"] == 8192 and "password" not in grant and "ssh_key_path" not in grant
        assert await prepare_infra_sql_binding({}, existing_session_id=None, execution_root=tmp_path, session_factory=factory) is None
        for changed in (
            {**context, "user_id": str(outsider)}, {**context, "infra_target_id": str(other_target_id)},
            {**context, "infra_target_id": str(uuid4())},
        ):
            with pytest.raises(PermissionError):
                await prepare_infra_sql_binding(changed, existing_session_id=None, execution_root=tmp_path, session_factory=factory)
        prompt = _platform_prompt(DshAgentAssets(agent_slug="infra_agent", prompt_base_file=None, prompt_loader=lambda: "INFRA"), False, bound.context)
        assert "authorized" in prompt and "write=false" in prompt
        assert "authorized" not in _platform_prompt(DshAgentAssets(agent_slug="infra_agent", prompt_base_file=None, prompt_loader=lambda: "INFRA"), False, context)
    finally:
        await engine.dispose()

def test_infra_target_binding_authenticates_read_only_sqlite(tmp_path):
    asyncio.run(_exercise(tmp_path))
