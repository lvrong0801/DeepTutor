"""场景执行结果判定回归；只使用内存 SQLite 和模拟 HTTP。"""

from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from deeptutor.testlab_backend.models.api_endpoint import APIEndpoint
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.test_scenario import (
    ScenarioRun,
    ScenarioStep,
    ScenarioStepResult,
    StepDataMapping,
    TestScenario,
)
from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.services.scenario_execution_engine import (
    ScenarioExecutionEngine,
)


TABLES = [
    User.__table__,
    Project.__table__,
    APIEndpoint.__table__,
    TestScenario.__table__,
    ScenarioStep.__table__,
    ScenarioRun.__table__,
    ScenarioStepResult.__table__,
    StepDataMapping.__table__,
]
STATUS_ASSERTION = {"type": "status", "expected": 200, "operator": "eq"}


@pytest_asyncio.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as connection:
        await connection.run_sync(lambda sync: Base.metadata.create_all(sync, tables=TABLES))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        yield db
    await engine.dispose()


async def execute_scenario(session, steps, responses):
    user = User(id=uuid4(), email=f"{uuid4()}@offline.invalid", username="offline", password_hash="not-a-credential")
    session.add(user)
    await session.flush()
    project = Project(id=uuid4(), identifier=f"PR-{uuid4()}", name="离线结果判定", created_by=user.id)
    session.add(project)
    await session.flush()
    endpoint = APIEndpoint(
        id=uuid4(),
        project_id=project.id,
        display_name="GET /offline-check",
        path="/offline-check",
        method="GET",
    )
    scenario = TestScenario(
        id=uuid4(),
        project_id=project.id,
        identifier=f"TS-{uuid4()}",
        name="离线场景",
        total_steps=len(steps),
    )
    session.add_all([endpoint, scenario])
    await session.flush()
    for index, step_config in enumerate(steps, start=1):
        session.add(ScenarioStep(
            id=uuid4(),
            scenario_id=scenario.id,
            endpoint_id=endpoint.id,
            step_order=index,
            name=f"步骤 {index}",
            **step_config,
        ))
    await session.commit()

    engine = ScenarioExecutionEngine(session)
    engine._send_request = AsyncMock(side_effect=responses)
    run = await engine.execute(scenario.id, variables={}, base_url="http://offline.invalid")
    results = (await session.execute(
        select(ScenarioStepResult).where(ScenarioStepResult.run_id == run.id).order_by(ScenarioStepResult.step_order)
    )).scalars().all()
    return run, results, engine


def response(status=200, body=None):
    return {"status": status, "headers": {}, "body": body or {"success": True}, "timing": 1}


@pytest.mark.asyncio
async def test_empty_assertions_fail_step_and_run_without_guessing_success(session):
    run, results, engine = await execute_scenario(
        session,
        [{"assertions": []}],
        [response()],
    )

    assert run.status == "failed"
    assert (run.passed_steps, run.failed_steps) == (0, 1)
    assert results[0].status == "failed"
    assert results[0].assertion_results == []
    assert "未配置有效断言" in results[0].error_message
    assert "步骤 1 失败" in run.error_message
    assert engine._send_request.await_count == 1


@pytest.mark.asyncio
async def test_null_assertions_cannot_pass(session):
    run, results, _ = await execute_scenario(
        session,
        [{"assertions": None}],
        [response()],
    )

    assert run.status == "failed"
    assert results[0].status == "failed"
    assert "未配置有效断言" in results[0].error_message


@pytest.mark.asyncio
async def test_malformed_assertion_is_an_error_not_a_success(session):
    run, results, _ = await execute_scenario(
        session,
        [{"assertions": [{}]}],
        [response()],
    )

    assert run.status == "failed"
    assert results[0].status == "error"
    assert "type" in results[0].error_message


