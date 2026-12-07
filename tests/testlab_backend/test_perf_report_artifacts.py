"""性能报告查看/补建回归。只用内存结果与临时目录，不触发压测或网络请求。"""
import csv
import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from deeptutor.testlab_backend.api.v2 import perf_tests, reports
from deeptutor.testlab_backend.services import (
    perf_capacity,
    perf_report,
    perf_report_artifacts,
    perf_script,
)


def completed_run(**changes):
    values = dict(
        id=uuid4(), project_id=uuid4(), identifier="PFR-038", name="历史大模型测试",
        category="mixed", status="completed", scenario_id=None,
        config={"scope": "operation", "model": "Kimi-K3", "concurrency": 4,
                "api_key": "must-not-leak", "nested": {"access_token": "must-not-leak"}},
        metrics={"engine": "evalscope", "total_requests": 100, "success": 95, "failed": 5,
                 "error_rate": 5.0, "rps": 2.0, "avg_ms": 2000.0, "p50_ms": 1900.0,
                 "p95_ms": 2200.0, "p99_ms": 2500.0, "min_ms": 100.0, "max_ms": 2800.0,
                 "ttft_avg_ms": 300.0, "ttft_p95_ms": 500.0, "tokens_per_sec_avg": 50.0,
                 "tpot_avg_ms": 100.0, "itl_avg_ms": 98.0, "total_throughput_tok_s": 99.0,
                 "input_tokens_total": 1000, "output_tokens_total": 1000},
        duration_ms=65000, report_path=None, failure_reasons=[], error_message=None,
        started_at=None, finished_at=None, created_at=None, group_id=None,
    )
    values.update(changes)
    return SimpleNamespace(**values)


@pytest.fixture
def isolated_reports(monkeypatch, tmp_path):
    monkeypatch.setattr(perf_script, "workspace_root", lambda: tmp_path / "perftest")
    return tmp_path


def _capacity_source(root: Path, identifier: str, form: str) -> str:
    """Build a local, clearly marked source-framework evidence bundle."""
    evidence = root / "evidence" / form
    result = evidence / "results" / "PS-CAP" / f"{identifier}-{form.upper()}"
    result.mkdir(parents=True)
    marker = f"CAPACITY_SOURCE_{form.upper()}"
    (result / "report.html").write_text(f"<h1>{marker}</h1>", encoding="utf-8")
    (result / "report.json").write_text(
        json.dumps({"schema": "llm-capacity-report/v1", "source": marker}), encoding="utf-8")
    (result / "report.md").write_text(f"# {marker}", encoding="utf-8")
    (result / "panel_19.csv").write_text(
        "scenario_id,run_id,concurrency\nPS-CAP," + identifier + ",4\n", encoding="utf-8")
    return str(evidence)


def test_historical_run_writes_four_consistent_sanitized_views(isolated_reports):
    run = completed_run()
    scenario = {"name": "大模型", "identifier": "PS-001", "config": {"model": "Kimi-K3"}}
    content, media, target, backfilled = perf_report_artifacts.stored_or_backfilled_report(
        run, scenario, "PR-1", "html")
    assert backfilled is True
    assert media == "text/html; charset=utf-8"
    assert b"historical" not in content.lower()
    assert target.is_file()
    assert target.with_name("report.html").is_file()
    document = json.loads(target.with_name("report.json").read_text(encoding="utf-8"))
    panel = document["observations"][0]["panel"]
    assert panel["generation_rate_tok_per_s"] == 5.0
    assert panel["total_tok_per_s"] == 99.0
    assert panel["output_tokens"] == 1000
    assert len(panel) == 19
    assert document["source"]["history_backfill"] is True
    assert document["source"]["sql_evidence_included"] is False
    assert "api_key" not in document["configuration"]
    assert "must-not-leak" not in content.decode()
    for fmt in ("markdown", "json", "csv"):
        content, _, _, _ = perf_report_artifacts.stored_or_backfilled_report(run, scenario, "PR-1", fmt)
        assert b"must-not-leak" not in content
    assert perf_report_artifacts.panel_csv(document).startswith(b"\xef\xbb\xbf")


