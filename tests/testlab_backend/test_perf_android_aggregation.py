import asyncio
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from deeptutor.testlab_backend.services import android_operation, android_runner, perf_locust, perf_operation, perf_report, perf_runner, perf_script
from deeptutor.testlab_backend.services import test_execution_aggregation as aggregation


class FakeDB:
    def __init__(self, run):
        self.run = run
        self.added = []
        self.commits = 0

    def add(self, row):
        self.added.append(row)

    async def commit(self):
        self.commits += 1

    async def refresh(self, row):
        assert row is self.run

    async def get(self, model, key):
        if isinstance(model, Mock) and model() is self.run:
            return self.run if str(key) == str(self.run.id) else None
        if model is type(self.run) and str(key) == str(self.run.id):
            return self.run
        if getattr(model, "__name__", "") == "PerfScenario":
            return "existing-script"
        return None


class FakeFactory:
    def __init__(self, db):
        self.db = db

    def __call__(self):
        return self

    async def __aenter__(self):
        return self.db

    async def __aexit__(self, *_):
        return None


@pytest.fixture(autouse=True)
def isolated_operation_state(monkeypatch, tmp_path):
    monkeypatch.setattr(perf_script, "workspace_root", lambda: tmp_path / "perftest")
    for mapping in (aggregation._ACTIVE, aggregation._CLEANUP, aggregation._CANCEL_HOOKS,
                    perf_runner.LIVE, perf_operation._LIVE, perf_operation._CONTEXT):
        mapping.clear()
    perf_operation._CANCELLED.clear()
    android_operation._DEVICE_LOCKS.clear()
    monkeypatch.setattr(perf_runner, "_start_gpu_monitor_if_configured", AsyncMock())
    monkeypatch.setattr(perf_runner, "_stop_gpu_monitor_and_save", AsyncMock())
    yield
    for mapping in (aggregation._ACTIVE, aggregation._CLEANUP, aggregation._CANCEL_HOOKS,
                    perf_runner.LIVE, perf_operation._LIVE, perf_operation._CONTEXT):
        mapping.clear()
    perf_operation._CANCELLED.clear()
    android_operation._DEVICE_LOCKS.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 3])
async def test_perf_one_selection_creates_one_parent_and_one_report(count, monkeypatch):
    run = SimpleNamespace(id=uuid4(), project_id=uuid4(), identifier="PFR-parent",
                          name="批量压测", category="agent", config={}, metrics={}, status="running",
                          started_at=None, finished_at=None, duration_ms=0, failure_reasons=None,
                          error_message=None, report_path=None)
    db = FakeDB(run)
    monkeypatch.setattr(perf_operation, "async_session_factory", lambda: FakeFactory(db))
    monkeypatch.setattr(perf_runner, "PerfRun", Mock(return_value=run))
    monkeypatch.setattr(perf_runner, "_alloc_run_numbers", AsyncMock(return_value=0))
    monkeypatch.setattr(perf_runner, "_materialize_inline_dataset", AsyncMock(side_effect=lambda _db, _pid, cfg, _category: cfg))
    monkeypatch.setattr(perf_report, "render_operation_report", Mock(return_value="reports/PR-1/PFR-parent.html"))
    calls = []

    async def collect(_child_id, live, _category, config, *_args, **_kwargs):
        calls.append(config["concurrency"])
        return {"total_requests": 10, "success": 8, "failed": 2, "rps": 5.0, "p95_ms": 200}, None

    monkeypatch.setattr(perf_runner, "_collect_child", collect)
    scenarios = [SimpleNamespace(id=uuid4(), identifier=f"PS-{i}", name=f"场景 {i}", category="agent",
                                 config={"duration_seconds": 5, "concurrency": i + 1}, thresholds={})
                 for i in range(count)]
    result, _ = await perf_runner.start_runs(db, SimpleNamespace(id=run.project_id, identifier="PR-1"), scenarios)
    await aggregation.wait(result["run_id"])
    assert len({id(row) for row in db.added}) == 1
    assert calls == list(range(1, count + 1))
    assert run.status == "completed"
    assert len(run.metrics["scenarios"]) == count
    assert run.metrics["total_requests"] == 10 * count
    assert run.metrics["failed"] == 2 * count
    assert run.metrics["success"] == 8 * count
    assert "p95_ms" not in run.metrics  # 不把不同场景的延迟拼成无依据的新指标。
    assert perf_report.render_operation_report.call_count == 1
    assert run.finished_at is not None
    assert not perf_runner.LIVE and not perf_operation._LIVE
    assert not any(isinstance(value, str) and " unconscious" in value for value in run.metrics)


