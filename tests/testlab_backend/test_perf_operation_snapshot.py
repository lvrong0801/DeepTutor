"""PFR scenario snapshot → real generated scripts; no gateway/SSH/pytest load."""
from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from deeptutor.testlab_backend.services import perf_operation, perf_runner, perf_script


@pytest.mark.asyncio
@pytest.mark.parametrize("category", ["llm", "business"])
async def test_scenario_identifier_adapts_to_real_script_generator(monkeypatch, tmp_path, category):
    monkeypatch.setattr(perf_script, "workspace_root", lambda: tmp_path / "perftest")
    monkeypatch.setattr(perf_operation, "_progress", AsyncMock())
    monkeypatch.setattr(perf_operation.engine, "_start_gpu_monitor_if_configured", AsyncMock())
    monkeypatch.setattr(perf_operation.engine, "_stop_gpu_monitor_and_save", AsyncMock())
    monkeypatch.setattr(perf_operation.engine, "_new_live", lambda *_args: SimpleNamespace(exec_engine="offline"))
    monkeypatch.setattr(perf_operation.engine, "check_thresholds", lambda *_args: [])
    completed = AsyncMock()
    monkeypatch.setattr(perf_operation, "_finalise", completed)
    raw = {"concurrency": 1, "duration_seconds": 60, "api_key": "offline-only"}
    raw.update({"base_url": "http://model.invalid/v1", "model": "Mock", "prompt": "offline"}
               if category == "llm" else {"method": "GET", "url": "http://business.invalid"})
    normalized = perf_runner.normalize_config(category, raw)
    monkeypatch.setattr(perf_operation, "_prepare", AsyncMock(return_value=normalized))

    calls = []
    async def collect_child(*args, **kwargs):
        calls.append((args, kwargs))
        return {"total_requests": 1, "success": 1, "failed": 0}, None
    monkeypatch.setattr(perf_operation.engine, "_collect_child", collect_child)
    run = SimpleNamespace(id=uuid4(), worker_id=None, identifier="PFR-TEST")
    snapshot = {"scenario_id": str(uuid4()), "scenario_identifier": "PS-001",
                "name": "offline-scenario", "category": category, "config": raw, "thresholds": {}}
    await perf_operation.execute_operation(run, SimpleNamespace(id=uuid4(), identifier="PR-1"), [snapshot])

    assert len(calls) == 1
    # args[0] 是执行器本地复合键；单级时没有档位后缀，但仍是合法远端路径名。
    assert calls[0][0][7] == "PFR-TEST-S1"
    script_path = calls[0][0][5]
    raw_script = perf_script.script_abspath(script_path).read_text(encoding="utf-8")
    compile(raw_script, script_path, "exec")
    assert f"{category}/PR-1/PS-001/perf_test.py" == script_path
    assert completed.await_count == 1
    child = completed.await_args.args[2][0]
    assert child["status"] == "completed" and child["metrics"]["total_requests"] == 1


@pytest.mark.asyncio
async def test_remote_worker_uses_safe_child_identifier_without_ssh(monkeypatch):
    from deeptutor.testlab_backend.services import perf_ssh
    delegated = AsyncMock(return_value=({}, None))
    monkeypatch.setattr(perf_ssh, "collect_remote_child", delegated)
    live = SimpleNamespace(exec_engine="offline")
    await perf_runner._collect_child(
        "runtime-uuid:0:0", live, "llm", {"model": "offline"}, {},
        "llm/PR-1/PS-001/perf_test.py", "PR-1", "PFR-040-S1-C1",
        worker=object(), scenario_identifier="PS-001",
    )
    remote_config = perf_ssh.RemoteWorkerConfig("PR-1", "PS-001", delegated.await_args.args[0], "llm")
    assert remote_config.run_identifier == "PFR-040-S1-C1"
    assert delegated.await_args.args[1] is live


@pytest.fixture
def mock_worker_resolution(monkeypatch):
    from deeptutor.testlab_backend.services import perf_workers
    monkeypatch.setattr(perf_workers, "resolve_worker", AsyncMock(return_value=SimpleNamespace(id="mock-worker")))


