"""Offline project-scoped pressure-host contracts (no real SSH or load traffic)."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from deeptutor.testlab_backend.api.v2 import perf_tests, perf_workers
from deeptutor.testlab_backend.models.infra_target import InfraTarget
from deeptutor.testlab_backend.models.perf_test import PerfRun
from deeptutor.testlab_backend.services import infra_exec, perf_ssh
from deeptutor.testlab_backend.services.perf_workers import (
    public_worker, require_idle_worker, resolve_worker, validate_worker_payload,
)


def payload(**changes):
    data = {"name": "worker-a", "host": "10.99.136.17", "username": "root", "password": "synthetic-password"}
    data.update(changes)
    for key, value in changes.items():
        data[key] = value
    return data


def make_worker():
    worker = InfraTarget(name="worker-a", kind="ssh", host="101.201.72.11", port=22, username="root", password="secret", allow_write=False)
    worker.id, worker.identifier = uuid4(), "IT-1"
    return worker


def test_config_exact_fields_and_no_secret_returned():
    worker = make_worker()
    snapshot = public_worker(worker)
    assert set(snapshot) == {"id", "identifier", "name", "host", "port", "username", "description"}
    assert all(key not in str(snapshot.values()) for key in ("password", "ssh_key", "private"))
    assert "secret" not in str(snapshot)
    for host in ("example.com", "http://127.0.0.1", "10.99.1/x"):
        with pytest.raises(HTTPException):
            validate_worker_payload(**payload(host=host))


@pytest.mark.asyncio
async def test_ssh_test_checks_remote_runtime_not_model(monkeypatch):
    project, worker = SimpleNamespace(id=uuid4()), make_worker()
    monkeypatch.setattr(perf_workers, "_resolve_project", AsyncMock(return_value=project))
    monkeypatch.setattr(perf_workers, "resolve_worker", AsyncMock(return_value=worker))
    probe = AsyncMock(return_value={"success": True, "ready": {"llm": True, "business": False}, "message": "synthetic runtime OK"})
    monkeypatch.setattr(perf_ssh, "test_worker_runtime", probe)
    result = await perf_workers.test_worker("PR-1", worker.id, uuid4(), object())
    assert result["success"] and result["worker"]["host"] == "101.201.72.11"
    probe.assert_awaited_once_with(worker)


@pytest.mark.asyncio
async def test_active_worker_deletion_is_blocked(monkeypatch):
    worker = make_worker()
    result = SimpleNamespace(scalars=lambda: SimpleNamespace(first=lambda: "PFR-1"))
    monkeypatch.setattr(infra_exec, "run_ssh", AsyncMock(side_effect=AssertionError("idle gate never uses SSH")))
    class DB:
        async def execute(self, _query): return result
    with pytest.raises(HTTPException) as error:
        await require_idle_worker(DB(), worker)
    assert error.value.status_code == 409
    assert "PFR-1" in error.value.detail


@pytest.mark.asyncio
async def test_run_selection_is_required_and_bound_to_project(monkeypatch):
    project = SimpleNamespace(id=uuid4())
    scenario = SimpleNamespace(id=uuid4(), category="business", config={}, thresholds={}, identifier="PS-1")
    monkeypatch.setattr(perf_tests, "_resolve_project", AsyncMock(return_value=project))
    monkeypatch.setattr(perf_tests, "_get_scenario", AsyncMock(return_value=scenario))
    with pytest.raises(HTTPException, match="必须选择"):
        await perf_tests.create_run("PR-1", perf_tests.RunCreate(scenario_id=scenario.id), uuid4(), object())

    worker = make_worker()
    class FirstResult:
        def scalar_one(self): return 0
    db = SimpleNamespace(execute=AsyncMock(return_value=FirstResult()))
    monkeypatch.setattr("deeptutor.testlab_backend.services.perf_workers.resolve_worker", AsyncMock(return_value=worker))
    start = AsyncMock(return_value=({"run_id": str(uuid4()), "name": "business"}, None))
    monkeypatch.setattr(perf_tests.perf_runner, "start_runs", start)
    fake_run = PerfRun(project_id=project.id, name="PS-1", category="business", status="running", config={})
    fake_run.identifier = "PFR-1"
    fake_run.id = uuid4()
    monkeypatch.setattr(perf_tests, "_get_run", AsyncMock(return_value=fake_run))
    result = await perf_tests.create_run("PR-1", perf_tests.RunCreate(scenario_id=scenario.id, worker_id=worker.id), uuid4(), db)
    assert isinstance(result["run_id"], str) and len(result["run_id"]) == 36
    assert start.await_args.kwargs["worker"] is worker
