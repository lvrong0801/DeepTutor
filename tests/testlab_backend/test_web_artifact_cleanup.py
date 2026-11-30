"""Isolated scope/backup tests; no development DB, storage, or real workspace writes."""
import asyncio
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from unittest.mock import Mock
from zipfile import ZipFile

import pytest
import pytest_asyncio
from sqlalchemy import inspect as sqlalchemy_inspect, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from deeptutor.testlab_backend.config.minio_client import MinIOError
from deeptutor.testlab_backend.models.attachment import Attachment, AttachmentEntityType
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.web_function import WebFunction, WebSubFunction
from deeptutor.testlab_backend.models.web_test import WebTest, WebTestResult, WebTestRun
from deeptutor.testlab_backend.services import web_artifact_cleanup as cleanup
from deeptutor.testlab_backend.services.webtest_workspace import suite_dir


@pytest_asyncio.fixture(name="factory")
async def make_factory(monkeypatch, tmp_path):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as connection:
        await connection.run_sync(lambda sync: Base.metadata.create_all(sync, tables=[
            Project.__table__, WebFunction.__table__, WebSubFunction.__table__,
            WebTest.__table__, WebTestRun.__table__, WebTestResult.__table__, Attachment.__table__,
        ]))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(cleanup.webtest_workspace, "_WEBTEST_ROOT", tmp_path / "webtest")
    monkeypatch.setattr(cleanup, "_BACKUP_ROOT", tmp_path / "backups")
    yield factory
    await engine.dispose()


async def prepared(factory):
    async with factory() as session:
        project = Project(id=uuid4(), identifier="PR-1", name="项目", created_by=uuid4())
        function = WebFunction(id=uuid4(), project_id=project.id, identifier="WF", name="func",
                               display_name="功能", total_sub_functions=2)
        scene_uuid = uuid4()
        scene = WebSubFunction(id=scene_uuid, project_id=project.id, function_id=function.id,
                               identifier="WSF-1002", name="scene", display_name="目标")
        protected_id = uuid4()
        protected = WebSubFunction(id=protected_id, project_id=project.id, function_id=function.id,
                                   identifier="WSF-1045", name="protected", display_name="保护")
        test = WebTest(id=uuid4(), project_id=project.id, sub_function_id=scene.id,
                       function_id=function.id, identifier="WT-old", name="旧脚本", script_path="")
        protected_test = WebTest(id=uuid4(), project_id=project.id, sub_function_id=protected.id,
                                 function_id=function.id, identifier="WT-protected", name="保留脚本", script_path="")
        run = WebTestRun(id=uuid4(), project_id=project.id, web_test_id=test.id, identifier="WTR-old",
                         status="failed", execution_config={"selected_scenarios": [{"scenario_id": str(scene.id)}]})
        shared = WebTestRun(id=uuid4(), project_id=project.id, web_test_id=test.id, identifier="WTR-shared",
                            status="completed", execution_config={"selected_scenarios": [
                                {"scenario_id": str(scene.id)}, {"scenario_id": str(protected_id),
                                 "web_test_id": str(protected_test.id)},
                            ]})
        owned_result = WebTestResult(id=uuid4(), test_run_id=run.id, web_test_id=test.id,
                                     scenario_name="登录", page_url="http://test.invalid", test_type="assertion", status="passed")
        shared_result_id = uuid4()
        shared_result = WebTestResult(id=shared_result_id, test_run_id=shared.id, web_test_id=test.id,
                                      scenario_name="共享登录", page_url="http://test.invalid", test_type="assertion", status="passed")
        session.add_all([project, function, scene, protected, test, protected_test, run, shared, owned_result, shared_result])
        await session.flush()
        session.add_all([
            Attachment(id=uuid4(), entity_type=AttachmentEntityType.WEB_TEST_REPORT,
                       entity_id=scene.id, project_id=project.id, file_name="legacy.zip", file_size=3,
                       content_type="application/zip", object_name=f"web-tests/PR-1/sub-functions/{scene.id}/test-report-old.zip"),
            Attachment(id=uuid4(), entity_type=AttachmentEntityType.TEST_RESULT,
                       entity_id=owned_result.id, project_id=project.id, file_name="evidence", file_size=3,
                       content_type="image/png", object_name=f"web-tests/PR-1/runs/{run.id}/screenshots/result.png"),
            Attachment(id=uuid4(), entity_type=AttachmentEntityType.TEST_RESULT,
                       entity_id=shared_result.id, project_id=project.id, file_name="evidence", file_size=3,
                       content_type="application/json", object_name=f"shared-evidence/{shared_result.id}/result.json"),
        ])
        await session.flush()
        path = suite_dir(project.identifier, test.identifier)
        path.mkdir(parents=True, exist_ok=True)
        (path / "test_old.py").write_text("old test", encoding="utf-8")
        test.script_path = (path / "test_old.py").relative_to(cleanup.webtest_workspace.webtest_root()).as_posix()
        shared_result_path = f"shared-evidence/{shared_result_id}/result.json"
        protected_path = suite_dir(project.identifier, protected_test.identifier)
        protected_path.mkdir(parents=True, exist_ok=True)
        (protected_path / "keep.py").write_text("keep", encoding="utf-8")
        for kind in (AttachmentEntityType.WEB_TEST_PLAN,
                     AttachmentEntityType.WEB_TEST_CASE,
                     AttachmentEntityType.WEB_TEST_SCRIPT):
            object_name = f"web-tests/PR-1/sub-functions/{scene.id}/{kind.value}.json"
            session.add(Attachment(id=uuid4(), entity_type=kind, entity_id=scene.id, project_id=project.id,
                                   file_name=kind.value, file_size=3, content_type="application/json", object_name=object_name))
        session.add(Attachment(id=uuid4(), entity_type=AttachmentEntityType.WEB_TEST_REPORT,
                               entity_id=run.id, project_id=project.id, file_name="report", file_size=6,
                               content_type="text/html", object_name=f"web-tests/PR-1/runs/{run.id}/report.html"))
        await session.commit()
        scene.total_test_cases = 2
        scene.total_test_runs = 1
        await session.commit()
        return project, scene, test, run, shared, protected_test, shared_result_path


