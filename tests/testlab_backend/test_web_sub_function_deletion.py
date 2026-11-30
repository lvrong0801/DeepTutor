"""Isolated definition deletion tests; never open the development database."""
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from deeptutor.testlab_backend.models.attachment import Attachment, AttachmentEntityType
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.web_function import WebFunction, WebSubFunction
from deeptutor.testlab_backend.models.web_test import WebTest, WebTestResult, WebTestRun
from deeptutor.testlab_backend.services.web_function_service import (
    DeletionRejected,
    WebFunctionService,
    delete_web_sub_function_definition,
)
from deeptutor.testlab_backend.agents.web_mcp.tool_registry import FUNCTION_TOOLS, get_local_tools


@pytest_asyncio.fixture(name="factory")
async def isolated_factory():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as connection:
        await connection.run_sync(lambda sync: Base.metadata.create_all(sync, tables=[
            Project.__table__, WebFunction.__table__, WebSubFunction.__table__,
            WebTest.__table__, WebTestRun.__table__, WebTestResult.__table__, Attachment.__table__,
        ]))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


@pytest.fixture(autouse=True)
def isolate_cleanup_artifacts(tmp_path, monkeypatch):
    """Keep all fixture backups out of the repository's real data directory."""
    from deeptutor.testlab_backend.services import web_artifact_cleanup
    from deeptutor.testlab_backend.services import webtest_workspace

    monkeypatch.setattr(web_artifact_cleanup, "_BACKUP_ROOT", tmp_path / "backups")
    monkeypatch.setattr(webtest_workspace, "_WEBTEST_ROOT", tmp_path / "webtest")


async def scene_records(factory):
    async with factory() as session:
        project = Project(id=uuid4(), identifier="PR-test", name="隔离项目", created_by=uuid4())
        other = Project(id=uuid4(), identifier="PR-other", name="另一项目", created_by=uuid4())
        function = WebFunction(id=uuid4(), project_id=project.id, identifier="WF-test",
                               name="function", display_name="功能", total_sub_functions=2)
        scene = WebSubFunction(id=uuid4(), project_id=project.id, function_id=function.id,
                               identifier="WSF-test-empty", name="empty", display_name="隔离空场景")
        foreign = WebSubFunction(id=uuid4(), project_id=other.id, function_id=function.id,
                                 identifier="WSF-test-foreign", name="foreign", display_name="别项目")
        session.add_all([project, other, function, scene, foreign])
        await session.commit()
        return project, function, scene, foreign


@pytest.mark.asyncio
async def test_preview_then_confirmation_preserves_database_scope(factory):
    _, function, scene, foreign = await scene_records(factory)
    async with factory() as session:
        preview = await delete_web_sub_function_definition(session, "PR-test", str(scene.id))
        assert preview["success"] is True and preview["requires_confirmation"] is True
        assert preview["artifact_counts"] == {"suites": 0, "runs": 0, "attachments": 0}
        assert await session.get(WebSubFunction, scene.id) is not None
    for project_id, target_id, identifier, code in [
        ("PR-test", scene.id, "wrong", "confirmation_mismatch"),
        ("PR-other", scene.id, scene.identifier, "scope_mismatch"),
        ("PR-test", foreign.id, foreign.identifier, "scope_mismatch"),
    ]:
        async with factory() as session:
            with pytest.raises(DeletionRejected) as failure:
                await delete_web_sub_function_definition(
                    session, project_id, str(target_id),
                    expected_identifier=identifier, confirm=True,
                )
            assert failure.value.code == code
            await session.rollback()
        assert await _exists(factory, scene.id)
    async with factory() as session:
        result = await delete_web_sub_function_definition(
            session, "PR-test", str(scene.id),
            expected_identifier="WSF-test-empty", confirm=True,
        )
        assert result["verification"] == {"definition_absent": True, "parent_count_updated": True}
    assert not await _exists(factory, scene.id)
    async with factory() as session:
        assert (await session.get(WebFunction, function.id)).total_sub_functions == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("artifact", ["suite", "attachment"])
async def test_definition_never_cascades_artifacts(factory, artifact):
    _, function, scene, _ = await scene_records(factory)
    async with factory() as session:
        if artifact == "suite":
            session.add(WebTest(id=uuid4(), project_id=scene.project_id, function_id=function.id,
                                sub_function_id=scene.id, identifier="WT-sensitive", name="受保护套件", script_path=""))
        else:
            session.add(Attachment(id=uuid4(), entity_type=AttachmentEntityType.WEB_TEST_PLAN,
                                   entity_id=scene.id, project_id=scene.project_id,
                                   file_name="plan", file_size=3, content_type="application/json",
                                   object_name=f"web-tests/PR-test/sub-functions/{scene.id}/plan.json"))
        await session.commit()
        with pytest.raises(DeletionRejected) as failure:
            await delete_web_sub_function_definition(session, "PR-test", str(scene.id))
        await session.rollback()
        assert failure.value.code == "scene_not_empty"
        assert failure.value.result["artifact_counts"][artifact + "s"] == 1
        with pytest.raises(DeletionRejected):
            await delete_web_sub_function_definition(
                session, "PR-test", str(scene.id),
                expected_identifier=scene.identifier, confirm=True,
            )
        await session.rollback()
    assert await _exists(factory, scene.id)