@pytest.mark.asyncio
async def test_remote_sweep_keeps_all_tiers_after_threshold_failure(monkeypatch, tmp_path, mock_worker_resolution):
    monkeypatch.setattr(perf_script, "workspace_root", lambda: tmp_path / "perftest")
    monkeypatch.setattr(perf_operation, "_progress", AsyncMock())
    monkeypatch.setattr(perf_operation.engine, "_start_gpu_monitor_if_configured", AsyncMock())
    monkeypatch.setattr(perf_operation.engine, "_stop_gpu_monitor_and_save", AsyncMock())
    monkeypatch.setattr(perf_operation.engine, "_new_live", lambda *_args: SimpleNamespace(exec_engine="offline"))
    config = perf_runner.normalize_config("llm", {
        "model": "Mock", "base_url": "http://model.invalid/v1",
        "concurrency": 1, "duration_seconds": 60, "sweep_tiers": [1, 2, 4],
    })
    monkeypatch.setattr(perf_operation, "_prepare", AsyncMock(return_value=config))
    levels = []
    metrics = {"total_requests": 10, "success": 10, "failed": 0}
    async def collect_child(_id, _live, _category, cfg, *_args, **_kwargs):
        levels.append(cfg["concurrency"])
        # 旧协议名为 aborted_by_thresholds，也必须按远端 worker 区分是否中止。
        return {**metrics, "aborted_by_thresholds": ["阈值结果"]}, None
    monkeypatch.setattr(perf_operation.engine, "_collect_child", collect_child)
    monkeypatch.setattr(perf_operation.engine, "check_thresholds", lambda *_args: ["阈值结果"])
    completed = AsyncMock()
    monkeypatch.setattr(perf_operation, "_finalise", completed)
    snapshot = {"scenario_id": str(uuid4()), "scenario_identifier": "PS-001",
                "name": "three-tiers", "category": "llm", "config": {}, "thresholds": {}}
    await perf_operation.execute_operation(
        SimpleNamespace(id=uuid4(), worker_id=uuid4(), identifier="PFR-TEST"),
        SimpleNamespace(id=uuid4(), identifier="PR-1"), [snapshot],
    )
    assert levels == [1, 2, 4]
    child = completed.await_args.args[2][0]
    assert child["metrics"]["tiers_completed"] == 3
    assert [tier["concurrency"] for tier in child["sweep_tiers"]] == [1, 2, 4]
    assert all(tier["status"] == "failed" for tier in child["sweep_tiers"])
    aggregate = perf_operation._tier_counts(child["sweep_tiers"])
    assert aggregate["total_requests"] == 30 and aggregate["success"] == 30


@pytest.mark.asyncio
async def test_no_load_infrastructure_error_stops_later_tiers(monkeypatch, tmp_path, mock_worker_resolution):
    """SSH 预检失败只记一个异常档，不再无负载连续升档。"""
    monkeypatch.setattr(perf_script, "workspace_root", lambda: tmp_path / "perftest")
    monkeypatch.setattr(perf_operation, "_progress", AsyncMock())
    monkeypatch.setattr(perf_operation.engine, "_start_gpu_monitor_if_configured", AsyncMock())
    monkeypatch.setattr(perf_operation.engine, "_stop_gpu_monitor_and_save", AsyncMock())
    monkeypatch.setattr(perf_operation.engine, "_new_live", lambda *_args: SimpleNamespace(exec_engine="offline"))
    monkeypatch.setattr(perf_operation.engine, "check_thresholds", lambda *_args: [])
    monkeypatch.setattr(perf_operation, "_prepare", AsyncMock(return_value={
        "concurrency": 4, "sweep_tiers": [1, 2, 4], "model": "Mock",
        "base_url": "http://model.invalid/v1", "prompt": "offline",
        "api_key": "offline-only", "max_tokens": 16, "duration_seconds": 60, "timeout_seconds": 300,
    }))
    collect = AsyncMock(return_value=(None, "RemoteExecutionError: 远端依赖预检失败(exit=127)"))
    monkeypatch.setattr(perf_operation.engine, "_collect_child", collect)
    finalise = AsyncMock()
    monkeypatch.setattr(perf_operation, "_finalise", finalise)
    run = SimpleNamespace(id=uuid4(), worker_id=uuid4(), identifier="PFR-TEST")
    snapshot = {"scenario_id": str(uuid4()), "scenario_identifier": "PS-001",
                "name": "offline-infra-error", "category": "llm", "config": {}, "thresholds": {}}

    await perf_operation.execute_operation(run, SimpleNamespace(id=uuid4(), identifier="PR-1"), [snapshot])

    assert collect.await_count == 1
    child = finalise.await_args.args[2][0]
    assert child["status"] == "error"
    assert child["metrics"]["tiers_completed"] == 0
    assert len(child["sweep_tiers"]) == 1
    assert child["sweep_tiers"][0]["concurrency"] == 1
    assert "预检失败" in child["error_message"]