def fake_storage(monkeypatch, project, run, *, shared_result_path=None):
    objects = {
        f"web-tests/PR-1/sub-functions/{run.web_test_id}/not-attachment": b"not-related",
        f"web-tests/PR-1/not-target/file": b"not-related",
        f"web-tests/PR-1/runs/{run.id}/report.html": b"report",
        f"web-tests/PR-1/runs/{run.id}/screenshots/a.png": b"png",
        f"web-tests/PR-1/runs/{run.id}/screenshots/extra.png": b"png",
        f"web-tests/PR-1/runs/{run.id}/screenshots/result.png": b"old",
        f"shared-evidence/{run.id}/immutable.json": b"untouched",
    }
    scene_id = str(run.execution_config["selected_scenarios"][0]["scenario_id"])
    for name in ("web_test_plan.json", "web_test_case.json", "web_test_script.json", "test-report-old.zip"):
        objects[f"web-tests/PR-1/sub-functions/{scene_id}/{name}"] = b"old"
    if shared_result_path:
        objects[shared_result_path] = b"old"
    deleted = []

    async def inside(operation, *args):
        return operation(*args)

    async def download(name):
        if name.startswith("shared-evidence/"):
            return b"old"
        if name not in objects:
            raise MinIOError("missing", code="NoSuchKey")
        return objects[name]

    monkeypatch.setattr(cleanup, "_REAL_STORAGE", {
        "download": download, "exists": lambda name: inside(objects.__contains__, name),
        "list": lambda prefix: inside(lambda: [{"object_name": name, "size": len(data)}
                                               for name, data in objects.items() if name.startswith(prefix)]),
        "delete": lambda name: inside(lambda: (objects.pop(name), deleted.append(name))),
        "restore": lambda name, content: inside(objects.__setitem__, name, content),
    })
    return objects, deleted


def test_backup_lives_in_the_source_project_not_an_inner_package_directory():
    assert cleanup._BACKUP_ROOT == Path(cleanup.__file__).resolve().parents[3] / "data/webtest-backups"
    assert cleanup._BACKUP_ROOT.is_absolute()


