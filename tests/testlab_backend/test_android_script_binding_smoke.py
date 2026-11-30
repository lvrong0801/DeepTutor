"""Android 脚本附件绑定的隔离冒烟，不上传 MinIO、不运行 Vitest/Midscene。"""
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from deeptutor.testlab_backend.agents.android.tools import artifact_tools
from deeptutor.testlab_backend.api.v2.android_tests import (
    BindScriptRequest, bind_scenario_script, list_script_attachments,
)
from deeptutor.testlab_backend.models.android_test import AndroidTestScenario
from deeptutor.testlab_backend.models.attachment import Attachment, AttachmentEntityType
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.services.android_test_service import AndroidTestService


class FakeFactory:
    def __init__(self, factory): self.factory = factory
    def __call__(self): return self.factory()
    async def __aenter__(self):
        self.session = self.factory()
        return self.session
    async def __aexit__(self, *_): await self.session.close()


@pytest_asyncio.fixture
async def factory():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(lambda conn: Base.metadata.create_all(conn, tables=[
            Project.__table__, AndroidTestScenario.__table__, Attachment.__table__,
        ]))
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def seed(factory):
    owner = uuid4()
    first = Project(id=uuid4(), identifier="PR-1", name="本项目", created_by=owner)
    second = Project(id=uuid4(), identifier="PR-2", name="其他项目", created_by=uuid4())
    scenario = AndroidTestScenario(project_id=first.id, identifier="AND-1", name="登录")
    foreign_scenario = AndroidTestScenario(project_id=second.id, identifier="AND-2", name="外部场景")
    async with factory() as session:
        session.add_all([first, second, scenario, foreign_scenario])
        await session.commit()
        values = [
            ("login.TS", f"android-tests/PR-1/script/{uuid4()}-login.TS", first.id),
            ("notes.txt", f"android-tests/PR-1/script/{uuid4()}-notes.txt", foreign_scenario.id),
            ("misplaced.ts", f"other-tests/PR-1/script/{uuid4()}-misplaced.ts", first.id),
            ("foreign.ts", f"android-tests/PR-2/script/{uuid4()}-foreign.ts", second.id),
        ]
        attachments = [Attachment(entity_type=AttachmentEntityType.TEST_RESULT,
                                  entity_id=project_id, project_id=project_id,
                                  file_name=name, file_size=1, content_type="text/plain",
                                  object_name=object_name, created_by="test")
                       for name, object_name, project_id in values]
        attachments[1].project_id = first.id
        attachments[1].entity_id = first.id
        session.add_all(attachments)
        await session.commit()
    return first, second, scenario, foreign_scenario, attachments


@pytest.mark.asyncio
async def test_attachment_list_and_bind_only_same_project_script(factory):
    _, _, scenario, _, attachments = await seed(factory)
    async with factory() as session:
        result = await list_script_attachments("PR-1", "user", session)
        assert [item["file_name"] for item in result["items"]] == ["login.TS"]
        assert result["total"] == 1
        bound = await bind_scenario_script(
            "PR-1", str(scenario.id), BindScriptRequest(attachment_id=str(attachments[0].id)),
            "user", session, AndroidTestService(session),
        )
        assert bound["script_path"] == attachments[0].object_name


@pytest.mark.asyncio
@pytest.mark.parametrize("attachment_index", [1, 2, 3])
async def test_bind_rejects_bad_file_or_project_or_directory_without_mutation(factory, attachment_index):
    _, _, scenario, _, attachments = await seed(factory)
    async with factory() as session:
        with pytest.raises(HTTPException) as exc:
            await bind_scenario_script(
                "PR-1", str(scenario.id),
                BindScriptRequest(attachment_id=str(attachments[attachment_index].id)),
                "user", session, AndroidTestService(session),
            )
        assert exc.value.status_code == 400
        await session.rollback()
        assert (await session.get(AndroidTestScenario, scenario.id)).script_path is None


@pytest.mark.asyncio
async def test_bind_rejects_foreign_scenario(factory):
    _, _, _, foreign_scenario, attachments = await seed(factory)
    async with factory() as session:
        with pytest.raises(HTTPException) as exc:
            await bind_scenario_script(
                "PR-1", str(foreign_scenario.id),
                BindScriptRequest(attachment_id=str(attachments[0].id)),
                "user", session, AndroidTestService(session),
            )
        assert exc.value.status_code == 404
        await session.rollback()
        assert (await session.get(AndroidTestScenario, foreign_scenario.id)).script_path is None


@pytest.mark.asyncio
async def test_agent_saved_script_commits_binding_to_current_scenario(factory, monkeypatch):
    _, _, scenario, _, _ = await seed(factory)
    monkeypatch.setattr(artifact_tools, "async_session_factory", FakeFactory(factory))
    saved = {"success": True, "attachment_id": str(uuid4()), "file_name": "login.spec.ts",
             "object_name": "android-tests/PR-1/script/login.spec.ts"}
    monkeypatch.setattr(artifact_tools, "_save_android_artifact", AsyncMock(return_value=saved))
    result = await artifact_tools.save_android_test_script.coroutine(
        project_identifier="PR-1", script_content="// mock only",
        file_name="login.spec.ts", scenario_id=str(scenario.id),
    )
    assert result["script_bound"] is True and result["binding"]["success"] is True
    async with factory() as session:
        assert (await session.get(AndroidTestScenario, scenario.id)).script_path == saved["object_name"]


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario_key, file_name", [
    ("foreign", "login.spec.ts"),
    ("missing", "login.spec.ts"),
    ("invalid", "login.spec.ts"),
    ("current", "login.txt"),
])
async def test_agent_saved_but_unbound_is_explicit(factory, monkeypatch, scenario_key, file_name):
    _, _, scenario, foreign, _ = await seed(factory)
    monkeypatch.setattr(artifact_tools, "async_session_factory", FakeFactory(factory))
    saved = {"success": True, "attachment_id": str(uuid4()), "file_name": file_name,
             "object_name": f"android-tests/PR-1/script/{file_name}"}
    monkeypatch.setattr(artifact_tools, "_save_android_artifact", AsyncMock(return_value=saved))
    scenario_id = {"foreign": str(foreign.id), "missing": str(uuid4()), "invalid": "bad-uuid",
                   "current": str(scenario.id)}[scenario_key]
    result = await artifact_tools.save_android_test_script.coroutine(
        project_identifier="PR-1", script_content="// mock only",
        file_name=file_name, scenario_id=scenario_id,
    )
    assert result["success"] is True and result["script_bound"] is False
    assert "未绑定" in result["binding"]["error"]
    async with factory() as session:
        assert (await session.get(AndroidTestScenario, scenario.id)).script_path is None
        assert (await session.get(AndroidTestScenario, foreign.id)).script_path is None