def test_three_tier_panel_is_one_preserved_cross_tier_table(isolated_reports):
    base = completed_run().metrics
    tiers = []
    for index, concurrency in enumerate((1, 2, 4), 1):
        metrics = {**base, "total_requests": concurrency * 10, "success": concurrency * 10,
                   "failed": 0, "output_tokens_total": concurrency * 100,
                   "total_throughput_tok_s": float(concurrency)}
        tiers.append({"concurrency": concurrency, "identifier": f"PFR-046-S{index}",
                      "status": "completed", "metrics": metrics})
    run = completed_run(category="llm", metrics={"engine": "evalscope", "sweep_tiers": tiers})
    content, _, _, _ = perf_report_artifacts.stored_or_backfilled_report(
        run, {"name": "三档基线", "config": {}}, "PR-1", "html")
    html_text = content.decode()
    assert html_text.count('<table class="metrics">') == 1
    table = html_text.split('<table class="metrics">', 1)[1].split("</table>", 1)[0]
    assert table.count('<th class="tier-heading">并发 1</th>') == 1
    assert table.count('<th class="tier-heading">并发 2</th>') == 1
    assert table.count('<th class="tier-heading">并发 4</th>') == 1
    assert '<col class="metric-label"><col class="metric-value">' in table
    assert table.count('<col class="metric-value">') == 3
    assert ".metrics thead th.tier-heading,.metrics td.numeric{text-align:right" in html_text
    assert f'content="{perf_report_artifacts.REPORT_HTML_RENDERER}"' in html_text
    for expected in ("10", "20", "40"):
        assert f'<td class="numeric">{expected}</td>' in table
    document = json.loads(perf_report_artifacts.build_snapshot_reports(
        run, {"name": "三档基线", "config": {}}, project_identifier="PR-1",
        history_backfill=True)["report.json"])
    assert len(document["observations"]) == 3
    assert [row["panel"]["output_tokens"] for row in document["observations"]] == [100, 200, 400]
    rows = list(csv.DictReader(io.StringIO(perf_report_artifacts.panel_csv(document).decode("utf-8-sig"))))
    assert len(rows) == 3 and list(rows[0])[5:] == list(perf_report_artifacts.PANEL_FIELDS)
    for observation, exported in zip(document["observations"], rows):
        assert [str(observation["panel"][field]) if observation["panel"][field] is not None else ""
                for field in perf_report_artifacts.PANEL_FIELDS] == [exported[field] for field in perf_report_artifacts.PANEL_FIELDS]


def test_missing_output_tokens_remain_instead_of_dividing_none(isolated_reports):
    metrics = {**completed_run().metrics, "output_tokens_total": None,
               "completion_tokens_total": None, "ttft_p95_ms": None}
    document = perf_report_artifacts.report_document(
        completed_run(category="llm", metrics=metrics), {"name": "历史缺少 token", "config": {}},
        project_identifier="PR-1", history_backfill=True)
    panel = document["observations"][0]["panel"]
    assert panel["output_tokens"] is None
    assert panel["generation_rate_tok_per_s"] is None
    assert panel["ttft_p95_ms"] is None
    html_text = perf_report_artifacts.report_html(document, perf_report_artifacts.report_markdown(document))
    assert "<td>None</td>" not in html_text
    assert "缺失字段显示为 -" in html_text


def test_current_snapshot_digest_is_stable_and_does_not_change_provenance(isolated_reports):
    run = completed_run(category="llm")
    directory = perf_report_artifacts.report_dir_for(run, "PR-1")
    original = perf_report_artifacts.write_snapshot_reports(
        run, {"name": "新运行", "config": {}}, project_identifier="PR-1",
        history_backfill=False, directory=directory)
    document = json.loads(original["report.json"])
    assert document["snapshot_sha256"] == perf_report_artifacts.snapshot_sha(document)
    assert document["source"]["history_backfill"] is False
    content, _, _, backfilled = perf_report_artifacts.stored_or_backfilled_report(
        run, {"name": "新运行", "config": {}}, "PR-1", "json")
    assert backfilled is False
    assert json.loads(content) == document
    assert (directory / "report.json").read_bytes() == original["report.json"]