def test_real_web_agent_registers_and_instructs_bounded_cleanup():
    from deeptutor.testlab_backend.agents.web_mcp.profile import SYSTEM_PROMPT
    from deeptutor.testlab_backend.agents.web_mcp.tool_registry import (
        ARTIFACT_TOOLS, get_local_tools,
    )

    tool = cleanup.clear_web_sub_function_artifacts
    assert tool in ARTIFACT_TOOLS and tool in get_local_tools()
    assert "confirm=False" in SYSTEM_PROMPT
    assert "confirm=True" in SYSTEM_PROMPT
    assert "WSF-1045" in SYSTEM_PROMPT and "WT-20261120-03A3" in SYSTEM_PROMPT
    assert "verification.database_empty/objects_absent/workspaces_absent=true" in SYSTEM_PROMPT
    assert "禁止通过浏览器猜测平台内部 REST API" in SYSTEM_PROMPT
    assert "连续 4 次浏览器工具失败" in SYSTEM_PROMPT


@pytest.mark.asyncio
async def test_backup_then_delete_only_owned_scene_and_preserve_shared_evidence(factory, monkeypatch):
    project, scene, test, run, shared, protected_test, shared_result_path = await prepared(factory)
    objects, deleted = fake_storage(monkeypatch, project, run, shared_result_path=shared_result_path)
    async with factory() as session:
        preview = await cleanup.clear_sub_function_artifacts(session, str(scene.id))
        assert preview["requires_confirmation"] is True
        assert preview["removable_runs"] == ["WTR-old"]
        assert preview["preserved_shared_runs"][0]["identifier"] == "WTR-shared"
        assert deleted == []
    async with factory() as session:
        result = await cleanup.clear_sub_function_artifacts(
            session, str(scene.id), confirm=True, expected_identifier="WSF-1002", session_factory=factory,        )
        assert result["success"] is True
        assert result["missing_objects"] == []
        assert result["verification"] == {
            "database_empty": True, "objects_absent": True, "workspaces_absent": True,
        }
        backup = Path(result["backup_path"])
        with ZipFile(backup / "artifacts.zip") as archive:
            assert archive.testzip() is None
            assert any(name.endswith("/screenshots/a.png") for name in archive.namelist())
        assert set(deleted) == set(result["deleted"]["objects"])
        assert len(objects) == 4
        assert objects[shared_result_path] == b"old"
        removed_or_kept = set(objects) - set(deleted)
        assert removed_or_kept == set(objects)
        assert all(("not-" in name) or ("shared-evidence" in name) for name in objects)
        kept = await session.get(WebSubFunction, scene.id)
        assert kept.total_test_cases == 0 and kept.total_test_runs == 1
        assert kept.identifier == "WSF-1002"
        assert await session.get(WebTest, test.id) is None
        assert await session.get(WebTest, protected_test.id) is not None
        assert await session.get(WebTestRun, run.id) is None
        shared_run = await session.get(WebTestRun, shared.id)
        assert shared_run is not None
        assert len(shared_run.execution_config["selected_scenarios"]) == 2
        attached = (await session.execute(select(Attachment).where(Attachment.entity_type == AttachmentEntityType.TEST_RESULT))).scalars().all()
        assert len(attached) == 1 and str(attached[0].entity_id) in shared_result_path
        assert attached[0].object_name.startswith("shared-evidence/")
        assert (await session.execute(select(Attachment).where(Attachment.entity_id == run.id))).scalars().all() == []
    # All moved or retained local paths are derived from the isolated test root.
    assert Path(result["backup_path"]).is_dir()


@pytest.mark.asyncio
async def test_human_scene_delete_cleans_artifacts_definition_and_parent(factory, monkeypatch):
    project, scene, test, run, shared, protected_test, shared_result_path = await prepared(factory)
    objects, _ = fake_storage(monkeypatch, project, run, shared_result_path=shared_result_path)
    async with factory() as session:
        preview = await cleanup.delete_sub_function_with_artifacts(
            session, "PR-1", str(scene.id),
        )
        assert preview["requires_confirmation"] is True
        assert preview["artifact_counts"]["suites"] == 1
        assert await session.get(WebSubFunction, scene.id) is not None
    assert not any(name.endswith("artifacts.zip") for name in objects)
    async with factory() as session:
        result = await cleanup.delete_sub_function_with_artifacts(
            session, "PR-1", str(scene.id), confirm=True,
            expected_identifier=scene.identifier, session_factory=factory,
        )
        assert result["deleted"]["definition"] == scene.identifier
        assert result["verification"] == {
            "database_empty": True, "objects_absent": True, "workspaces_absent": True,
            "definition_absent": True, "parent_count_updated": True,
        }
        assert await session.get(WebSubFunction, scene.id) is None
        assert await session.get(WebTest, test.id) is None
        assert await session.get(WebTestRun, run.id) is None
        assert await session.get(WebTestRun, shared.id) is not None
        assert await session.get(WebTest, protected_test.id) is not None
        assert (await session.get(WebFunction, scene.function_id)).total_sub_functions == 1
        assert Path(result["backup_path"]).joinpath("artifacts.zip").is_file()


