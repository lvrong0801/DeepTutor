import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest

from deeptutor.testlab_backend.services import test_execution_aggregation as service


class FakeDB:
    def __init__(self, run):
        self.run = run
        self.added = []
        self.commits = 0

    def add(self, value):
        if value is self.run:
            self.added.append(value)

    async def commit(self):
        self.commits += 1

    async def refresh(self, value):
        assert value is self.run

    async def get(self, model, key):
        # Match SQLAlchemy's model identity lookup. Never call a model Mock
        # merely to manufacture an answer while handling session.get().
        if model is service.WebTestRun or model is service.APITestRun:
            return self.run if UUID(str(key)) == self.run.id else None
        if model is type(self.run) and key == self.run.id:
            return self.run
        if model is service.Project:
            return SimpleNamespace(id=self.run.project_id, identifier="PR-test")
        return None


class FakeFactory:
    def __init__(self, db):
        self.db = db
        self.sessions = 0

    def __call__(self):
        self.sessions += 1
        return self

    async def __aenter__(self):
        return self.db

    async def __aexit__(self, *_):
        return None


@pytest.fixture(autouse=True)
def clear_tasks():
    service._ACTIVE.clear()
    service._CLEANUP.clear()
    service._CANCEL_HOOKS.clear()
    yield
    service._ACTIVE.clear()
    service._CLEANUP.clear()
    service._CANCEL_HOOKS.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 3])
async def test_web_operation_is_one_public_run_and_one_report(count, monkeypatch):
    calls = []

    async def atomic(*_, **__):
        return {
            "identifier": f"WTR-child-{len(calls)}", "status": "completed",
            "stats": {"total": 2, "skipped": 0}, "passed": 2, "failed": 0,
            "case_details": [{"name": "case-ok", "status": "passed"}, {"name": "case-ok-2", "status": "passed"}],
        }

    async def collect_atomic(*args, **kwargs):
        calls.append((args, kwargs))
        return await atomic(*args, **kwargs)

    monkeypatch.setattr(service.web_case_runner if hasattr(service, "web_case_runner") else __import__(
        "deeptutor.testlab_backend.services.web_case_runner", fromlist=["_execute_pytest"]
    ), "_execute_pytest", collect_atomic)
    monkeypatch.setattr("deeptutor.testlab_backend.services.web_case_runner.resolve_script", lambda _: Mock())
    monkeypatch.setattr("deeptutor.testlab_backend.services.allure_report.generate_single_file_report",
                        Mock(return_value="allure-reports/PR-test/parent/index.html"))
    run = SimpleNamespace(
        id=uuid4(), project_id=uuid4(), identifier="WTR-parent", execution_config={},
        status="running", total_tests=0, passed_tests=0, failed_tests=0, skipped_tests=0,
        duration_ms=0, report_path=None, error_message=None,
    )

    class OperationModelMeta(type):
        def __instancecheck__(cls, instance):
            return instance is run

    class OperationModel(metaclass=OperationModelMeta):
        def __new__(cls, **kwargs):
            return run

    monkeypatch.setattr(service, "WebTestRun", OperationModel)
    db = FakeDB(run)
    factory = FakeFactory(db)
    tests = [SimpleNamespace(
        id=uuid4(), sub_function_id=uuid4(), name=f"scene-{i}", script_path=f"tests/{i}",
        script_language="python", base_url="https://app.example",
    ) for i in range(count)]
    result = await service.execute_web_suites(
        db, SimpleNamespace(id=run.project_id, identifier="PR-test"), tests, session_factory=factory,
    )
    await service.wait(result["run_id"])
    assert len({id(row) for row in db.added}) == 1
    assert db.added[0].id == run.id
    assert len(calls) == count
    publisher = __import__("deeptutor.testlab_backend.services.allure_report", fromlist=["generate_single_file_report"])
    task = service._ACTIVE.get(result["run_id"])
    assert task is None or task.done()
    assert run.status == "completed", f"父运行状态: {run.status}，错误: {run.error_message}"
    assert run.execution_config.get("scenarios"), "父运行没有保存子执行明细"
    assert publisher.generate_single_file_report.call_count == 1
    assert len(publisher.generate_single_file_report.call_args.kwargs["result_run_identifiers"]) == count
    assert len(run.execution_config["scenarios"]) == count
    assert len(run.execution_config["cases"]) == 2 * count
    assert run.total_tests == 2 * count
    assert run.status == "completed"
    assert factory.sessions == 1


