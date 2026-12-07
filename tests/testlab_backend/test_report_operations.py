"""公共报告接口只使用临时目录和内存夹具，不连接或写入开发数据库。"""
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from deeptutor.testlab_backend.api.v2 import reports
from deeptutor.testlab_backend.services import android_runner, perf_report


def run(**kwargs):
    values = dict(id=uuid4(), project_id=uuid4(), identifier="RUN-1", name="一次批量执行",
                  status="completed", config=None, metrics=None, execution_config=None,
                  total_tests=3, passed_tests=2, failed_tests=1, skipped_tests=0,
                  category="agent", duration_ms=100, report_path=None, error_message=None,
                  created_at=datetime.now(timezone.utc), scenario_id=None, group_id=None)
    values.update(kwargs)
    return SimpleNamespace(**values)


def test_operation_brief_keeps_real_scene_metrics_and_not_pseudo_child_runs():
    item = run(config={"scope": "operation", "selected_scenarios": [{"scenario_id": str(uuid4())}],
                       "scenarios": [{"scenario_id": str(uuid4()), "name": "支付", "status": "completed",
                                      "metrics": {"total_requests": 5, "rps": 2.3, "p95_ms": 90},
                                      "sweep_tiers": [{"concurrency": 2, "status": "failed"}]}]})
    result = reports._operation_brief(item, item.config, performance=True)
    assert result["scenario_count"] == 1
    assert result["scenarios"][0]["metrics"]["p95_ms"] == 90
    assert result["scenarios"][0]["sweep_tiers"][0]["status"] == "failed"


@pytest.mark.parametrize("selected, expected", [
    ([{"scenario_id": ""}], False),
    ([{}], False),
    ([{"scenario_id": "not-a-uuid"}], False),
    ([{"scenario_id": "invalid"}, {"scenario_id": str(uuid4())}], True),
])
def test_operation_requires_valid_rerun_selection(selected, expected):
    item = run(config={"scope": "operation", "selected_scenarios": selected})
    assert reports._can_rerun(item, item.config, kind="apitest") is expected


@pytest.mark.parametrize("status", ["running", "pending", "completed", "failed", "cancelled"])
@pytest.mark.parametrize("performance", [False, True])
def test_operation_brief_never_enables_active_rerun(status, performance):
    item = run(status=status, config={"scope": "operation", "selected_scenarios": [{"scenario_id": str(uuid4())}]})
    brief = reports._operation_brief(item, item.config, performance=performance)
    assert brief["can_rerun"] is (status not in ("running", "pending"))


@pytest.mark.parametrize("kind", ["apitest", "webtest", "androidtest"])
def test_category_operation_status_never_reenables_rerun(kind):
    class Results:
        def __init__(self, rows=None):
            self.rows = rows or []
        def scalar_one(self): return 0
        def one(self): return (0, 0, 0, None)
        def all(self): return self.rows
    class DB:
        def __init__(self): self.calls = 0
        async def execute(self, _query):
            self.calls += 1
            return Results(results.rows) if self.calls == 3 else Results()
    models = {
        "apitest": (reports.APITest, reports.APITestRun, reports.APITestRun.api_test_id),
        "webtest": (reports.WebTest, reports.WebTestRun, reports.WebTestRun.web_test_id),
        "androidtest": (reports.AndroidTestScenario, reports.AndroidTestRun, reports.AndroidTestRun.scenario_id),
    }
    test_model, run_model, foreign_key = models[kind]
    selection_key = "web_test_id" if kind == "webtest" else "scenario_id"
    for status in ("running", "pending", "completed"):
        item = run(status=status, execution_config={
            "scope": "operation",
            "selected_scenarios": [{selection_key: str(uuid4())}],
        })
        results = Results()
        results = Results([(item, "场景")])
        db = DB()
        result = __import__("asyncio").run(reports._category_report(
            db, uuid4(), None, test_model, run_model, foreign_key,
            kind, project_identifier="PR-1"))
        assert result["run_stats"][0]["can_rerun"] is (status == "completed")
        assert result["run_stats"][0]["scope"] == "operation"