@pytest.mark.asyncio
async def test_human_scene_delete_requires_project_and_current_identifier(factory, monkeypatch):
    project, scene, test, run, _, _, _ = await prepared(factory)
    objects, deleted = fake_storage(monkeypatch, project, run)
    for project_identifier, expected, code in [
        ("PR-other", scene.identifier, "project_not_found"),
        ("PR-1", "wrong-scene", "confirmation_mismatch"),
    ]:
        async with factory() as session:
            with pytest.raises(cleanup.CleanupRejected) as caught:
                await cleanup.delete_sub_function_with_artifacts(
                    session, project_identifier, str(scene.id), confirm=True,
                    expected_identifier=expected, session_factory=factory,
                )
            assert caught.value.code == code
            await session.rollback()
    assert await _scene_exists(factory, scene.id)
    assert deleted == []


@pytest.mark.asyncio
async def test_attachment_only_legacy_scene_deletes_with_commit_classification(monkeypatch, tmp_path):
    from tests.testlab_backend.test_web_sub_function_deletion import scene_records

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as connection:
        await connection.run_sync(lambda sync: Base.metadata.create_all(sync, tables=[
            Project.__table__, WebFunction.__table__, WebSubFunction.__table__,
            WebTest.__table__, WebTestRun.__table__, WebTestResult.__table__, Attachment.__table__,
        ]))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(cleanup, "_BACKUP_ROOT", tmp_path / "backups")
    try:
        _, function, scene, foreign = await scene_records(factory)
        name = f"web-tests/PR-test/sub-functions/{scene.id}/legacy-plan.json"
        async with factory() as session:
            session.add(Attachment(id=uuid4(), entity_type=AttachmentEntityType.WEB_TEST_PLAN,
                                   entity_id=scene.id, project_id=scene.project_id,
                                   file_name="legacy", file_size=3, content_type="application/json",
                                   object_name=name))
            await session.commit()
        monkeypatch.setattr(cleanup, "_REAL_STORAGE", {
            "download": lambda object_name: _async_value(b"old"),
            "exists": lambda object_name: _async_value(False),
            "list": lambda prefix: _async_value([]),
            "delete": lambda object_name: _async_value(None),
            "restore": lambda name, content: _async_value(None),
        })
        async with factory() as session:
            result = await cleanup.delete_sub_function_with_artifacts(
                session, "PR-test", str(scene.id), confirm=True,
                expected_identifier=scene.identifier, session_factory=factory,
            )
            assert result["artifact_counts"] == {"suites": 0, "runs": 0, "attachments": 1}
            assert result["verification"]["definition_absent"] is True
        assert not await _scene_exists(factory, scene.id)
        assert await _scene_exists(factory, foreign.id)
        async with factory() as session:
            assert (await session.get(WebFunction, function.id)).total_sub_functions == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_empty_scene_never_claims_legacy_runs_linked_to_other_suite(factory):
    from tests.testlab_backend.test_web_sub_function_deletion import scene_records

    _, _, scene, foreign = await scene_records(factory)
    foreign_test = WebTest(id=uuid4(), project_id=foreign.project_id,
                           sub_function_id=foreign.id, function_id=foreign.function_id,
                           identifier="WT-unrelated", name="其他场景套件", script_path="")
    unrelated_run = WebTestRun(
        id=uuid4(), project_id=foreign.project_id, web_test_id=foreign_test.id,
        identifier="WTR-one-suite", status="completed",
        execution_config={"scenarios": [{"web_test_id": str(foreign_test.id)}]},
    )
    aggregate_without_metadata = WebTestRun(
        id=uuid4(), project_id=foreign.project_id, web_test_id=None,
        identifier="WTR-legacy-aggregate", status="completed", execution_config={},
    )
    async with factory() as session:
        session.add_all([foreign_test, unrelated_run, aggregate_without_metadata])
        await session.commit()
        preview = await cleanup.delete_sub_function_with_artifacts(
            session, "PR-test", str(scene.id),
        )
        assert preview["artifact_counts"] == {"suites": 0, "runs": 0, "attachments": 0}
        assert preview["removable_runs"] == []
        assert preview["object_definition_preserved"] is True
        assert await session.get(WebTestRun, unrelated_run.id) is not None
        assert await session.get(WebTestRun, aggregate_without_metadata.id) is not None