@pytest.mark.asyncio
async def test_api_scene_groups_cases_and_no_scripts_are_visible(monkeypatch):
    from deeptutor.testlab_backend.services import api_case_runner

    async def atomic(*_, **__):
        return {
            "identifier": f"ATR-child-{uuid4()}", "status": "completed",
            "stats": {"total": 1, "skipped": 0}, "passed": 1, "failed": 0,
            "case_details": [{"name": "atomic-case", "status": "passed"}],
        }

    monkeypatch.setattr(api_case_runner, "_execute_pytest", atomic)
    monkeypatch.setattr(api_case_runner, "_APITEST_ROOT", __import__("pathlib").Path.cwd())
    script = __import__("pathlib").Path(__file__)
    root = api_case_runner._APITEST_ROOT.resolve()
    relative_script = script.resolve().relative_to(root).as_posix()
    scenarios = [SimpleNamespace(id=uuid4(), name="登录")]
    cases = [
        SimpleNamespace(id=uuid4(), scenario="登录", case_no="C-1", title="正常登录", script_path=relative_script),
        SimpleNamespace(id=uuid4(), scenario="登录", case_no="C-2", title="未生成脚本", script_path=None),
    ]
    run = SimpleNamespace(
        id=uuid4(), project_id=uuid4(), identifier="ATR-parent", execution_config={},
        status="running", total_tests=0, passed_tests=0, failed_tests=0, skipped_tests=0,
        duration_ms=0, report_path=None, error_message=None,
    )
    monkeypatch.setattr(service, "APITestRun", Mock(return_value=run))
    publisher = Mock(return_value="allure-reports/PR-test/parent/index.html")
    monkeypatch.setattr("deeptutor.testlab_backend.services.allure_report.generate_single_file_report", publisher)
    db = FakeDB(run)
    factory = FakeFactory(db)
    result = await service.execute_api_scenarios(
        db, SimpleNamespace(id=run.project_id, identifier="PR-test"), scenarios, cases,
        session_factory=factory,
    )
    await service.wait(result["run_id"])
    task = service._ACTIVE.get(result["run_id"])
    assert task is None or task.done()
    assert run.status == "completed", f"父运行状态: {run.status}，错误: {run.error_message}"
    assert len({id(row) for row in db.added}) == 1
    assert db.added[0].id == run.id
    assert len(run.execution_config["scenarios"]) == 1
    assert run.execution_config["scenarios"][0]["total_cases"] == 2
    assert len(run.execution_config["scenarios"][0]["executions"]) == 2
    assert run.skipped_tests == 1
    assert run.passed_tests == 1
    assert publisher.call_count == 1
    assert any(x["message"] for x in run.execution_config["cases"] if x["status"] == "skipped")


@pytest.mark.asyncio
async def test_cancel_waits_for_database_cleanup(monkeypatch):
    run = SimpleNamespace(id=uuid4(), status="running", identifier="WTR-cancel", error_message=None)
    db = FakeDB(run)
    factory = FakeFactory(db)
    monkeypatch.setattr(service, "async_session_factory", factory)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def operation():
        entered.set()
        await release.wait()

    db.add(run)
    result = await service._create_run(db, run, operation(), None)
    await entered.wait()
    assert await service.cancel(result["run_id"])
    assert run.status == "cancelled"
    assert not service._ACTIVE and not service._CLEANUP


@pytest.mark.asyncio
async def test_failed_operation_persists_started_and_finished_times(monkeypatch):
    run = SimpleNamespace(
        id=uuid4(), project_id=uuid4(), status="running", identifier="ADR-failure",
        error_message=None, started_at=None, finished_at=None, duration_ms=0,
    )
    db = FakeDB(run)
    factory = FakeFactory(db)
    monkeypatch.setattr(service, "async_session_factory", factory)

    async def operation():
        await asyncio.sleep(0)
        raise RuntimeError("runner setup failed")

    result = await service._create_run(db, run, operation(), factory)
    await asyncio.sleep(0)
    task = service._ACTIVE[result["run_id"]]
    entered_commits = db.commits
    await service.wait(result["run_id"])
    assert entered_commits == 1  # started_at 已随创建记录落库，而不是仅挂在内存对象上。
    with pytest.raises(RuntimeError, match="runner setup failed"):
        task.result()  # wait() 聚合异常以保持业务流程，调试时仍须检查原任务。
    assert run.status == "failed"
    assert run.started_at is not None and run.finished_at is not None
    assert run.duration_ms >= 0
    assert "RuntimeError" in run.error_message
    assert not service._ACTIVE and not service._CLEANUP
