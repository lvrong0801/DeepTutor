"""SQLite integration for the original Android parent-run settlement."""
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from deeptutor.testlab_backend.config.settings import settings
from deeptutor.testlab_backend.models.android_test import AndroidTestRun, AndroidTestScenario
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.services import android_operation, android_runner, test_execution_aggregation


@pytest.mark.asyncio
async def test_android_sqlite_settlement_uses_uuid_and_publishes_parent_report(tmp_path, monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(settings, "android_workspace_root", str(tmp_path))
    monkeypatch.setattr(android_operation, "async_session_factory", factory)
    monkeypatch.setattr(test_execution_aggregation, "async_session_factory", factory)
    async with engine.begin() as db:
        await db.run_sync(Base.metadata.create_all)
    async with factory() as db:
        scenario = AndroidTestScenario(id=uuid4(), project_id=uuid4(), identifier="AS-SQLITE", name="sqlite-parent", script_path="tests/local.spec.ts")
        project = Project(id=scenario.project_id, identifier="ANDROID-SQLITE", name="isolated", created_by=uuid4())
        db.add_all([project, scenario])
        await db.commit()
        async def finished(*_args, **_kwargs):
            return {"status": "completed", "total": 1, "passed": 1, "failed": 0, "skipped": 0,
                    "duration_ms": 1, "cases": [{"name": "original runner outcome", "status": "passed", "duration_ms": 1}]}
        monkeypatch.setattr(android_runner, "execute_android_script", finished)
        result = await android_operation.execute_android_scenarios(db, project, [scenario], execution_config={"device_id": "default", "timeout": 10})
        await android_operation.wait(result["run_id"])
    async with factory() as db:
        run = await db.get(AndroidTestRun, __import__('uuid').UUID(result["run_id"]))
        final_scenario = await db.get(AndroidTestScenario, scenario.id)
        assert run.status == "completed" and run.passed_tests == 1 and run.failed_tests == 0
        assert run.execution_config["publish_error"] is None
        assert run.report_path and (tmp_path / run.report_path).is_file()
        assert final_scenario.total_test_runs == 1 and final_scenario.last_run_status == "completed"
    await engine.dispose()


@pytest.mark.asyncio
async def test_aggregate_failure_normalizes_sqlite_naive_start_time(tmp_path, monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(settings, "android_workspace_root", str(tmp_path))
    monkeypatch.setattr(android_operation, "async_session_factory", factory)
    monkeypatch.setattr(test_execution_aggregation, "async_session_factory", factory)
    async with engine.begin() as db:
        await db.run_sync(Base.metadata.create_all)
    async with factory() as db:
        scenario = AndroidTestScenario(id=uuid4(), project_id=uuid4(), identifier="AS-ERROR", name="sqlite-error", script_path="tests/error.spec.ts")
        project = Project(id=scenario.project_id, identifier="ANDROID-ERROR", name="isolated", created_by=uuid4())
        db.add_all([project, scenario])
        await db.commit()
        async def fail(*_args, **_kwargs):
            raise OSError("isolated runner failure")
        monkeypatch.setattr(android_runner, "execute_android_script", fail)
        result = await android_operation.execute_android_scenarios(db, project, [scenario])
        await android_operation.wait(result["run_id"])
    async with factory() as db:
        run = await db.get(AndroidTestRun, __import__('uuid').UUID(result["run_id"]))
        assert run.status == "failed" and "OSError" in run.error_message
        assert run.finished_at is not None and run.duration_ms is not None and run.duration_ms >= 0
    await engine.dispose()