@pytest.mark.asyncio
async def test_perf_single_sweep_keeps_tiers_cooldown_and_threshold_abort_is_terminal(monkeypatch):
    run = SimpleNamespace(id=uuid4(), project_id=uuid4(), identifier="PFR-sweep", name="sweep",
                          category="agent", config={"scope": "operation"}, metrics={}, status="running",
                          started_at=None, finished_at=None, duration_ms=0, failure_reasons=None,
                          error_message=None, report_path=None, scenario_id=uuid4())
    db = FakeDB(run)
    monkeypatch.setattr(perf_operation, "async_session_factory", lambda: FakeFactory(db))
    monkeypatch.setattr(perf_runner, "PerfRun", Mock(return_value=run))
    monkeypatch.setattr(perf_runner, "_alloc_run_numbers", AsyncMock(return_value=0))
    monkeypatch.setattr(perf_runner, "_materialize_inline_dataset", AsyncMock(side_effect=lambda _db, _pid, cfg, _category: cfg))
    monkeypatch.setattr(perf_report, "render_operation_report", Mock(return_value="report.html"))
    sleep = AsyncMock()
    monkeypatch.setattr(perf_operation.asyncio, "sleep", sleep)

    async def collect(_child_id, live, _category, config, *_args, **_kwargs):
        # 真实引擎的阈值提前中止也会设置事件并以 aborted_by_thresholds 标记部分指标。
        live.cancel_event.set()
        return {"total_requests": 5, "failed": 3, "rps": 3,
                "aborted_by_thresholds": ["error_rate 60% 超过阈值 1%"]}, None

    monkeypatch.setattr(perf_runner, "_collect_child", collect)
    scenario = SimpleNamespace(id=run.scenario_id, identifier="PS-sweep", name="两档", category="agent",
                               config={"duration_seconds": 5, "sweep_tiers": [2, 4], "cooldown_seconds": 7},
                               thresholds={"error_rate_max": 1})
    result, _ = await perf_runner.start_runs(db, SimpleNamespace(id=run.project_id, identifier="PR-1"), [scenario])
    await aggregation.wait(result["run_id"])
    assert run.status == "failed"
    assert run.finished_at is not None
    assert run.report_path == "report.html"
    assert len(run.metrics["sweep_tiers"]) == 1
    assert run.metrics["failed"] == 3 and run.metrics["success"] == 2
    assert sleep.await_count == 0  # 中止后不能继续执行第二档。
    assert perf_report.render_operation_report.call_count == 1
    assert not perf_operation._CANCELLED and not perf_operation._CONTEXT


@pytest.mark.asyncio
async def test_perf_startup_error_is_a_failed_child_not_index_error(monkeypatch):
    run = SimpleNamespace(id=uuid4(), project_id=uuid4(), identifier="PFR-error", name="err",
                          category="business", config={}, metrics={}, status="running",
                          started_at=None, finished_at=None, duration_ms=0, failure_reasons=None,
                          error_message=None, report_path=None)
    db = FakeDB(run)
    monkeypatch.setattr(perf_operation, "async_session_factory", lambda: FakeFactory(db))
    monkeypatch.setattr(perf_runner, "PerfRun", Mock(return_value=run))
    monkeypatch.setattr(perf_runner, "_alloc_run_numbers", AsyncMock(return_value=0))
    monkeypatch.setattr(perf_runner, "_materialize_inline_dataset", AsyncMock(side_effect=lambda _db, _pid, cfg, _category: cfg))
    monkeypatch.setattr(perf_runner, "_collect_child", AsyncMock(side_effect=OSError("pytest unavailable")))
    monkeypatch.setattr(perf_script, "write_scenario_script", AsyncMock(return_value="script.py"))
    monkeypatch.setattr(perf_report, "render_operation_report", Mock(return_value="report.html"))
    _, _ = await perf_runner.start_runs(db, SimpleNamespace(id=run.project_id, identifier="PR-1"), [
        SimpleNamespace(id=uuid4(), identifier="PS-error", name="启动失败", category="business",
                        config={"duration_seconds": 5, "url": "http://127.0.0.1:65534/not-called"}, thresholds={}),
    ])
    await aggregation.wait(str(run.id))
    assert run.status == "failed"
    assert "OSError" in run.error_message and "IndexError" not in run.error_message
    assert len(run.metrics["scenarios"]) == 1


