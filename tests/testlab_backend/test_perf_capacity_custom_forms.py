"""双形态、自定义负载和阶梯计划；仅构造计划，不发网络请求。"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from deeptutor.testlab_backend.services import perf_capacity, perf_capacity_remote


def _config(forms=None):
    cfg = perf_capacity.default_config()
    cfg.update(model="Mock-Only", base_url="http://model.invalid/v1", api_key="offline",
               expected_hostname="mock-host", forms=["dataset"] if forms is None else forms)
    cfg["scan"].update(start_concurrency=1, discard_s=240, measure_s=3600)
    cfg["scan_description"] = "从1并发开始，1、2、4、8、16、32、64、128以后步进32，直到544"
    cfg["workloads"]["dataset"] = {"input_tokens": 2048, "output_tokens": 512}
    return cfg


def test_two_dropdowns_default_io_custom_windows_and_reviewed_tiers(tmp_path):
    parsed = perf_capacity.parse_schedule(_config()["scan_description"], 1, 32, 544)
    expected = [1, 2, 4, 8, 16, 32, 64, 128]
    assert parsed["explicit_tiers"] == expected + list(range(160, 545, 32))
    import sys
    sys.path.insert(0, str(__import__("deeptutor").testlab_backend.services.perf_domains.workspace_root_for_domain("llm") / "capacity_framework"))
    from capacity_kit.contracts import build_plan, validate_plan
    from capacity_kit.runners import dataset_prompt
    cfg = _config(forms=["dataset", "agent"])
    payload = perf_capacity.source_config(cfg, "PS-999", "PFR-999-DATASET", "dataset")
    assert payload["form"] == "dataset" and payload["workload"]["input_tokens"] == 2048
    assert payload["workload"]["output_tokens"] == 512
    assert payload["scan"]["discard_s"] == 240 and payload["scan"]["measure_s"] == 3600
    assert payload["scan"]["tier_mode"] == "custom"
    assert payload["scan"]["explicit_tiers"][-1] == 544
    plan = build_plan(payload, tmp_path / "PS-999" / "PFR-999-DATASET")
    validate_plan(plan)
    assert len(dataset_prompt(plan, "offline-task")) == 2750
    assert len(dataset_prompt({**plan, "workload": {**plan["workload"], "input_tokens": 8192}}, "offline-task")) == 11000
    agent = perf_capacity.source_config(cfg, "PS-999", "PFR-999-AGENT", "agent")
    assert agent["form"] == "agent" and agent["workload"]["turns"] == 5


def test_nonexact_tiers_and_zero_forms_are_rejected_before_deployment():
    cfg = _config()
    cfg["scan_description"] = "1、2、4、7以后步进18，直到100"
    with pytest.raises(ValueError, match="不能精确到达"):
        perf_capacity.parse_schedule(cfg["scan_description"], 1, 32, 100)
    with pytest.raises(ValueError, match="至少选择"):
        perf_capacity.normalize(_config(forms=[]))
    with pytest.raises(ValueError, match="未启用"):
        perf_capacity.source_config(_config(), "PS-999", "PFR-999", "agent")


@pytest.mark.asyncio
async def test_two_forms_are_sequential_with_distinct_owned_child_ids(monkeypatch):
    calls = []
    async def child(run_id, live, worker, cfg, project, scenario, form):
        calls.append((run_id, form))
        return {"form": form, "total_requests": 2, "success": 2, "failed": 0,
                "rps": form == "dataset" and 2 or 1, "capacity_tiers": []}, None
    monkeypatch.setattr(perf_capacity_remote, "_collect_form_child", child)
    metrics, error = await perf_capacity_remote.collect_capacity_child(
        "PFR-001-S1", SimpleNamespace(cancel_event=asyncio.Event()), SimpleNamespace(),
        _config(["dataset", "agent"]), "PR-1", "PS-001")
    assert error is None and metrics["forms"] == ["dataset", "agent"]
    assert metrics["total_requests"] == 4 and metrics["capacity_limit_proven"] is False
    assert calls == [("PFR-001-S1-DATASET", "dataset"), ("PFR-001-S1-AGENT", "agent")]


@pytest.mark.asyncio
async def test_execution_failure_never_starts_second_form_or_fakes_partial_success(monkeypatch):
    calls = []
    async def child(run_id, live, worker, cfg, project, scenario, form):
        calls.append(form)
        return None, "evidence held"
    monkeypatch.setattr(perf_capacity_remote, "_collect_form_child", child)
    metrics, error = await perf_capacity_remote.collect_capacity_child(
        "PFR-001-S1", SimpleNamespace(cancel_event=asyncio.Event()), SimpleNamespace(),
        _config(["dataset", "agent"]), "PR-1", "PS-001")
    assert calls == ["dataset"] and metrics is None and "evidence held" in error
