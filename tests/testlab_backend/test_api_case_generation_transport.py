"""Transport-level proof: an API agent starts work on the stable backend only."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from fastapi import FastAPI
import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from deeptutor.testlab_backend.agents.api.tools import api_case_task_client
from deeptutor.testlab_backend.api.deps import get_current_user_id, get_db
from deeptutor.testlab_backend.api.v2 import api_case_gen
from deeptutor.testlab_backend.api.v2.api_case_gen import router
from deeptutor.testlab_backend.api.v2.api_case_progress import router as progress_router
from deeptutor.testlab_backend.models.api_case import APICase
from deeptutor.testlab_backend.models.api_endpoint import APIEndpoint
from deeptutor.testlab_backend.models.api_scenario import APIScenario
from deeptutor.testlab_backend.models.api_test import APITest
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.case_gen_runtime import CaseGenBackendOwner, CaseGenTaskState
from deeptutor.testlab_backend.models.folder import Folder
from deeptutor.testlab_backend.models.folder_type import FolderType
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.project_member import ProjectMember
from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.services import api_case_pipeline as pipeline
from deeptutor.testlab_backend.services import case_gen_state
from deeptutor.testlab_backend.services.test_execution_aggregation import execute_api_scenarios


@pytest.mark.asyncio
async def test_agent_creates_remote_task_and_views_terminal_after_local_registry_reset(monkeypatch, tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'isolated.db').as_posix()}")
    other_project_id = uuid4()
    wrong_folder_id = uuid4()
    outsider_id = uuid4()
    tables = [
        User.__table__, Project.__table__, ProjectMember.__table__, Folder.__table__,
        APIEndpoint.__table__, APIScenario.__table__, APICase.__table__, APITest.__table__,
        CaseGenTaskState.__table__, CaseGenBackendOwner.__table__,
    ]
    async with engine.begin() as connection:
        await connection.run_sync(lambda sync: Base.metadata.create_all(sync, tables=tables))
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    user_id = uuid4()
    project_id = uuid4()
    endpoint_id = uuid4()
    async with factory() as db:
        db.add(User(id=user_id, email="transport@local.invalid", username="transport", password_hash="not-a-credential"))
        db.add(User(id=outsider_id, email="outsider@local.invalid", username="outsider", password_hash="not-a-credential"))
        db.add(Project(id=project_id, identifier="ISO-TRANSPORT", name="隔离传输", created_by=user_id))
        db.add(Project(id=other_project_id, identifier="ISO-OTHER", name="另一隔离项目", created_by=user_id))
        await db.flush()
        db.add(CaseGenBackendOwner(
            id=1, generation=0, owner_id="isolated-initial",
            expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
        ))
        db.add(APIEndpoint(id=endpoint_id, project_id=project_id, display_name="GET /health", path="/health", method="GET"))
        db.add(APICase(project_id=project_id, user_id=user_id, case_no="AC-003", title="历史空洞"))
        db.add(APIScenario(project_id=project_id, name="健康场景"))
        db.add(Folder(
            id=wrong_folder_id, project_id=other_project_id, name="其他项目目录",
            folder_type=FolderType.API_SCENARIO,
        ))
        await db.commit()

    app = FastAPI()
    app.include_router(router, prefix="/api/v2")
    app.include_router(progress_router, prefix="/api/v2")
    async def override_db():
        async for db in _session(factory):
            yield db

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user_id] = lambda: user_id
    monkeypatch.setattr(api_case_task_client.settings, "internal_api_token", "isolated-internal-token")
    monkeypatch.setattr(api_case_task_client.settings, "default_user_id", str(user_id))

    async def llm(prompt):
        if "测试点展开" in prompt:
            return {"cases": [{"title": "隔离生成用例", "steps": [{"action": "GET", "expected": "200"}]}]}
        return {"points": [{"id": "P1", "endpoint": "GET /health", "title": "健康检查"}]}
    monkeypatch.setattr(pipeline, "_llm_json", llm)
    monkeypatch.setattr(pipeline, "_load_api_skills", lambda *names: "")
    monkeypatch.setattr(pipeline, "_APITEST_ROOT", tmp_path)
    monkeypatch.setattr(case_gen_state, "async_session_factory", factory)
    monkeypatch.setattr(pipeline, "async_session_factory", factory)
    monkeypatch.setattr(api_case_gen, "async_session_factory", factory)
    async def script(_prompt):
        return "def test_health():\n    assert 1 == 1\n"
    monkeypatch.setattr(pipeline, "_generate_script", script)
    transport = httpx.ASGITransport(app=app)
    original_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient",
        lambda *args, **kwargs: original_async_client(transport=transport, base_url="http://isolated-backend"),
    )
    async with httpx.AsyncClient(transport=transport, base_url="http://isolated-backend") as external:
        creation_path = "/api/v2/projects/ISO-TRANSPORT/api-case-gen/tasks"
        without_credential = await external.post(creation_path, json={
            "endpoint_ids": [str(endpoint_id)], "user_id": str(uuid4()),
        })
        invalid_credential = await external.post(creation_path, json={
            "endpoint_ids": [str(endpoint_id)], "user_id": str(uuid4()),
        }, headers={"X-Internal-Token": "not-the-isolated-token"})
        invalid_endpoint = await external.post(creation_path, json={"endpoint_ids": ["invalid-uuid"]})
        duplicate_endpoint = await external.post(creation_path, json={
            "endpoint_ids": [str(endpoint_id), str(endpoint_id)],
        })
        wrong_folder = await external.post(creation_path, json={
            "endpoint_ids": [str(endpoint_id)], "scenario_name": "健康场景",
            "scenario_folder_id": str(wrong_folder_id),
        })
        assert without_credential.status_code == invalid_credential.status_code == 403
        assert invalid_endpoint.status_code == duplicate_endpoint.status_code == 400
        assert wrong_folder.status_code == 400

    await case_gen_state.start_task_owner()
    try:
        created = await api_case_task_client.create_task(
            "ISO-TRANSPORT", user_id,
            {"endpoint_ids": [str(endpoint_id)], "mode": "single", "scenario_name": "健康场景", "scenario_folder_id": None},
        )
        task_id = created["id"]
        entry = pipeline.task_manager.get(task_id)
        assert entry is not None and entry.runner is not None
        initial = await api_case_task_client.read_progress(task_id, 0)
        awaited = initial
        for _attempt in range(200):
            if awaited["is_terminal"]:
                break
            await asyncio.sleep(0.01)
            awaited = await api_case_task_client.read_progress(task_id, awaited["last_seq"])
        else:
            pytest.fail("隔离生成任务未在时间预算内进入终态")
        await asyncio.wait_for(entry.runner, timeout=2)
        awaited = await api_case_task_client.read_progress(task_id, awaited["last_seq"])
        replayed = await api_case_task_client.read_progress(task_id, awaited["last_seq"])
        assert replayed["new_frames"] == []
        pipeline.task_manager._entries.pop(task_id)
        after = await api_case_task_client.read_progress(task_id, 0)
        assert after["is_terminal"] and after["last_seq"] >= 1
        assert not after["runner_active"]
        assert any(event.get("type") == "complete" for event in after["new_frames"])
        async with original_async_client(transport=transport, base_url="http://isolated-backend") as viewer:
            replay = await viewer.get(
                f"/api/v2/projects/ISO-TRANSPORT/api-case-gen/tasks/{task_id}/events",
                params={"last_event_id": after["last_seq"] - 1},
                headers={"X-Internal-Token": "isolated-internal-token"},
            )
            assert replay.status_code == 200
            assert '"type": "complete"' in replay.text
            assert '"complete"' not in replay.text.split("data: ", 1)[0]
            cancelled = await viewer.post(
                f"/api/v2/projects/ISO-TRANSPORT/api-case-gen/tasks/{task_id}/cancel",
            )
            assert cancelled.status_code == 400
    finally:
        await case_gen_state.stop_task_owner()

    async with factory() as db:
        cases = (await db.execute(select(APICase).where(APICase.task_id == task_id))).scalars().all()
        assert len(cases) == 1 and cases[0].case_no == "AC-004"
        assert cases[0].script_path and cases[0].api_test_id and not cases[0].script_stale
        path = tmp_path / cases[0].script_path
        assert path.is_file() and path.name.endswith(cases[0].id.hex[:12] + ".py")
        script_row = await db.get(APITest, cases[0].api_test_id)
        assert script_row.test_config["case_id"] == str(cases[0].id)
    app.dependency_overrides[get_current_user_id] = lambda: outsider_id
    async with httpx.AsyncClient(transport=transport, base_url="http://isolated-backend") as external:
        for path in (
            f"/api/v2/api-case-gen-tasks/{task_id}/progress",
            "/api/v2/projects/ISO-TRANSPORT/api-case-gen/tasks",
            f"/api/v2/projects/ISO-TRANSPORT/api-case-gen/tasks/{task_id}/events",
        ):
            denied = await external.get(path)
            assert denied.status_code == 403, path
        cancelled = await external.post(
            f"/api/v2/projects/ISO-TRANSPORT/api-case-gen/tasks/{task_id}/cancel",
        )
        assert cancelled.status_code == 403
    await engine.dispose()


def test_complete_api_application_imports_with_fastapi_router_contract():
    from fastapi import FastAPI

    from deeptutor.testlab_backend.api import api_router

    app = FastAPI()
    app.include_router(api_router)
    assert "/api/v2/projects/{project_identifier}/api-case-gen/tasks" in app.openapi()["paths"]


async def _session(factory):
    async with factory() as db:
        try:
            yield db
            await db.commit()
        except Exception:
            await db.rollback()
            raise


@pytest.mark.asyncio
async def test_integrated_lifespan_owns_and_releases_generation_tasks(monkeypatch, tmp_path):
    from deeptutor.testlab_backend import integration
    from deeptutor.testlab_backend.config import database
    from deeptutor.testlab_backend.services import task_scheduler

    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'lifespan.db').as_posix()}")
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database, "engine", engine)
    async with engine.begin() as connection:
        await connection.run_sync(lambda sync: Base.metadata.create_all(
            sync, tables=[CaseGenBackendOwner.__table__, CaseGenTaskState.__table__],
        ))
    app = FastAPI()
    scheduler_start = Mock()
    scheduler_load = AsyncMock()
    scheduler_shutdown = Mock()
    monkeypatch.setattr(case_gen_state, "async_session_factory", factory)
    monkeypatch.setattr(database.settings, "debug", False)
    monkeypatch.setattr("deeptutor.testlab_backend.main.ensure_default_user", AsyncMock())
    monkeypatch.setattr("deeptutor.testlab_backend.main.ensure_default_project_folder", AsyncMock())
    monkeypatch.setattr("deeptutor.testlab_backend.services.testcase_pipeline.recover_running_tasks", AsyncMock())
    monkeypatch.setattr("deeptutor.testlab_backend.services.web_case_runner.recover_web_runs", AsyncMock())
    monkeypatch.setattr("deeptutor.testlab_backend.services.skill_evolution_service.initialize_skill_evolution", AsyncMock())
    monkeypatch.setattr("deeptutor.testlab_backend.services.mcp_launcher.ensure_builtin_launch_specs", AsyncMock())
    monkeypatch.setattr(task_scheduler, "start", scheduler_start)
    monkeypatch.setattr(task_scheduler, "load_all", scheduler_load)
    monkeypatch.setattr(task_scheduler, "shutdown", scheduler_shutdown)
    try:
        await integration.startup_testlab_backend(app)
        assert case_gen_state.current_owner()[1] == 1
        assert case_gen_state._HEARTBEAT is not None
        await integration.shutdown_testlab_backend(app)
        assert case_gen_state._HEARTBEAT is None
        with pytest.raises(RuntimeError, match="尚未启动"):
            case_gen_state.current_owner()
        # 正常重启无需等待 90 秒租约自然过期；失联宿主仍由过期租约保护。
        await integration.startup_testlab_backend(app)
        assert case_gen_state.current_owner()[1] == 2
        await integration.shutdown_testlab_backend(app)
        assert scheduler_start.call_count == 2
        assert scheduler_load.await_count == 2
        assert scheduler_shutdown.call_count == 2
    finally:
        await case_gen_state.stop_task_owner()
        await engine.dispose()