@pytest.mark.asyncio
async def test_legacy_linked_suite_still_attributes_result_snapshot(factory):
    project, scene, test, run, _, _, _ = await prepared(factory)
    run.execution_config = {"scenarios": [{"web_test_id": str(test.id)}]}
    async with factory() as session:
        session.add(run)
        await session.commit()
        preview = await cleanup.delete_sub_function_with_artifacts(
            session, "PR-1", str(scene.id),
        )
        assert preview["removable_runs"] == [run.identifier]


async def _async_value(value):
    return value


async def _scene_exists(factory, scene_id):
    async with factory() as session:
        return await session.get(WebSubFunction, scene_id) is not None


@pytest.mark.asyncio
async def test_cascade_backend_is_rejected_before_storage_or_workspace_changes(factory, monkeypatch):
    project, scene, test, run, _, protected_test, *_ = await prepared(factory)
    objects, deleted = fake_storage(monkeypatch, project, run)
    original = dict(objects)
    inspector = Mock(
        get_columns=lambda table: [{"name": "web_test_id", "nullable": True}],
    )
    inspector.get_foreign_keys.side_effect = lambda table: [
        {"name": f"{table}_web_test_id_fkey", "constrained_columns": ["web_test_id"],
         "referred_table": "web_tests", "referred_columns": ["id"], "options": {"ondelete": "CASCADE"}},
    ]
    monkeypatch.setattr(cleanup, "inspect", lambda connection: inspector)
    # Keep SQLAlchemy's global inspection registry intact for ORM sessions.
    async with factory() as session:
        with pytest.raises(cleanup.CleanupRejected) as caught:
            await cleanup.clear_sub_function_artifacts(
                session, str(scene.id), confirm=True, expected_identifier="WSF-1002",
                session_factory=factory,
            )
        await session.rollback()
        assert caught.value.code == "schema_migration_required"
        assert await session.get(WebTest, test.id) is not None
        assert await session.get(WebTestRun, run.id) is not None
        assert await session.get(WebTest, protected_test.id) is not None
    assert objects == original and deleted == []
    assert (suite_dir("PR-1", test.identifier) / "test_old.py").read_text(encoding="utf-8") == "old test"


@pytest.mark.asyncio
async def test_rejects_active_execution_without_backup_or_delete(factory, monkeypatch):
    project, scene, _, run, _, *_ = await prepared(factory)
    _, deleted = fake_storage(monkeypatch, project, run)
    async with factory() as session:
        current = await session.get(WebTestRun, run.id)
        current.status = "running"
        await session.commit()
        with pytest.raises(cleanup.CleanupRejected) as caught:
            await cleanup.clear_sub_function_artifacts(
                session, str(scene.id), confirm=True, expected_identifier="WSF-1002", session_factory=factory,            )
        assert caught.value.code == "active_execution"
    assert deleted == []


@pytest.mark.asyncio
async def test_unrelated_active_scene_does_not_block_this_scene_deletion(factory):
    project, scene, _, _, _, protected_test, _ = await prepared(factory)
    async with factory() as session:
        session.add(WebTestRun(
            id=uuid4(), project_id=project.id, web_test_id=protected_test.id,
            identifier="WTR-other-active", status="running",
            execution_config={"execution_started": True},
        ))
        await session.commit()
        preview = await cleanup.delete_sub_function_with_artifacts(
            session, project.identifier, str(scene.id),
        )
        assert preview["requires_confirmation"] is True
        assert preview["scene_identifier"] == scene.identifier
        assert await session.get(WebSubFunction, scene.id) is not None


@pytest.mark.asyncio
async def test_backup_failure_is_non_destructive(factory, monkeypatch):
    project, scene, test, run, _, protected_test, *_ = await prepared(factory)
    objects, deleted = fake_storage(monkeypatch, project, run)
    original = dict(objects)

    async def fail_backup(name):
        raise MinIOError("storage unavailable", code="ServiceUnavailable")

    cleanup._REAL_STORAGE["download"] = fail_backup
    async with factory() as session:
        with pytest.raises(cleanup.CleanupRejected) as caught:
            await cleanup.clear_sub_function_artifacts(
                session, str(scene.id), confirm=True, expected_identifier="WSF-1002", session_factory=factory,            )
        await session.rollback()
        assert caught.value.code == "backup_failed"
        assert await session.get(WebTest, test.id) is not None
        assert await session.get(WebTestRun, run.id) is not None
        assert await session.get(WebTest, protected_test.id) is not None
    assert objects == original and deleted == []