@pytest.mark.parametrize("kind", ["apitest", "webtest", "androidtest"])
def test_report_and_junit_require_project_and_current_run(kind, tmp_path, monkeypatch):
    monkeypatch.setattr(reports, "_ROOTS", {}) if hasattr(reports, "_ROOTS") else None
    if kind == "androidtest":
        monkeypatch.setattr(android_runner.settings, "android_workspace_root", str(tmp_path))
        item = run(identifier="ADR-1")
        expected = android_runner.report_root("PR-1", "ADR-1")
        expected.mkdir(parents=True)
        (expected / "index.html").write_text("汇总", encoding="utf-8")
        (expected / "junit.xml").write_text("<testsuite />", encoding="utf-8")
        foreign = android_runner.report_root("PR-2", "ADR-1")
        foreign.mkdir(parents=True)
        item.report_path = foreign.relative_to(tmp_path).as_posix() + "/index.html"
        assert reports._report_file(item, kind, "PR-1") == expected / "index.html"
        assert reports._junit_file(item, "PR-1", kind) == expected / "junit.xml"
        assert reports._report_file(item, kind, "PR-2") is None
    else:
        for category in ("apitest", "webtest", "perftest"):
            from deeptutor.testlab_backend.services import allure_report
            monkeypatch.setitem(allure_report._ROOTS, category, tmp_path / category)
        item = run(identifier="RUN-2", report_path="allure-reports/PR-1/RUN-2/index.html")
        root = tmp_path / kind
        expected = root / "allure-reports" / "PR-1" / "RUN-2"
        expected.mkdir(parents=True)
        (expected / "index.html").write_text("报告", encoding="utf-8")
        assert reports._report_file(item, kind, "PR-1") == expected / "index.html"
        item.report_path = "allure-reports/PR-2/RUN-2/index.html"
        assert reports._report_file(item, kind, "PR-1") is None


def test_perf_report_supports_operation_and_historical_allure(tmp_path, monkeypatch):
    from deeptutor.testlab_backend.services import allure_report
    monkeypatch.setitem(allure_report._ROOTS, "perftest", tmp_path)
    monkeypatch.setattr(perf_report, "report_file", lambda project, identifier, category=None: tmp_path / project / identifier / "index.html")
    current = run(identifier="PFR-current", config={"scope": "operation"})
    expected = tmp_path / "PR-1" / "PFR-current" / "index.html"
    expected.parent.mkdir(parents=True)
    expected.write_text("性能汇总", encoding="utf-8")
    assert reports._report_file(current, "perftest", "PR-1") == expected


def test_perf_logical_stats_group_before_limit(monkeypatch):
    class Scalars:
        def __init__(self, rows): self.rows = rows
        def all(self): return self.rows
    class Result:
        def __init__(self, rows=None, count=0): self.rows, self.count = rows, count
        def scalar_one(self): return self.count
        def scalars(self): return Scalars(self.rows)
    class DB:
        def __init__(self, rows): self.rows = rows
        async def execute(self, query): return Result(count=0) if "COUNT" in str(query).upper() else Result(rows=self.rows)
    old = [run(id=uuid4(), identifier=f"PFR-old-{i}", group_id="old-group", status="completed",
               config={}, metrics={}, duration_ms=10, created_at=datetime(2026, 1, 1, i, tzinfo=timezone.utc)) for i in range(2)]
    current = run(identifier="PFR-parent", config={"scope": "operation", "selected_scenarios": [{}, {}],
                   "scenarios": [{"name": "场景一"}, {"name": "场景二"}]}, status="completed", metrics={}, duration_ms=50)
    monkeypatch.setattr(reports.perf_report, "report_file", lambda project, identifier, category=None: Path("/absent") / identifier)
    result = __import__("asyncio").run(reports._perf_category_report(DB([current, *old]), uuid4(), None, "PR-1", 1))
    assert result["total_runs"] == 2
    assert result["avg_execution_ms"] == 30
    assert len(result["run_stats"]) == 1
    assert result["run_stats"][0]["scenario_count"] == 2


@pytest.mark.asyncio
async def test_delete_running_run_never_touches_database_or_disk():
    DB = SimpleNamespace(get=AsyncMock(return_value=run(status="running")), delete=AsyncMock(), commit=AsyncMock())
    project = SimpleNamespace(id=uuid4(), identifier="PR-1")
    running = run(project_id=project.id, status="running")
    DB.get.return_value = running
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(reports, "_resolve_project", AsyncMock(return_value=project))
    with pytest.raises(HTTPException) as exc:
        await reports.delete_run("PR-1", str(running.id), "user", DB)
    assert exc.value.status_code == 409
    DB.delete.assert_not_awaited()
    DB.commit.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,model", [("androidtest", reports.AndroidTestRun),
                                       ("webtest", reports.WebTestRun),
                                       ("apitest", reports.APITestRun),
                                       ("perftest", reports.PerfRun)])