@pytest.mark.asyncio
@pytest.mark.asyncio
async def test_perf_report_failure_keeps_final_metrics_and_ends_run(monkeypatch):
    run = SimpleNamespace(id=uuid4(), project_id=uuid4(), identifier="PFR-publish-error", name="压测",
                          category="agent", config={}, metrics={}, status="running",
                          started_at=None, finished_at=None, duration_ms=0, failure_reasons=None,
                          error_message=None, report_path=None)
    db = FakeDB(run)
    monkeypatch.setattr(perf_operation, "async_session_factory", lambda: FakeFactory(db))
    monkeypatch.setattr(perf_runner, "PerfRun", Mock(return_value=run))
    monkeypatch.setattr(perf_runner, "_alloc_run_numbers", AsyncMock(return_value=0))
    monkeypatch.setattr(perf_runner, "_materialize_inline_dataset", AsyncMock(side_effect=lambda _db, _pid, cfg, _category: cfg))
    monkeypatch.setattr(perf_runner, "_collect_child", AsyncMock(return_value=({
        "total_requests": 5, "success": 5, "failed": 0, "p95_ms": 30}, None)))
    monkeypatch.setattr(perf_report, "render_operation_report", Mock(side_effect=OSError("disk full")))
    result, _ = await perf_runner.start_runs(db, SimpleNamespace(id=run.project_id, identifier="PR-1"), [
        SimpleNamespace(id=uuid4(), identifier="PS-1", name="成功压测", category="agent",
                        config={"duration_seconds": 5}, thresholds={}),
    ])
    await aggregation.wait(result["run_id"])
    assert run.status == "failed" and run.finished_at is not None
    assert run.metrics["total_requests"] == 5
    assert run.report_path is None
    assert "报告发布失败" in run.error_message and "disk full" in run.error_message
    assert not perf_operation._CONTEXT and not perf_operation._LIVE


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 3])
async def test_android_one_selection_publishes_once_and_has_case_xml(count, monkeypatch, tmp_path):
    monkeypatch.setattr(android_runner.settings, "android_workspace_root", str(tmp_path / "android"))
    scenarios = [SimpleNamespace(id=uuid4(), identifier=f"AND-{index}", name=f"场景 {index}",
                                 script_path=f"tests/scene-{index}.spec.ts", device_id="shared-device",
                                 total_test_runs=0, last_run_status=None)
                 for index in range(count)]
    run = SimpleNamespace(id=uuid4(), project_id=uuid4(), identifier="ADR-parent", status="running",
                          execution_config={}, total_tests=0, passed_tests=0, failed_tests=0, skipped_tests=0,
                          duration_ms=0, report_path=None, error_message=None, finished_at=None)
    db = FakeDB(run)
    monkeypatch.setattr(android_operation, "async_session_factory", lambda: FakeFactory(db))
    monkeypatch.setattr(android_operation, "AndroidTestRun", Mock(return_value=run))
    active = 0
    peak = 0
    locks = []

    async def atomic(script_path, project_identifier, identifier, **_kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        locks.append(android_operation._DEVICE_LOCKS[(str(run.project_id), "shared-device")])
        await asyncio.sleep(0)
        root = android_runner.workspace_root() / "runtime" / project_identifier / identifier
        root.mkdir(parents=True, exist_ok=True)
        (root / "report.html").write_text("原子附件", encoding="utf-8")
        active -= 1
        return {"identifier": identifier, "status": "completed", "total": 2,
                "passed": 1, "failed": 1, "skipped": 0, "duration_ms": 30,
                "cases": [{"name": "passes", "status": "passed"}, {"name": "fails", "status": "failed", "message": "boom"}],
                "report_path": "atomic.html", "_report_dir": str(root)}

    monkeypatch.setattr(android_runner, "execute_android_script", atomic)
    result = await android_operation.execute_android_scenarios(
        db, SimpleNamespace(id=run.project_id, identifier="PR-1"), scenarios,
        execution_config={"timeout": 10},
    )
    await aggregation.wait(result["run_id"])
    assert len({id(row) for row in db.added}) == 1
    assert len(run.execution_config["scenarios"]) == count
    assert run.total_tests == 2 * count and run.failed_tests == count
    assert run.total_tests == run.passed_tests + run.failed_tests + run.skipped_tests
    assert run.status == "failed" and run.finished_at is not None
    report = android_runner.resolve_report(run.report_path)
    assert report is not None and "fails" in report.read_text(encoding="utf-8")
    junit = report.parent / "junit.xml"
    assert f'tests="{2 * count}"' in junit.read_text(encoding="utf-8")
    assert junit.read_text(encoding="utf-8").count("<testcase") == 2 * count
    assert peak == 1 and len(set(locks)) == 1
    assert all(child.get("artifact_path") for child in run.execution_config["scenarios"])


@pytest.mark.asyncio
async def test_android_empty_vitest_json_has_explicit_failed_case(tmp_path, monkeypatch):
    monkeypatch.setattr(android_runner.settings, "android_workspace_root", str(tmp_path))
    monkeypatch.setattr("deeptutor.testlab_backend.services.midscene_service.midscene_env", lambda: {})
    monkeypatch.setattr("deeptutor.testlab_backend.services.web_test_service._ensure_node_in_path", lambda env: env)
    monkeypatch.setattr("deeptutor.testlab_backend.services.web_test_service._get_npx_cmd", lambda: ["npx"])

    def fake_process(_cmd, **kwargs):
        output = kwargs["temp_dir"] / "vitest-results.json"
        output.write_text('{"numTotalTests": 0, "numPassedTests": 0, "numFailedTests": 0}', encoding="utf-8")
        (kwargs["temp_dir"] / "pytest-output.log").write_text("no suites collected", encoding="utf-8")
        return 0, False

    monkeypatch.setattr(android_runner.web_case_runner, "_run_pytest_process", fake_process)
    _script = tmp_path / "tests" / "sample.spec.ts"
    _script.parent.mkdir()
    _script.write_text("", encoding="utf-8")
    result = await android_runner.execute_android_script("tests/sample.spec.ts", "PR-1", "ADR-1")
    assert result["status"] == "failed" and result["total"] == 1 and result["failed"] == 1
    assert result["cases"][0]["status"] == "failed"
    assert "未生成可解析" in result["cases"][0]["message"]
    assert android_runner.resolve_report("../outside.html") is None


@pytest.mark.asyncio
async def test_android_missing_script_has_matching_count_and_detail(tmp_path, monkeypatch):
    monkeypatch.setattr(android_runner.settings, "android_workspace_root", str(tmp_path))
    run = SimpleNamespace(id=uuid4(), project_id=uuid4(), identifier="ADR-empty", status="running",
                          execution_config={}, total_tests=0, passed_tests=0, failed_tests=0, skipped_tests=0,
                          duration_ms=0, report_path=None, error_message=None, finished_at=None)
    db = FakeDB(run)
    monkeypatch.setattr(android_operation, "async_session_factory", lambda: FakeFactory(db))
    monkeypatch.setattr(android_operation, "AndroidTestRun", Mock(return_value=run))
    result = await android_operation.execute_android_scenarios(
        db, SimpleNamespace(id=run.project_id, identifier="PR-1"),
        [SimpleNamespace(id=uuid4(), identifier="AND-empty", name="未绑定脚本", script_path=None, device_id=None)],
    )
    await aggregation.wait(result["run_id"])
    assert run.total_tests == run.skipped_tests == 1
    assert run.status == "completed"
    assert run.total_tests == len(run.execution_config["cases"])
    assert "尚未绑定脚本" in android_runner.resolve_report(run.report_path).read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_android_cancel_preserves_completed_scene_and_isolates_other_project_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(android_runner.settings, "android_workspace_root", str(tmp_path / "android"))
    scenarios = [SimpleNamespace(
        id=uuid4(), identifier=f"AND-cancel-{i}", name=f"场景 {i}",
        script_path=f"tests/cancel-{i}.spec.ts", device_id="shared-device",
        total_test_runs=0, last_run_status=None,
    ) for i in range(2)]
    run = SimpleNamespace(
        id=uuid4(), project_id=uuid4(), identifier="ADR-cancel", status="running",
        execution_config={}, total_tests=0, passed_tests=0, failed_tests=0, skipped_tests=0,
        duration_ms=0, report_path=None, error_message=None, finished_at=None, started_at=None,
    )
    db = FakeDB(run)
    monkeypatch.setattr(android_operation, "async_session_factory", lambda: FakeFactory(db))
    monkeypatch.setattr(android_operation, "AndroidTestRun", Mock(return_value=run))
    active_devices = set()
    peak = 0

    async def atomic(script_path, project_identifier, identifier, **_kwargs):
        nonlocal peak
        root = android_runner.workspace_root() / "runtime" / project_identifier / identifier
        root.mkdir(parents=True, exist_ok=True)
        if script_path.endswith("cancel-0.spec.ts"):
            await asyncio.sleep(0)
            return {"identifier": identifier, "status": "completed", "stats": {"total": 1, "skipped": 0},
                    "total": 1, "skipped": 0, "passed": 1, "failed": 0, "duration_ms": 12,
                    "cases": [{"name": "已完成用例", "status": "passed"}],
                    "report_path": "atomic.html", "_report_dir": str(root)}
        active_devices.add(script_path)
        peak = max(peak, len(active_devices))
        try:
            # 不同项目的同 ID 设备使用独立锁，不能借此绕过当前项目的设备互斥。
            other_project_key = ("other-project", "shared-device")
            other_project_lock = android_operation._DEVICE_LOCKS.setdefault(other_project_key, asyncio.Lock())
            async with other_project_lock:
                await asyncio.sleep(0)
            await asyncio.Event().wait()
        finally:
            active_devices.discard(script_path)

    monkeypatch.setattr(android_runner, "execute_android_script", atomic)
    result = await android_operation.execute_android_scenarios(
        db, SimpleNamespace(id=run.project_id, identifier="PR-1"), scenarios,
    )
    while not active_devices:
        await asyncio.sleep(0.01)
    assert await asyncio.wait_for(aggregation.cancel(result["run_id"]), timeout=3)
    items = {item["scenario_id"]: item for item in run.execution_config["scenarios"]}
    assert items[str(scenarios[0].id)]["status"] == "completed"
    assert items[str(scenarios[0].id)]["passed"] == 1
    assert items[str(scenarios[0].id)]["cases"][0]["name"] == "已完成用例"
    assert items[str(scenarios[0].id)]["artifact_path"]
    assert items[str(scenarios[1].id)]["status"] == "cancelled"
    assert items[str(scenarios[1].id)]["skipped"] == 1
    assert run.status == "cancelled" and run.finished_at is not None
    assert run.started_at is not None
    assert peak == 1
    assert android_runner.resolve_report(run.report_path) is not None


@pytest.mark.asyncio
async def test_android_report_publish_failure_is_explicit_and_not_running(monkeypatch):
    run = SimpleNamespace(
        id=uuid4(), project_id=uuid4(), identifier="ADR-publish-error", status="running",
        execution_config={}, total_tests=0, passed_tests=0, failed_tests=0, skipped_tests=0,
        duration_ms=0, report_path=None, error_message=None, finished_at=None, started_at=None,
    )
    db = FakeDB(run)
    monkeypatch.setattr(android_operation, "async_session_factory", lambda: FakeFactory(db))
    monkeypatch.setattr(android_operation, "AndroidTestRun", Mock(return_value=run))
    monkeypatch.setattr(android_operation, "_publish", Mock(side_effect=OSError("disk full")))
    result = await android_operation.execute_android_scenarios(
        db, SimpleNamespace(id=run.project_id, identifier="PR-1"),
        [SimpleNamespace(id=uuid4(), identifier="AND-1", name="无脚本", script_path=None,
                         device_id=None, total_test_runs=0, last_run_status=None)],
    )
    await aggregation.wait(result["run_id"])
    assert run.status == "failed"
    assert run.report_path is None and run.finished_at is not None
    assert "报告发布失败" in run.error_message and "disk full" in run.error_message
    assert run.execution_config["scenarios"][0]["status"] == "skipped"


@pytest.mark.asyncio
async def test_perf_overview_assigns_mixed_parent_to_selected_categories(monkeypatch):
    from deeptutor.testlab_backend.api.v2 import perf_tests

    project = SimpleNamespace(id=uuid4(), identifier="PR-1")
    created_at = datetime.now(timezone.utc)
    mixed = perf_run(
        "PFR-mixed", "mixed", "completed", created_at,
        config={"scope": "operation", "selected_scenarios": [
            {"scenario_id": str(uuid4()), "category": "llm"},
            {"scenario_id": str(uuid4()), "category": "business"},
        ]},
    )
    agent = perf_run("PFR-agent", "agent", "running", created_at)
    historical = perf_run("PFR-history", "llm", "completed", created_at, config={"scope": "scenario"})
    # SQLAlchemy 窄行没有加载 metrics；损坏或不完整选择快照也不能访问不存在属性。
    narrow = SimpleNamespace(id=uuid4(), category="mixed", status="completed", config={
        "scope": "operation", "selected_scenarios": [{}],
        "scenarios": [{"category": "agent"}],
    })
    invalid_narrow = SimpleNamespace(id=uuid4(), category="mixed", status="completed", config={
        "scope": "operation", "selected_scenarios": [], "scenarios": [],
    })

    class Rows:
        def __init__(self, values): self.values = values
        def all(self): return self.values
        def scalars(self): return self

    class DB:
        def __init__(self): self.calls = 0
        async def execute(self, _query):
            self.calls += 1
            return [
                Rows([("llm", 1), ("agent", 1), ("business", 1)]),
                Rows([mixed, agent, historical, narrow, invalid_narrow]),
                Rows([mixed, agent, historical]),
            ][self.calls - 1]

    monkeypatch.setattr(perf_tests, "_resolve_project", AsyncMock(return_value=project))
    result = await perf_tests.get_perf_overview("PR-1", "user", DB())
    modules = result["modules"]
    assert modules["llm"]["total_runs"] == 2
    assert modules["business"]["total_runs"] == 1
    assert modules["agent"]["total_runs"] == 2
    assert modules["business"]["running_count"] == 0
    assert modules["llm"]["running_count"] == 0
    assert modules["agent"]["running_count"] == 1
    assert [row["identifier"] for row in modules["business"]["recent_runs"]] == ["PFR-mixed"]
    assert [row["identifier"] for row in modules["agent"]["recent_runs"]] == ["PFR-agent"]
    assert modules["llm"]["last_run"]["identifier"] == "PFR-mixed"


def perf_run(identifier, category, run_status, created_at, *, config=None):
    return SimpleNamespace(
        id=uuid4(), identifier=identifier, name=identifier, category=category, status=run_status,
        config=config or {}, metrics={"rps": 3, "p95_ms": 40}, created_at=created_at,
        duration_ms=100,
    )


def test_locust_preserves_success_and_failure_counts():
    row = {"Request Count": "15", "Failure Count": "3", "Requests/s": "2.5",
           "Average Response Time": "12", "Min Response Time": "1", "Max Response Time": "30",
           "50%": "9", "95%": "20", "99%": "30"}
    # 计数函数随脚本内嵌进 business 工作区，提取真实模板而不是复制一份实现。
    script = perf_locust._TEST_TEMPLATE.split("def _metrics", 1)[1].split("def _check", 1)[0]
    scope = {"_col": lambda agg, *keys: next(agg[key] for key in keys if key in agg and agg[key] != "")}
    exec("def _metrics" + script, scope)
    metrics = scope["_metrics"](row)
    assert metrics["total_requests"] == 15
    assert metrics["success"] == 12 and metrics["failed"] == 3
    assert metrics["error_rate"] == 20.0