@pytest.mark.asyncio
async def test_out_of_scope_attachment_is_rejected_before_backup(factory, monkeypatch):
    project, scene, test, run, _, protected_test, *_ = await prepared(factory)
    objects, deleted = fake_storage(monkeypatch, project, run)
    original = dict(objects)
    async with factory() as session:
        report = (await session.execute(select(Attachment).where(
            Attachment.entity_id == run.id,
        ))).scalar_one()
        report.object_name = f"web-tests/PR-1/runs/{protected_test.id}/report.html"
        await session.commit()
        with pytest.raises(cleanup.CleanupRejected) as caught:
            await cleanup.clear_sub_function_artifacts(
                session, str(scene.id), confirm=True, expected_identifier="WSF-1002", session_factory=factory,            )
        await session.rollback()
        assert caught.value.code == "scope_mismatch"
        assert await session.get(WebTest, test.id) is not None
    assert objects == original and deleted == []


@pytest.mark.asyncio
async def test_missing_objects_are_facts_not_deleted_objects(factory, monkeypatch):
    project, scene, test, run, _, *_ = await prepared(factory)
    objects, deleted = fake_storage(monkeypatch, project, run)
    missing_name = next(name for name in objects if name.endswith("web_test_case.json"))
    del objects[missing_name]
    async with factory() as session:
        result = await cleanup.clear_sub_function_artifacts(
            session, str(scene.id), confirm=True, expected_identifier="WSF-1002", session_factory=factory,        )
        assert result["missing_objects"] == [missing_name]
        assert missing_name not in result["deleted"]["objects"]
        assert await session.get(WebTest, test.id) is None


@pytest.mark.asyncio
async def test_cleanup_failure_restores_objects_and_workspace(factory, monkeypatch):
    project, scene, test, run, _, protected_test, *_ = await prepared(factory)
    objects, deleted = fake_storage(monkeypatch, project, run)
    original = dict(objects)

    async def fail_commit():
        raise RuntimeError("database unavailable")

    async with factory() as session:
        monkeypatch.setattr(session, "commit", fail_commit)
        with pytest.raises(cleanup.CleanupRejected) as caught:
            await cleanup.clear_sub_function_artifacts(
                session, str(scene.id), confirm=True, expected_identifier="WSF-1002", session_factory=factory,            )
        assert caught.value.code == "cleanup_incomplete"
    assert objects == original
    assert deleted and suite_dir("PR-1", test.identifier).is_dir()
    assert (suite_dir("PR-1", test.identifier) / "test_old.py").read_text(encoding="utf-8") == "old test"
    async with factory() as check:
        assert await check.get(WebTest, test.id) is not None
        assert await check.get(WebTest, protected_test.id) is not None
        assert await check.get(WebTestRun, run.id) is not None


@pytest.mark.asyncio
async def test_scene_deletion_commit_failure_recovers_external_resources_and_counts(factory, monkeypatch):
    project, scene, test, run, shared, protected_test, shared_result_path = await prepared(factory)
    objects, deleted = fake_storage(monkeypatch, project, run, shared_result_path=shared_result_path)
    original = dict(objects)

    async def fail_commit():
        raise RuntimeError("definition commit unavailable")

    async with factory() as session:
        monkeypatch.setattr(session, "commit", fail_commit)
        with pytest.raises(cleanup.CleanupRejected) as caught:
            await cleanup.delete_sub_function_with_artifacts(
                session, "PR-1", str(scene.id), confirm=True,
                expected_identifier=scene.identifier, session_factory=factory,
            )
        assert caught.value.code == "cleanup_incomplete"
        assert "已恢复已删除对象和已移动目录" in str(caught.value)
    assert objects == original and deleted
    assert (suite_dir("PR-1", test.identifier) / "test_old.py").is_file()
    async with factory() as check:
        retained = await check.get(WebSubFunction, scene.id)
        assert retained.total_test_cases == 2 and retained.total_test_runs == 1
        assert (await check.get(WebFunction, scene.function_id)).total_sub_functions == 2
        assert (await check.get(WebTestRun, shared.id)).web_test_id == test.id
        assert await check.get(WebTest, protected_test.id) is not None