@pytest.mark.asyncio
async def test_valid_assertion_still_completes(session):
    run, results, _ = await execute_scenario(
        session,
        [{"assertions": [STATUS_ASSERTION]}],
        [response()],
    )

    assert run.status == "completed"
    assert run.error_message is None
    assert (run.passed_steps, run.failed_steps) == (1, 0)
    assert results[0].status == "passed"


@pytest.mark.asyncio
async def test_assertion_failure_stops_following_steps_by_default(session):
    run, results, engine = await execute_scenario(
        session,
        [{"assertions": [STATUS_ASSERTION]}, {"assertions": [STATUS_ASSERTION]}],
        [response(status=503), response()],
    )

    assert run.status == "failed"
    assert len(results) == 1
    assert results[0].status == "failed"
    assert engine._send_request.await_count == 1


@pytest.mark.asyncio
async def test_continue_on_failure_collects_evidence_but_run_stays_failed(session):
    run, results, engine = await execute_scenario(
        session,
        [
            {"assertions": [STATUS_ASSERTION], "continue_on_failure": True},
            {"assertions": [STATUS_ASSERTION]},
        ],
        [response(status=503), response()],
    )

    assert run.status == "failed"
    assert "步骤 1 失败" in run.error_message
    assert (run.passed_steps, run.failed_steps) == (1, 1)
    assert [result.status for result in results] == ["failed", "passed"]
    assert engine._send_request.await_count == 2


@pytest.mark.asyncio
async def test_request_error_stops_following_steps_by_default(session):
    run, results, engine = await execute_scenario(
        session,
        [{"assertions": [STATUS_ASSERTION]}, {"assertions": [STATUS_ASSERTION]}],
        [httpx.ConnectError("offline connection refused"), response()],
    )

    assert run.status == "failed"
    assert (run.passed_steps, run.failed_steps) == (0, 1)
    assert [result.status for result in results] == ["error"]
    assert "offline connection refused" in run.error_message
    assert engine._send_request.await_count == 1


@pytest.mark.asyncio
async def test_continue_on_error_runs_next_step_without_completing_run(session):
    run, results, engine = await execute_scenario(
        session,
        [
            {"assertions": [STATUS_ASSERTION], "continue_on_failure": True},
            {"assertions": [STATUS_ASSERTION]},
        ],
        [httpx.ReadTimeout("offline timeout"), response()],
    )

    assert run.status == "failed"
    assert "步骤 1 失败" in run.error_message
    assert (run.passed_steps, run.failed_steps) == (1, 1)
    assert [result.status for result in results] == ["error", "passed"]
    assert engine._send_request.await_count == 2


@pytest.mark.asyncio
async def test_scenario_executor_does_not_map_failed_run_to_success(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from deeptutor.testlab_backend.schemas.enums import JobStatus
    from deeptutor.testlab_backend.services.execution import executors
    from deeptutor.testlab_backend.services.scenario_execution_engine import ScenarioExecutionEngine

    run = SimpleNamespace(
        id=uuid4(),
        scenario_id=uuid4(),
        status="failed",
        error_message="步骤 1 失败: 未配置有效断言",
        total_steps=1,
        passed_steps=0,
        failed_steps=1,
        skipped_steps=0,
        duration_ms=1,
        report_path=None,
        identifier="TSR-offline",
    )
    session = AsyncMock()
    session.execute.return_value = SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: []))
    factory = Mock()
    factory.return_value.__aenter__ = AsyncMock(return_value=session)
    factory.return_value.__aexit__ = AsyncMock(return_value=None)
    monkeypatch.setattr(executors, "async_session_factory", factory)
    monkeypatch.setattr(ScenarioExecutionEngine, "execute", AsyncMock(return_value=run))
    monkeypatch.setattr(ScenarioExecutionEngine, "__init__", lambda *_: None)

    result = await executors.ScenarioExecutor().execute(uuid4(), {})

    assert result.success is False
    assert result.status == JobStatus.FAILED.value
    assert result.error_message == run.error_message
    assert (result.result_summary["passed"], result.result_summary["failed"]) == (0, 1)
