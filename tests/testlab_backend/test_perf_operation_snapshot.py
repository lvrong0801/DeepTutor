"""PFR scenario snapshot → real generated scripts; no gateway/SSH/pytest load."""
from __future__ import annotations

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
    script_path = calls[0][0][5]
    raw_script = perf_script.script_abspath(script_path).read_text(encoding="utf-8")
    compile(raw_script, script_path, "exec")
    assert f"{category}/PR-1/PS-001/perf_test.py" == script_path
    assert completed.await_count == 1
    child = completed.await_args.args[2][0]
    assert child["status"] == "completed" and child["metrics"]["total_requests"] == 1