@pytest.mark.asyncio
async def test_tool_never_accepts_boolean_as_human_confirmation(factory, monkeypatch):
    from deeptutor.testlab_backend.agents.web_mcp.tools import function_tools
    from deeptutor.testlab_backend.services.destructive_confirmation import AUTHORIZATION_KEY

    _, _, scene, _ = await scene_records(factory)
    touched = AsyncMock(wraps=function_tools.delete_web_sub_function_definition)
    monkeypatch.setattr(function_tools, "delete_web_sub_function_definition", touched)
    monkeypatch.setattr(function_tools, "async_session_factory", factory)
    monkeypatch.setenv("TESTLAB_PROJECT_IDENTIFIER", "PR-test")
    for kwargs in [
        {"sub_function_id": str(scene.id), "expected_identifier": scene.identifier},
        {"sub_function_id": str(scene.id), "expected_identifier": scene.identifier, "confirm": True},
    ]:
        result = await function_tools.delete_web_sub_function.ainvoke(kwargs)
        assert result["success"] is True if "confirm" not in kwargs else result["code"] == "human_confirmation_required"
    assert touched.await_count == 1
    assert await _exists(factory, scene.id)

    approval = {"action": "delete_web_sub_function", "project_identifier": "PR-test",
                "sub_function_id": str(scene.id), "expected_identifier": scene.identifier}
    scope = {"configurable": {AUTHORIZATION_KEY: approval}}
    result = await function_tools.delete_web_sub_function.ainvoke(
        {"sub_function_id": str(scene.id), "expected_identifier": scene.identifier, "confirm": True},
        config=scope,
    )
    assert result["verification"]["definition_absent"] is True
    assert not await _exists(factory, scene.id)


@pytest.mark.asyncio
async def test_failure_leaves_scene_and_parent_count(factory, monkeypatch):
    _, function, scene, _ = await scene_records(factory)
    async with factory() as session:
        async def fail_commit():
            raise RuntimeError("simulated failure")
        monkeypatch.setattr(session, "commit", fail_commit)
        with pytest.raises(RuntimeError, match="simulated failure"):
            await delete_web_sub_function_definition(
                session, "PR-test", str(scene.id), expected_identifier=scene.identifier, confirm=True,
            )
        await session.rollback()
    assert await _exists(factory, scene.id)
    async with factory() as session:
        assert (await session.get(WebFunction, function.id)).total_sub_functions == 2


@pytest.mark.asyncio
async def test_legacy_api_commits_deletion_and_counter(factory):
    _, function, scene, _ = await scene_records(factory)
    async with factory() as session:
        await WebFunctionService(session).delete_web_sub_function(
            str(scene.id), "PR-test", expected_identifier=scene.identifier, confirm=True,
            session_factory=factory,
        )
    assert not await _exists(factory, scene.id)
    async with factory() as session:
        assert (await session.get(WebFunction, function.id)).total_sub_functions == 1


@pytest.mark.asyncio
async def test_ui_delete_route_previews_then_passes_explicit_confirmation():
    from unittest.mock import AsyncMock
    from deeptutor.testlab_backend.api.v2.web_functions import (
        DeleteWebSubFunctionRequest, delete_web_sub_function,
    )

    service = AsyncMock()
    service.delete_web_sub_function.side_effect = [
        {"requires_confirmation": True, "scene_identifier": "WSF-test-empty"},
        {"requires_confirmation": False, "verification": {"definition_absent": True}},
    ]
    preview = await delete_web_sub_function("PR-test", "scene-id", service, None)
    assert preview.data["requires_confirmation"] is True
    assert service.delete_web_sub_function.call_args_list[0].kwargs == {
        "project_identifier": "PR-test", "sub_function_id": "scene-id",
        "confirm": False, "expected_identifier": None,
    }
    result = await delete_web_sub_function(
        "PR-test", "scene-id", service,
        DeleteWebSubFunctionRequest(confirm=True, expected_identifier="WSF-test-empty"),
    )
    assert result.data["verification"] == {"definition_absent": True}
    assert service.delete_web_sub_function.call_args_list[1].kwargs == {
        "project_identifier": "PR-test", "sub_function_id": "scene-id",
        "confirm": True, "expected_identifier": "WSF-test-empty",
    }


def test_actual_web_registry_and_prompt_separate_the_two_operations():
    from deeptutor.testlab_backend.agents.web_mcp.profile import SYSTEM_PROMPT
    names = {tool.name for tool in FUNCTION_TOOLS}
    assert "delete_web_sub_function" in names
    assert "clear_web_sub_function_artifacts" not in names
    assert "delete_web_sub_function" in {tool.name for tool in get_local_tools()}
    for text in ["confirm=False", "confirm=True", "确认删除场景 WSF-xxxx",
                 "确认清理场景 WSF-xxxx", "管理请求不打开浏览器",
                 "verification.database_empty/objects_absent/workspaces_absent=true",
                 "禁止通过浏览器猜测平台内部 REST API"]:
        assert text in SYSTEM_PROMPT


async def _exists(factory, scene_id):
    async with factory() as session:
        return (await session.execute(select(WebSubFunction).where(
            WebSubFunction.id == scene_id,
        ))).scalar_one_or_none() is not None
