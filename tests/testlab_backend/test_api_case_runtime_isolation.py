"""Isolated regression for API case ownership and persistent generation state."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from deeptutor.testlab_backend.models.api_case import APICase
from deeptutor.testlab_backend.models.api_endpoint import APIEndpoint
from deeptutor.testlab_backend.models.api_test import APITest, APITestRun
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.case_gen_runtime import CaseGenBackendOwner, CaseGenTaskState
from deeptutor.testlab_backend.models.folder import Folder
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.services import api_case_pipeline, case_gen_state
from deeptutor.testlab_backend.services.api_case_identity import (
    allocate_case_no,
    bind_case_script,
    case_script_path,
    publish_case_script,
)


@pytest_asyncio.fixture
async def db_context(tmp_path):
    # Use distinct connections per task; SQLite prevents concurrent writes by
    # serializing them rather than overlapping a single connection's transaction.
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'isolated-runtime.db').as_posix()}",
        connect_args={"timeout": 30},
    )
    tables = [
        User.__table__, Project.__table__, APICase.__table__, APIEndpoint.__table__,
        Folder.__table__, APITest.__table__, APITestRun.__table__,
        CaseGenTaskState.__table__, CaseGenBackendOwner.__table__,
    ]
    async with engine.begin() as connection:
        await connection.run_sync(lambda sync: Base.metadata.create_all(sync, tables=tables))
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    user = User(id=uuid4(), email="isolated@local.invalid", username="isolated", password_hash="not-a-credential")
    project = Project(id=uuid4(), identifier="ISO-API", name="隔离项目", created_by=user.id)
    async with factory() as db:
        db.add_all([user, project])
        db.add(CaseGenBackendOwner(
            id=1, generation=0, owner_id="isolated-initial",
            expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
        ))
        db.add(APICase(project_id=project.id, user_id=user.id, case_no="AC-069", title="旧用例"))
        await db.commit()
    try:
        yield factory, user, project
    finally:
        for entry in list(api_case_pipeline.task_manager._entries.values()):
            if entry.runner is not None and not entry.runner.done():
                entry.cancelled = True
                entry.runner.cancel()
                await asyncio.gather(entry.runner, return_exceptions=True)
        api_case_pipeline.task_manager._entries.clear()
        await case_gen_state.stop_task_owner()
        await engine.dispose()


@pytest.mark.asyncio
async def test_number_ignores_holes_and_respects_project_scope(db_context):
    factory, user, project = db_context
    other = Project(identifier="ISO-OTHER", name="另一项目", created_by=user.id)
    async with factory() as db:
        db.add(other)
        await db.flush()
        assert await allocate_case_no(db, project.id) == "AC-070"
        assert await allocate_case_no(db, other.id) == "AC-001"


@pytest.mark.asyncio
async def test_same_number_has_distinct_artifacts_and_preserves_runs(db_context, tmp_path):
    factory, user, project = db_context
    first = APICase(id=uuid4(), project_id=project.id, user_id=user.id, case_no="AC-069", title="A")
    second = APICase(id=uuid4(), project_id=project.id, user_id=user.id, case_no="AC-069", title="B")
    async with factory() as db:
        db.add_all([first, second])
        await db.commit()
        assert case_script_path(first, project, tmp_path) != case_script_path(second, project, tmp_path)
        first_rel = await bind_case_script(db, project, first, case_script_path(first, project, tmp_path), tmp_path, "isolated")
        second_rel = await bind_case_script(db, project, second, case_script_path(second, project, tmp_path), tmp_path, "isolated")
        saved = await db.get(APITest, first.api_test_id)
        db.add(APITestRun(project_id=project.id, api_test_id=saved.id, identifier="ATR-ISOLATED"))
        first.title = "更新后"
        await bind_case_script(db, project, first, case_script_path(first, project, tmp_path), tmp_path, "isolated")
        await db.commit()
        assert first.api_test_id == saved.id and first_rel != second_rel
        assert (await db.execute(select(APITestRun))).scalar_one().api_test_id == saved.id
        assert (await db.execute(select(APITest))).scalars().all().__len__() == 2


@pytest.mark.asyncio
async def test_file_failure_keeps_executions_runs_and_old_file(db_context, tmp_path, monkeypatch):
    factory, user, project = db_context
    async with factory() as db:
        case = (await db.execute(select(APICase))).scalar_one()
        target = case_script_path(case, project, tmp_path)
        target.parent.mkdir(parents=True)
        target.write_text("old script", encoding="utf-8")
        await bind_case_script(db, project, case, target, tmp_path, "isolated")
        test_id = case.api_test_id
        db.add(APITestRun(project_id=project.id, api_test_id=test_id, identifier="ATR-KEPT"))
        await db.commit()
        original_replace = __import__("os").replace
        monkeypatch.setattr("deeptutor.testlab_backend.services.api_case_identity.os.replace",
                            lambda *_: (_ for _ in ()).throw(OSError("isolated disk full")))
        with pytest.raises(OSError, match="disk full"):
            await publish_case_script(db, project, case, tmp_path, "new script", "isolated")
        assert target.read_text(encoding="utf-8") == "old script"
        saved = await db.get(APITest, test_id)
        assert saved is not None and saved.script_path == str(target)
        assert saved.test_config["case_id"] == str(case.id)
        assert (await db.execute(select(APITestRun))).scalar_one().api_test_id == test_id
        assert list(tmp_path.rglob("*.pending")) == []
        monkeypatch.setattr("deeptutor.testlab_backend.services.api_case_identity.os.replace", original_replace)
        await bind_case_script(db, project, case, target, tmp_path, "isolated")
        assert case.script_stale is False


@pytest.mark.asyncio
async def test_failed_first_publish_rolls_back_new_execution_and_file(db_context, tmp_path, monkeypatch):
    factory, user, project = db_context
    async with factory() as db:
        case = (await db.execute(select(APICase))).scalar_one()
        original_commit = db.commit
        async def fail_commit_once():
            monkeypatch.setattr(db, "commit", original_commit)
            raise RuntimeError("isolated DB unavailable")
        monkeypatch.setattr(db, "commit", fail_commit_once)
        with pytest.raises(RuntimeError, match="DB unavailable"):
            await publish_case_script(db, project, case, tmp_path, "new script", "isolated")
        await db.rollback()
        assert await db.get(APICase, case.id) is not None
        target = case_script_path(case, project, tmp_path)
        assert not target.exists()
        assert list(tmp_path.rglob("*.pending")) == []
    async with factory() as db:
        assert (await db.execute(select(APITest))).scalars().all() == []


@pytest.mark.asyncio
async def test_file_restore_failure_does_not_commit_rollback_metadata(db_context, tmp_path, monkeypatch):
    factory, _user, project = db_context
    async with factory() as db:
        case = (await db.execute(select(APICase))).scalar_one()
        target = case_script_path(case, project, tmp_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("old script", encoding="utf-8")
        failure_commit = AsyncMock()
        original_write_bytes = type(target).write_bytes

        async def fail_binding(*args, **kwargs):
            raise RuntimeError("isolated bind failed")

        def fail_restore(path, content):
            # 只拒绝恢复旧脚本，不阻断正常发布和 pending 文件清理。
            if path == target:
                assert target.read_text(encoding="utf-8") == "new script"
                raise OSError("isolated restore denied")
            return original_write_bytes(path, content)

        monkeypatch.setattr(
            "deeptutor.testlab_backend.services.api_case_identity.bind_case_script", fail_binding,
        )
        monkeypatch.setattr(
            "deeptutor.testlab_backend.services.api_case_identity.Path.write_bytes", fail_restore,
        )
        monkeypatch.setattr(db, "commit", failure_commit)
        with pytest.raises(RuntimeError, match="文件恢复失败") as raised:
            await publish_case_script(db, project, case, tmp_path, "new script", "isolated")
        assert isinstance(raised.value.__cause__, RuntimeError)
        assert "bind failed" in str(raised.value.__cause__)
        assert target.read_text(encoding="utf-8") == "new script"
        failure_commit.assert_not_awaited()
        assert list(tmp_path.rglob("*.pending")) == []
        monkeypatch.undo()
        await db.rollback()
        await db.refresh(case)
        assert case.script_stale is False


@pytest.mark.asyncio
async def test_binding_rejects_another_cases_execution_record(db_context, tmp_path):
    factory, user, project = db_context
    first = APICase(project_id=project.id, user_id=user.id, case_no="AC-069", title="A")
    second = APICase(project_id=project.id, user_id=user.id, case_no="AC-069", title="B")
    async with factory() as db:
        db.add_all([first, second])
        await db.commit()
        wrong = APITest(project_id=project.id, identifier="ISO-WRONG", name="wrong", script_path="old.py", test_config={"case_id": str(second.id)})
        db.add(wrong)
        await db.flush()
        first.api_test_id = wrong.id
        wrong_id = wrong.id
        await db.commit()
        with pytest.raises(ValueError, match="其他用例"):
            await bind_case_script(db, project, first, case_script_path(first, project, tmp_path), tmp_path, "isolated")
        await db.rollback()
        assert (await db.get(APITest, wrong_id)).script_path == "old.py"


@pytest.mark.asyncio
async def test_persistent_events_survive_viewer_process_and_track_state(db_context, monkeypatch):
    factory, user, project = db_context
    task_id = "isolated-task"
    monkeypatch.setattr(case_gen_state, "async_session_factory", factory)
    async with factory() as db:
        owner = await db.get(CaseGenBackendOwner, 1, with_for_update=True)
        assert owner is not None
        owner.generation += 1
        owner.owner_id = "another-live-backend"
        owner.expires_at = datetime.now(timezone.utc) + timedelta(seconds=90)
        await db.commit()
    with pytest.raises(RuntimeError, match="活跃 backend"):
        await case_gen_state.start_task_owner()
    async with factory() as db:
        owner = await db.get(CaseGenBackendOwner, 1, with_for_update=True)
        owner.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        await db.commit()
    assert await case_gen_state.start_task_owner() == 0
    await case_gen_state.create_task_state(task_id, project.id, {"endpoint_ids": []})
    await case_gen_state.append_event(task_id, {"seq": 1, "type": "stage_start", "stage": "scripts"})
    await case_gen_state.append_event(task_id, {"seq": 2, "type": "case", "case_no": "AC-070", "title": "隔离"})
    state = await case_gen_state.read_events(task_id, 1)
    assert [event["seq"] for event in state["events"]] == [2]
    assert state["status"] == "running" and state["current_stage"] == "scripts"
    async with factory() as db:
        owner = await db.get(CaseGenBackendOwner, 1)
        owner.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        await db.commit()
    with pytest.raises(case_gen_state.TaskOwnerLost):
        await case_gen_state.append_event(
            task_id, {"seq": 3, "type": "complete", "message": "旧宿主不得写入完成事件"},
        )
    await case_gen_state.heal_stale_task_states()
    terminal = await case_gen_state.read_events(task_id, 2)
    assert terminal["status"] == "cancelled" and terminal["events"][-1]["type"] == "cancelled"
    await case_gen_state.stop_task_owner()


@pytest.mark.asyncio
async def test_task_creation_is_backend_owned_then_viewer_can_be_released(db_context, monkeypatch):
    factory, user, project = db_context
    task_id = "isolated-backend-owner"
    monkeypatch.setattr(case_gen_state, "async_session_factory", factory)
    gate = asyncio.Event()
    async def controlled(_task_id, _payload):
        await gate.wait()
    monkeypatch.setattr(api_case_pipeline, "_run_pipeline", controlled)
    await case_gen_state.start_task_owner()
    info = await api_case_pipeline.create_task(project.id, user.id, {"endpoint_ids": []})
    entry = api_case_pipeline.task_manager.get(task_id=info["id"])
    try:
        assert entry.runner is not None and not entry.runner.done()
        assert await case_gen_state.read_task_state(info["id"]) is not None
    finally:
        gate.set()
        await entry.runner
        api_case_pipeline.task_manager._entries.pop(info["id"], None)


@pytest.mark.asyncio
async def test_tool_progress_reads_persistent_backend_not_local_runner(monkeypatch):
    from deeptutor.testlab_backend.agents.api.tools import case_pipeline_tools

    monkeypatch.setattr(
        "deeptutor.testlab_backend.agents.api.tools.api_case_task_client.read_progress",
        AsyncMock(return_value={"task_id": "isolated", "task_status": "done", "last_seq": 2, "is_terminal": True, "new_frames": [{"seq": 2, "type": "complete"}], "error": None, "summary": {"type": "summary", "endpoints": 1, "points": 1, "cases": 1, "scripts": 1}}),
    )
    result = json.loads(await case_pipeline_tools.get_case_gen_progress.ainvoke({"task_id": "isolated", "wait_seconds": 1}))
    assert result["success"] and result["data"]["is_terminal"] and result["data"]["last_seq"] == 2
    assert api_case_pipeline.task_manager.get("isolated") is None


@pytest.mark.asyncio
async def test_partial_script_failure_is_terminal_and_retains_saved_cases(
    db_context, monkeypatch, tmp_path,
):
    factory, user, project = db_context
    endpoint = APIEndpoint(
        project_id=project.id, display_name="GET /isolated", path="/isolated", method="GET",
    )
    async with factory() as db:
        db.add(endpoint)
        await db.commit()
    monkeypatch.setattr(case_gen_state, "async_session_factory", factory)
    monkeypatch.setattr(api_case_pipeline, "async_session_factory", factory)
    monkeypatch.setattr(api_case_pipeline, "_APITEST_ROOT", tmp_path)
    monkeypatch.setattr(api_case_pipeline, "_load_api_skills", lambda *names: "")

    async def llm(prompt):
        if "测试点展开" in prompt:
            return {"cases": [{"title": "隔离保留用例", "steps": [{"action": "GET"}]}]}
        return {"points": [{"id": "P1", "endpoint": "GET /isolated", "title": "隔离场景"}]}

    async def generated_script(_prompt):
        return "def test_invalid():\n    assert 1 == 1\n"

    async def rejected_script(_code):
        raise ValueError("隔离收集失败：测试构造的非法导入")

    monkeypatch.setattr(api_case_pipeline, "_llm_json", llm)
    monkeypatch.setattr(api_case_pipeline, "_generate_script", generated_script)
    monkeypatch.setattr(
        "deeptutor.testlab_backend.services.generated_script_quality.validate_generated_script",
        rejected_script,
    )
    await case_gen_state.start_task_owner()
    info = await api_case_pipeline.create_task(
        project.id, user.id, {"endpoint_ids": [str(endpoint.id)], "mode": "single"},
    )
    await api_case_pipeline.task_manager.get(info["id"]).runner
    state = await case_gen_state.read_events(info["id"])
    error = next(event for event in state["events"] if event["type"] == "error")
    assert state["status"] == "error" and state["current_stage"] == "scripts"
    assert "不得伪装为完整成功" in error["message"]
    async with factory() as db:
        case = (
            await db.execute(select(APICase).where(APICase.task_id == info["id"]))
        ).scalar_one()
        assert case.case_no == "AC-070"
        assert case.script_path is None and (await db.execute(select(APITest))).first() is None


@pytest.mark.asyncio
async def test_partial_script_failure_retains_published_artifact_events(
    db_context, monkeypatch, tmp_path,
):
    factory, user, project = db_context
    endpoint = APIEndpoint(
        project_id=project.id, display_name="GET /mixed", path="/mixed", method="GET",
    )
    async with factory() as db:
        db.add(endpoint)
        await db.commit()
    monkeypatch.setattr(case_gen_state, "async_session_factory", factory)
    monkeypatch.setattr(api_case_pipeline, "async_session_factory", factory)
    monkeypatch.setattr(api_case_pipeline, "_APITEST_ROOT", tmp_path)
    monkeypatch.setattr(api_case_pipeline, "_load_api_skills", lambda *names: "")

    async def llm(prompt):
        if "测试点展开" in prompt:
            title = "成功用例" if "P1" in prompt else "失败用例"
            return {"cases": [{"title": title, "steps": [{"action": "GET"}]}]}
        return {"points": [
            {"id": "P1", "endpoint": "GET /mixed", "title": "成功用例"},
            {"id": "P2", "endpoint": "GET /mixed", "title": "失败用例"},
        ]}

    async def generated_script(prompt):
        return "def test_mixed():\n    assert 1 == 1\n"

    async def reject_one_script(code):
        if reject_one_script.rejected:
            return {"collected": 1, "test_executed": False}
        reject_one_script.rejected = True
        raise ValueError("隔离质量门拒绝其中一个脚本")

    reject_one_script.rejected = False
    monkeypatch.setattr(api_case_pipeline, "_llm_json", llm)
    monkeypatch.setattr(api_case_pipeline, "_generate_script", generated_script)
    monkeypatch.setattr(
        "deeptutor.testlab_backend.services.generated_script_quality.validate_generated_script",
        reject_one_script,
    )
    await case_gen_state.start_task_owner()
    info = await api_case_pipeline.create_task(
        project.id, user.id, {"endpoint_ids": [str(endpoint.id)], "mode": "single"},
    )
    await api_case_pipeline.task_manager.get(info["id"]).runner
    state = await case_gen_state.read_events(info["id"])
    assert state["status"] == "error"
    scripts = [event for event in state["events"] if event["type"] == "script"]
    assert len(scripts) == 1
    assert not any(event["type"] == "complete" for event in state["events"])
    async with factory() as db:
        saved = (
            await db.execute(select(APICase).where(APICase.script_path.isnot(None)))
        ).scalars().all()
        assert len(saved) == 1
        assert saved[0].script_path == scripts[0]["script_path"]
        assert (tmp_path / saved[0].script_path).is_file()


@pytest.mark.asyncio
async def test_owner_loss_during_script_gather_cannot_write_old_terminal(db_context, monkeypatch, tmp_path):
    factory, user, project = db_context
    endpoint = APIEndpoint(
        project_id=project.id, display_name="GET /fenced", path="/fenced", method="GET",
    )
    async with factory() as db:
        db.add(endpoint)
        await db.commit()
    monkeypatch.setattr(case_gen_state, "async_session_factory", factory)
    monkeypatch.setattr(api_case_pipeline, "async_session_factory", factory)
    monkeypatch.setattr(api_case_pipeline, "_APITEST_ROOT", tmp_path)
    monkeypatch.setattr(api_case_pipeline, "_load_api_skills", lambda *names: "")

    async def llm(prompt):
        if "测试点展开" in prompt:
            return {"cases": [{"title": "旧宿主停止写入", "steps": [{"action": "GET"}]}]}
        return {"points": [{"id": "P1", "endpoint": "GET /fenced", "title": "租约失效"}]}

    async def generated_script(_prompt):
        async with factory() as db:
            owner = await db.get(CaseGenBackendOwner, 1)
            owner.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            await db.commit()
        return "def test_fenced():\n    assert 1 == 1\n"

    monkeypatch.setattr(api_case_pipeline, "_llm_json", llm)
    monkeypatch.setattr(api_case_pipeline, "_generate_script", generated_script)
    await case_gen_state.start_task_owner()
    info = await api_case_pipeline.create_task(
        project.id, user.id, {"endpoint_ids": [str(endpoint.id)], "mode": "single"},
    )
    await api_case_pipeline.task_manager.get(info["id"]).runner
    entry = api_case_pipeline.task_manager.get(info["id"])
    assert entry.info["status"] == "cancelled"
    before_recovery = await case_gen_state.read_events(info["id"])
    assert before_recovery["status"] == "running"
    assert not any(frame["type"] in {"complete", "error"} for frame in before_recovery["events"])
    await case_gen_state.heal_stale_task_states()
    recovered = await case_gen_state.read_events(info["id"])
    assert recovered["status"] == "cancelled"
    assert [frame["type"] for frame in recovered["events"]].count("cancelled") == 1
    assert not any(frame["type"] in {"complete", "error"} for frame in recovered["events"])


@pytest.mark.asyncio
async def test_parallel_events_cannot_overwrite_earlier_sequence(db_context, monkeypatch):
    factory, _user, project = db_context
    monkeypatch.setattr(case_gen_state, "async_session_factory", factory)
    await case_gen_state.start_task_owner()
    task_id = "isolated-event-order"
    await case_gen_state.create_task_state(task_id, project.id, {})
    api_case_pipeline.task_manager.create({
        "id": task_id, "project_id": str(project.id), "created_at": "isolated",
    })
    original_append = case_gen_state.append_event
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    second_started = asyncio.Event()

    async def delayed_append(task, frame):
        if frame["seq"] == 1:
            first_started.set()
            await release_first.wait()
        elif frame["seq"] == 2:
            second_started.set()
        await original_append(task, frame)

    monkeypatch.setattr(case_gen_state, "append_event", delayed_append)
    first = asyncio.create_task(api_case_pipeline.task_manager.emit(task_id, "stage_start", {"stage": "scripts"}))
    await asyncio.wait_for(first_started.wait(), 2)
    second = asyncio.create_task(api_case_pipeline.task_manager.emit(task_id, "script", {"case_no": "AC-070"}))
    await asyncio.sleep(0.05)
    assert not second.done() and not second_started.is_set()
    release_first.set()
    await asyncio.gather(first, second)
    state = await case_gen_state.read_events(task_id)
    assert [frame["seq"] for frame in state["events"]] == [1, 2]
    assert state["event_seq"] == 2


@pytest.mark.asyncio
async def test_failed_task_creation_has_no_untracked_registration(db_context, monkeypatch):
    factory, user, project = db_context
    monkeypatch.setattr(case_gen_state, "async_session_factory", factory)
    await case_gen_state.start_task_owner()

    async def reject_persistence(*args):
        raise RuntimeError("隔离数据库不可写")

    monkeypatch.setattr(case_gen_state, "create_task_state", reject_persistence)
    with pytest.raises(RuntimeError, match="未启动后台执行器"):
        await api_case_pipeline.create_task(project.id, user.id, {"endpoint_ids": []})
    assert api_case_pipeline.task_manager._entries == {}


@pytest.mark.asyncio
async def test_owner_lease_heartbeat_and_shutdown(db_context, monkeypatch):
    factory, user, project = db_context
    monkeypatch.setattr(case_gen_state, "async_session_factory", factory)
    monkeypatch.setattr(case_gen_state, "_LEASE_SECONDS", 0.03)
    await case_gen_state.start_task_owner()
    async with factory() as db:
        original_expiry = (await db.get(CaseGenBackendOwner, 1)).expires_at
    heartbeat = case_gen_state._HEARTBEAT
    for _attempt in range(50):
        await asyncio.sleep(0.01)
        async with factory() as db:
            if (await db.get(CaseGenBackendOwner, 1)).expires_at > original_expiry:
                break
    else:
        pytest.fail("宿主心跳未在隔离测试的时间预算内续租")
    await case_gen_state.stop_task_owner()
    assert heartbeat is not None and heartbeat.cancelled()