def test_stored_html_alignment_upgrade_preserves_measured_views(isolated_reports):
    run = completed_run(category="llm")
    scenario = {"name": "旧报告对齐", "config": {}}
    directory = perf_report_artifacts.report_dir_for(run, "PR-1")
    original = perf_report_artifacts.write_snapshot_reports(
        run, scenario, project_identifier="PR-1", history_backfill=True, directory=directory,
    )
    original_html = original["report.html"].replace(
        f'content="{perf_report_artifacts.REPORT_HTML_RENDERER}"'.encode(), b'content="legacy-v1"',
    )
    (directory / "report.html").write_bytes(original_html)
    content, _, _, refreshed = perf_report_artifacts.stored_or_backfilled_report(
        run, scenario, "PR-1", "html",
    )
    assert refreshed is True
    assert content.startswith(b"<!doctype html>")
    assert '<th class="tier-heading">并发 4</th>' in content.decode()
    assert ".metrics thead th.tier-heading,.metrics td.numeric{text-align:right" in content.decode()
    for name in ("report.json", "report.md", "panel_19.csv"):
        assert (directory / name).read_bytes() == original[name]
    reused, _, _, refreshed = perf_report_artifacts.stored_or_backfilled_report(
        run, scenario, "PR-1", "html",
    )
    assert reused == content and refreshed is False
    content, _, _, refreshed = perf_report_artifacts.stored_or_backfilled_report(
        run, scenario, "PR-1", "json",
    )
    assert content == original["report.json"] and refreshed is False


def test_new_run_publishers_retain_legacy_html_and_write_standard_views(isolated_reports):
    run = completed_run(category="llm", identifier="PFR-current", metrics={})
    result = perf_report.render_run_report(run, project_identifier="PR-1",
                                           scenario_name="新基线", scenario_identifier="PS-current")
    assert result is not None
    directory = perf_report_artifacts.report_dir_for(run, "PR-1")
    document = json.loads((directory / "report.json").read_text(encoding="utf-8"))
    assert document["source"]["history_backfill"] is False
    assert (directory / "index.html").is_file()
    assert all((directory / name).is_file() for name in (
        "report.html", "report.md", "report.json", "panel_19.csv"))

    parent = completed_run(category="llm", identifier="PFR-parent")
    result = perf_report.render_operation_report(parent, project_identifier="PR-1")
    assert result is not None
    directory = perf_report_artifacts.report_dir_for(parent, "PR-1")
    assert (directory / "report.html").is_file()
    assert (directory / "index.html").is_file()


def test_existing_original_html_is_served_without_overwriting_it(isolated_reports):
    run = completed_run(category="llm")
    original = perf_report_artifacts.report_dir_for(run, "PR-1") / "index.html"
    original.parent.mkdir(parents=True)
    original.write_text("原始图表报告", encoding="utf-8")
    content, _, target, backfilled = perf_report_artifacts.stored_or_backfilled_report(
        run, {"name": "大模型", "config": {}}, "PR-1", "html")
    assert target == original.with_name("report.html") and backfilled is True
    assert "性能测试报告" in content.decode()
    assert original.read_text(encoding="utf-8") == "原始图表报告"
    assert original.with_name("report.html").is_file()
    _, _, reused_target, backfilled = perf_report_artifacts.stored_or_backfilled_report(
        run, {"name": "大模型", "config": {}}, "PR-1", "html")
    assert reused_target == target and backfilled is False


def test_legacy_html_sidecars_stay_beside_their_own_source(isolated_reports):
    run = completed_run(category="llm", metrics={})
    legacy = perf_report.report_file("PR-1", run.identifier).parent
    legacy.mkdir(parents=True)
    original = legacy / "index.html"
    original.write_text("历史域原始图表报告", encoding="utf-8")
    content, _, _, backfilled = perf_report_artifacts.stored_or_backfilled_report(
        run, {"name": "大模型", "config": {}}, "PR-1", "markdown")
    assert backfilled is True
    assert "性能测试报告" in content.decode()
    assert original.read_text(encoding="utf-8") == "历史域原始图表报告"
    for name in ("report.md", "report.json", "report.html", "panel_19.csv"):
        assert (legacy / name).is_file()
    new_domain = perf_report_artifacts.report_dir_for(run, "PR-1")
    assert new_domain != legacy
    assert not (new_domain / "report.md").exists()