@pytest.mark.asyncio
async def test_confirmation_requires_real_scene_identifier(factory, monkeypatch):
    project, scene, _, run, _, *_ = await prepared(factory)
    _, deleted = fake_storage(monkeypatch, project, run)
    async with factory() as session:
        with pytest.raises(cleanup.CleanupRejected) as caught:
            await cleanup.clear_sub_function_artifacts(
                session, str(scene.id), confirm=True, expected_identifier="WSF-1045",
            )
        assert caught.value.code == "confirmation_mismatch"
        assert await session.get(WebTestRun, run.id) is not None
    assert deleted == []


@pytest.mark.asyncio
async def test_cancel_during_storage_delete_still_recovers(factory, monkeypatch):
    project, scene, test, run, shared, *_ = await prepared(factory)
    objects, _ = fake_storage(monkeypatch, project, run)
    original = dict(objects)
    original_delete = cleanup._REAL_STORAGE["delete"]
    invoked = 0

    async def cancel_after_delete(name):
        nonlocal invoked
        await original_delete(name)
        invoked += 1
        if invoked == 2:
            asyncio.current_task().cancel()

    cleanup._REAL_STORAGE["delete"] = cancel_after_delete
    async with factory() as session:
        with pytest.raises(cleanup.CleanupRejected) as caught:
            await cleanup.clear_sub_function_artifacts(
                session, str(scene.id), confirm=True, expected_identifier="WSF-1002", session_factory=factory,            )
        assert caught.value.code == "cleanup_incomplete"
    assert objects == original
    assert suite_dir("PR-1", test.identifier).joinpath("test_old.py").is_file()
    async with factory() as check:
        assert await check.get(WebTestRun, shared.id)
        assert await check.get(WebTest, test.id)


@pytest.mark.asyncio
async def test_verification_error_after_commit_reports_backup(factory, monkeypatch):
    project, scene, test, run, shared, *_ = await prepared(factory)
    objects, _ = fake_storage(monkeypatch, project, run)
    original_exists = cleanup._REAL_STORAGE["exists"]
    committed = False
    async def broken_verification(name):
        if committed and name not in objects:
            raise MinIOError("verification unavailable")
        return await original_exists(name)
    cleanup._REAL_STORAGE["exists"] = broken_verification
    async with factory() as session:
        original_commit = session.commit
        async def observe_commit():
            nonlocal committed
            await original_commit()
            committed = True
        monkeypatch.setattr(session, "commit", observe_commit)
        with pytest.raises(cleanup.CleanupRejected) as caught:
            await cleanup.clear_sub_function_artifacts(
                session, str(scene.id), confirm=True, expected_identifier="WSF-1002", session_factory=factory,            )
        assert caught.value.code == "verification_failed"
        assert "备份保留在" in str(caught.value)
    async with factory() as check:
        assert await check.get(WebTest, test.id) is None
        assert await check.get(WebTestRun, run.id) is None
        assert await check.get(WebTestRun, shared.id) is not None


@pytest.mark.asyncio
async def test_dangling_suite_junction_is_rejected_before_delete(factory, monkeypatch, tmp_path):
    project, scene, test, run, _, *_ = await prepared(factory)
    _, deleted = fake_storage(monkeypatch, project, run)
    directory = suite_dir("PR-1", test.identifier)
    directory.joinpath("test_old.py").unlink()
    directory.rmdir()
    try:
        directory.symlink_to(tmp_path / "absent-target", target_is_directory=True)
    except OSError as error:
        # Windows requires a privilege for symlinks.  A broken symlink is still
        # useful on POSIX; on Windows, exercise the separate reparse-point gate.
        if getattr(error, "winerror", None) == 1314 or error.errno == 1:
            real_check = cleanup._reparse_point
            real_exists = Path.exists
            monkeypatch.setattr(cleanup, "_reparse_point", lambda path: True if path == directory else real_check(path))
            monkeypatch.setattr(cleanup.webtest_workspace.Path, "exists", lambda path: False if path == directory else real_exists(path))
        else:
            raise
    async with factory() as session:
        with pytest.raises(cleanup.CleanupRejected) as caught:
            await cleanup.clear_sub_function_artifacts(
                session, str(scene.id), confirm=True, expected_identifier="WSF-1002", session_factory=factory,            )
        assert caught.value.code == "unsafe_workspace_path"
    assert deleted == []