async def test_operation_rerun_loads_current_project_scenarios_and_returns_parent(kind, model, monkeypatch):
    class Empty:
        def scalars(self): return self
        def all(self): return []
    class Result:
        def scalar_one_or_none(self): return None
        def scalars(self): return Empty()
    class DB:
        def __init__(self, current, scenarios): self.current, self.scenarios = current, scenarios
        async def get(self, queried, key):
            if queried is model and key == self.current.id: return self.current
            return None
        async def execute(self, query): return Result()
    scenario = SimpleNamespace(id=uuid4(), identifier="S-1", name="当前场景", script_path="tests/s.spec.ts",
                               device_id="device", total_test_runs=0, last_run_status=None)
    current = run(status="failed", config=None, execution_config=None)
    project = SimpleNamespace(id=current.project_id, identifier="PR-1")
    config = {"scope": "operation", "selected_scenarios": [{"scenario_id": str(scenario.id), "web_test_id": str(scenario.id)}]}
    if kind == "perftest": current.config = config
    else: current.execution_config = config
    db = DB(current, [scenario])
    monkeypatch.setattr(reports, "_resolve_project", AsyncMock(return_value=project))
    monkeypatch.setattr(reports, "_get_selected_scenarios", AsyncMock(return_value=[scenario]))
    function = AsyncMock(return_value={"run_id": str(uuid4()), "identifier": "NEW-1", "status": "running"})
    if kind == "androidtest":
        monkeypatch.setattr("deeptutor.testlab_backend.services.android_operation.execute_android_scenarios", function)
    elif kind == "webtest":
        monkeypatch.setattr("deeptutor.testlab_backend.services.test_execution_aggregation.execute_web_suites", function)
    elif kind == "apitest":
        monkeypatch.setattr("deeptutor.testlab_backend.services.test_execution_aggregation.execute_api_scenarios", function)
    else:
        from deeptutor.testlab_backend.services import perf_runner
        monkeypatch.setattr(perf_runner, "start_runs", AsyncMock(return_value=(function.return_value, AsyncMock())))
    result = await reports.rerun_api_run("PR-1", str(current.id), "user", db)
    if kind == "perftest":
        from deeptutor.testlab_backend.services import perf_runner
        perf_runner.start_runs.assert_awaited_once()
    else:
        function.assert_awaited_once()
    assert result["parent_run_id"] == result["run_id"] and result["status"] == "running"


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [2, 1])
async def test_android_counter_inconsistency_and_duplicate_names(count, tmp_path, monkeypatch):
    """合法重名不丢失；报告数量与明细不一致时显式失败，不启动真实 Vitest。"""
    from deeptutor.testlab_backend.services import android_runner
    monkeypatch.setattr(android_runner.settings, "android_workspace_root", str(tmp_path))
    monkeypatch.setattr("deeptutor.testlab_backend.services.midscene_service.midscene_env", lambda: {})
    monkeypatch.setattr("deeptutor.testlab_backend.services.web_test_service._ensure_node_in_path", lambda env: env)
    monkeypatch.setattr("deeptutor.testlab_backend.services.web_test_service._get_npx_cmd", lambda: ["npx"])
    def fake_process(_cmd, **kwargs):
        payload = {"numTotalTests": count, "numPassedTests": 1, "numFailedTests": 0,
                   "testResults": [{"name": "same.ts", "assertionResults": [
                       {"title": "重名", "fullName": "重名", "status": "passed"},
                       {"title": "重名", "fullName": "重名", "status": "passed"},
                   ]}]}
        (tmp_path / "runtime" / "PR-1" / "ADR-1" / "vitest-results.json").write_text(__import__("json").dumps(payload))
        return 0, False
    monkeypatch.setattr(android_runner.web_case_runner, "_run_pytest_process", fake_process)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "sample.spec.ts").write_text("", encoding="utf-8")
    result = await android_runner.execute_android_script("tests/sample.spec.ts", "PR-1", "ADR-1")
    assert result["total"] == 2 and len(result["cases"]) == 2
    if count == 1:
        assert result["status"] == "failed" and result["failed"] == 2
    else:
        assert result["passed"] == 2