def test_capacity_snapshot_cannot_become_observations():
    document = perf_report_artifacts.report_document(
        completed_run(config={"engine": "capacity_framework", "scan": {"api_key": "secret"}}),
        {"name": "容量", "config": {"engine": "capacity_framework"}},
        project_identifier="PR-1", history_backfill=True)
    assert document["observations"] == []


@pytest.mark.asyncio
async def test_completed_record_downloads_utf8_report_name_without_network(isolated_reports, monkeypatch):
    run = completed_run(project_id=uuid4())
    project = SimpleNamespace(id=run.project_id, identifier="PR-1")
    monkeypatch.setattr(perf_tests, "_resolve_project", AsyncMock(return_value=project))
    monkeypatch.setattr(perf_tests, "_get_run", AsyncMock(return_value=run))
    db = SimpleNamespace(get=AsyncMock(return_value=None))
    response = await perf_tests.get_run_report("PR-1", str(run.id), "user", db,
                                                download=True, format="json")
    assert response.status_code == 200
    assert "filename*=UTF-8''" in response.headers["content-disposition"]
    assert "PFR-038.json" in response.headers["content-disposition"]
    assert "must-not-leak" not in response.body.decode()
    document = json.loads(response.body)
    assert document["source"]["history_backfill"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_status", ["running", "pending"])
async def test_unfinished_records_never_create_reports(bad_status, monkeypatch):
    run = completed_run(status=bad_status)
    monkeypatch.setattr(perf_tests, "_resolve_project",
                        AsyncMock(return_value=SimpleNamespace(id=run.project_id, identifier="PR-1")))
    monkeypatch.setattr(perf_tests, "_get_run", AsyncMock(return_value=run))
    with pytest.raises(HTTPException) as error:
        await perf_tests.get_run_report("PR-1", str(run.id), "user",
                                        SimpleNamespace(get=AsyncMock(return_value=None)))
    assert error.value.status_code == 409


@pytest.mark.asyncio
async def test_group_entry_maps_to_persisted_parent_record(isolated_reports, monkeypatch):
    run = completed_run(group_id=str(uuid4()))
    project = SimpleNamespace(id=run.project_id, identifier="PR-1")
    monkeypatch.setattr(perf_tests, "_resolve_project", AsyncMock(return_value=project))

    class Scalars:
        def first(self):
            return run

        def all(self):
            return [run]
    result = SimpleNamespace(scalars=lambda: Scalars())
    db = SimpleNamespace(execute=AsyncMock(return_value=result), get=AsyncMock(return_value=None))
    response = await perf_tests.get_run_report("PR-1", f"group-{run.group_id}", "user", db,
                                                format="markdown")
    assert b"PFR-038" in response.body
    db.execute.assert_awaited_once()


@pytest.mark.asyncio
async def test_capacity_report_requires_framework_source(isolated_reports, monkeypatch):
    run = completed_run(metrics={"scenarios": [{"config": {"engine": "capacity_framework"}}]})
    monkeypatch.setattr(perf_tests, "_resolve_project",
                        AsyncMock(return_value=SimpleNamespace(id=run.project_id, identifier="PR-1")))
    monkeypatch.setattr(perf_tests, "_get_run", AsyncMock(return_value=run))
    monkeypatch.setattr(perf_capacity, "publish_source_report", lambda *_: None)
    with pytest.raises(HTTPException) as error:
        await perf_tests.get_run_report("PR-1", str(run.id), "user",
                                        SimpleNamespace(get=AsyncMock(return_value=None)), format="json")
    assert error.value.status_code == 404


@pytest.mark.asyncio
async def test_report_summary_marks_only_finished_runs_as_backfillable(monkeypatch):
    run = completed_run()
    pending = completed_run(id=uuid4(), identifier="PFR-039", status="pending")

    class Result:
        def scalar_one(self):
            return 0

        def scalars(self):
            return self

        def all(self):
            return [run, pending]

    db = SimpleNamespace(execute=AsyncMock(side_effect=[Result(), Result(), Result()]))
    result = await reports._perf_category_report(db, uuid4(), None, "PR-1", perf_category="llm")
    assert result["run_stats"][0]["has_perf_report"] is True
    assert result["run_stats"][1]["has_perf_report"] is False
    assert result["run_stats"][0]["has_report"] is True
