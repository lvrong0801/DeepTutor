"""Bounded run evidence, explicit cancellation and API lifecycle guards."""
import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from deeptutor.testlab_backend.api.v2 import bsk_daemon
from scripts import accept_browser_worker, testlab_acceptance


def write_evidence(tmp_path, payload):
    path = tmp_path / "data" / "runtime-acceptance"
    path.mkdir(parents=True)
    (path / "latest.json").write_text(json.dumps(payload), encoding="utf-8")


def test_stale_running_evidence_cannot_remain_permanently_running(tmp_path, monkeypatch):
    started = (datetime.now(timezone.utc) - timedelta(seconds=500)).isoformat()
    write_evidence(tmp_path, {
        "schema_version": "testlab-runtime-acceptance/v1", "status": "running", "started_at": started,
    })
    monkeypatch.setattr(bsk_daemon, "_REPO_ROOT", tmp_path)
    evidence = bsk_daemon.read_runtime_acceptance()
    assert evidence.status == "failed" and evidence.failure_stage == "incomplete_execution"


def test_recent_running_evidence_does_not_require_process_control(tmp_path, monkeypatch):
    write_evidence(tmp_path, {
        "schema_version": "testlab-runtime-acceptance/v1", "status": "running",
        "started_at": datetime.now(timezone.utc).isoformat(), "run_id": "current",
    })
    monkeypatch.setattr(bsk_daemon, "_REPO_ROOT", tmp_path)
    assert bsk_daemon.read_runtime_acceptance().status == "running"


def test_assertion_evidence_keeps_first_cause_not_entire_run_dumps():
    safe = {"reason": "browser tool returned error", "errors": [{"status": "error"}],
            "tool_events": [{"result_preview": "sensitive-looking full stream"}]}
    outline = testlab_acceptance.error_outline(AssertionError(safe))
    assert outline["reason"] == "browser tool returned error"
    assert "tool_events" not in outline


def test_browser_failure_summary_includes_underlying_tool_error():
    error = {
        "reason": "no completed health-page observation",
        "errors": [{
            "tool_name": "mcp__browserskill__bsk_session",
            "status": "error",
            "result": "Chrome 未按本次工具调用启动: original failure",
        }],
    }
    outline = testlab_acceptance.error_outline(AssertionError(error))
    message = testlab_acceptance.acceptance_error_message(outline, AssertionError(error))
    assert outline == error
    assert "mcp__browserskill__bsk_session" in message
    assert "Chrome 未按本次工具调用启动: original failure" in message
    assert "no completed health-page observation" in message


def test_worker_failure_diagnostics_are_forwarded_to_summary(tmp_path, monkeypatch):
    evidence = []
    monkeypatch.setattr(testlab_acceptance, "health_checks", lambda: {})
    monkeypatch.setattr(testlab_acceptance, "persist", lambda payload: evidence.append(dict(payload)))
    monkeypatch.setattr(testlab_acceptance.sys, "argv", [
        "testlab_acceptance.py", "--evidence-file", "data/runtime-acceptance/isolated.json",
    ])
    monkeypatch.setattr(testlab_acceptance, "ROOT", tmp_path)
    monkeypatch.setattr(accept_browser_worker, "ROOT", tmp_path)

    def allocate_run(path, request, timeout=300):
        del request, timeout
        if path == "/threads":
            return {"thread_id": "isolated-thread"}
        if path == "/threads/isolated-thread/runs":
            return {"run_id": "isolated-run"}
        raise AssertionError(f"unexpected worker request: {path}")

    def no_network(*_args, **_kwargs):
        raise AssertionError("summary worker must use the isolated transport")

    monkeypatch.setattr(accept_browser_worker.urllib.request, "build_opener", no_network)

    def failed_worker(_mode):
        accept_browser_worker.post("/threads", {})
        accept_browser_worker.post("/threads/isolated-thread/runs", {})
        accept_browser_worker.persist_acceptance({
            "thread_id": "isolated-thread", "run_id": "isolated-run",
            "execution_id": "isolated-execution",
            "observation_stage_error": True,
            "evidence_collection_failure": "RuntimeError: capture absent",
            "browser_contract_failure": "no completed health-page observation",
            "acceptance_assertion_failure": "empty final answer",
            "observer_errors": ["isolated observer failure"],
            "evidence_collection": ["run_identity"],
        }, "dual", [])
        raise RuntimeError("preserve original evidence collector error")

    monkeypatch.setattr(testlab_acceptance.accept_browser_worker, "post", allocate_run)
    monkeypatch.setattr(testlab_acceptance.accept_browser_worker, "run", failed_worker)
    assert testlab_acceptance.main() == 1
    result = evidence[-1]
    assert result["status"] == "failed"
    assert result["thread_id"] == "isolated-thread"
    assert result["run_id"] == "isolated-run"
    assert result["failure_stage"] == "worker_execution"
    assert result["observation_stage_error"] is True
    assert result["evidence_collection_failure"] == "RuntimeError: capture absent"
    assert result["browser_contract_failure"] == "no completed health-page observation"
    assert result["acceptance_assertion_failure"] == "empty final answer"
    assert result["observer_errors"] == ["isolated observer failure"]
    assert result["error"] == "RuntimeError: preserve original evidence collector error"


def test_direct_acceptance_bootstraps_project_interpreter_before_worker_import(monkeypatch):
    import subprocess

    monkeypatch.delenv("DEEPTUTOR_TESTLAB_ACCEPTANCE_READY", raising=False)
    monkeypatch.setattr(testlab_acceptance.sys, "argv", [
        "testlab_acceptance.py", "--evidence-file", "data/runtime-acceptance/isolated.json",
    ])

    def project_command(project_root, arguments):
        assert isinstance(arguments, list)
        return ["project-python", *arguments]

    monkeypatch.setattr(
        "deeptutor.runtime.source_python.source_python_command", project_command,
    )
    executed = []

    def invoke(command, **kwargs):
        executed.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(testlab_acceptance.subprocess, "run", invoke)
    with pytest.raises(SystemExit) as result:
        testlab_acceptance._reexec_in_project_runtime()
    assert result.value.code == 0
    command, options = executed[0]
    assert command[0] == "project-python"
    assert command[-2:] == [
        "--evidence-file", "data/runtime-acceptance/isolated.json",
    ]
    assert options["env"]["DEEPTUTOR_TESTLAB_ACCEPTANCE_READY"] == "1"
    assert options["check"] is False


def test_reexecuted_acceptance_does_not_restart_or_run_worker(monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_TESTLAB_ACCEPTANCE_READY", "1")
    monkeypatch.setattr(testlab_acceptance.subprocess, "run", Mock(
        side_effect=AssertionError("must not reexecute repeatedly"),
    ))
    assert testlab_acceptance._reexec_in_project_runtime() is None


def test_default_acceptance_command_targets_supported_dual_mode(monkeypatch):
    command = bsk_daemon._acceptance_command()
    assert command[-1].endswith("scripts/testlab_acceptance.py") or command[-1].endswith(
        "scripts\\testlab_acceptance.py"
    )
    assert "browserskill" not in command
    modes = []
    evidence = []
    monkeypatch.setattr(testlab_acceptance.sys, "argv", ["testlab_acceptance.py"])
    monkeypatch.setattr(testlab_acceptance, "health_checks", lambda: {"isolated": True})
    monkeypatch.setattr(testlab_acceptance, "persist", lambda payload: evidence.append(dict(payload)))
    monkeypatch.setattr(testlab_acceptance.accept_browser_worker, "run", modes.append)

    def unexpected_network(*_args, **_kwargs):
        raise AssertionError("the default-mode test must not allocate a real worker run")

    monkeypatch.setattr(testlab_acceptance.accept_browser_worker, "post", unexpected_network)
    assert testlab_acceptance.main() == 0
    assert modes == ["dual"]
    assert evidence[-1]["status"] == "passed"
    assert evidence[-1]["health"] == {"isolated": True}


def test_explicit_acceptance_evidence_does_not_replace_original_failure(tmp_path, monkeypatch):
    original = tmp_path / "data" / "runtime-acceptance" / "latest.json"
    original.parent.mkdir(parents=True)
    original.write_text('{"status":"failed","reason":"original"}', encoding="utf-8")
    monkeypatch.setattr(testlab_acceptance, "ROOT", tmp_path)
    monkeypatch.setattr(testlab_acceptance, "health_checks", lambda: {"isolated": True})
    monkeypatch.setattr(testlab_acceptance.accept_browser_worker, "run", lambda _mode: None)
    monkeypatch.setattr(testlab_acceptance, "cancel_current_run", lambda _payload: {})
    monkeypatch.setattr(
        testlab_acceptance.sys, "argv",
        ["testlab_acceptance.py", "--evidence-file",
         "data/runtime-acceptance/new-run.json"],
    )
    assert testlab_acceptance.main() == 0
    evidence_file = tmp_path / "data" / "runtime-acceptance" / "new-run.json"
    assert testlab_acceptance.EVIDENCE == evidence_file
    assert json.loads(evidence_file.read_text(encoding="utf-8"))["status"] == "passed"
    assert original.read_text(encoding="utf-8") == '{"status":"failed","reason":"original"}'


def test_outside_acceptance_evidence_is_rejected_before_worker_run(monkeypatch):
    runs = []
    monkeypatch.setattr(testlab_acceptance, "health_checks", lambda: runs.append("health"))
    monkeypatch.setattr(testlab_acceptance.accept_browser_worker, "run", runs.append)
    monkeypatch.setattr(testlab_acceptance.sys, "argv", [
        "testlab_acceptance.py", "--evidence-file", "../outside.json",
    ])
    with pytest.raises(SystemExit) as error:
        testlab_acceptance.main()
    assert error.value.code == 2
    assert runs == []


def test_timeout_attempts_exactly_the_allocated_run(monkeypatch):
    cancel = Mock(return_value={"requested": True, "status": "interrupted"})
    monkeypatch.setattr(accept_browser_worker, "cancel_run", cancel)
    result = testlab_acceptance.cancel_current_run({"thread_id": "thread", "run_id": "run"})
    assert result["status"] == "interrupted"
    cancel.assert_called_once_with("thread", "run")


def test_cancel_reports_transport_failure_without_inventing_terminal_state(monkeypatch):
    class Denied:
        def open(self, *_args, **_kwargs):
            raise OSError("denied")

    monkeypatch.setattr(accept_browser_worker.urllib.request, "build_opener", lambda *_args: Denied())
    result = accept_browser_worker.cancel_run("thread", "run")
    assert result["requested"] is True and result["status"] == "not_confirmed"


def test_timeout_wrapup_uses_current_run_ids_even_when_cancellation_fails(monkeypatch):
    evidence = []
    monkeypatch.setattr(testlab_acceptance, "health_checks", lambda: {})
    monkeypatch.setattr(testlab_acceptance, "persist", lambda payload: evidence.append(dict(payload)))
    monkeypatch.setattr(testlab_acceptance.accept_browser_worker, "run", lambda _mode: (_ for _ in ()).throw(TimeoutError("timed out")))
    monkeypatch.setattr(testlab_acceptance, "cancel_current_run", lambda payload: {
        "requested": True, "status": "not_confirmed",
    })
    monkeypatch.setattr(testlab_acceptance.sys, "argv", [
        "testlab_acceptance.py", "--evidence-file", "data/runtime-acceptance/isolated-timeout.json",
    ])
    assert testlab_acceptance.main() == 1
    assert evidence[-1]["status"] == "failed"
    assert evidence[-1]["cancellation"] == {
        "requested": True, "status": "not_confirmed", "thread_id": "", "run_id": "",
    }
    assert evidence[-1]["failure_stage"] == "thread_or_run_creation"


@pytest.mark.asyncio
async def test_unready_daemon_creates_no_acceptance_process(monkeypatch):
    monkeypatch.setattr(bsk_daemon, "_acceptance_process_lock", lambda: object())
    monkeypatch.setattr(bsk_daemon, "_release_acceptance_process_lock", lambda _lock: None)
    monkeypatch.setattr(bsk_daemon, "read_browserskill_status", AsyncMock(
        return_value=SimpleNamespace(ready=False),
    ))
    create = AsyncMock()
    monkeypatch.setattr(bsk_daemon.asyncio, "create_subprocess_exec", create)
    with pytest.raises(HTTPException) as error:
        await bsk_daemon.run_runtime_acceptance(None)
    assert error.value.status_code == 409
    create.assert_not_awaited()


@pytest.mark.asyncio
async def test_second_backend_process_cannot_start_a_second_acceptance(monkeypatch):
    monkeypatch.setattr(bsk_daemon, "_acceptance_process_lock", lambda: None)
    status = AsyncMock()
    monkeypatch.setattr(bsk_daemon, "read_browserskill_status", status)
    with pytest.raises(HTTPException) as error:
        await bsk_daemon.run_runtime_acceptance(None)
    assert error.value.status_code == 409
    status.assert_not_awaited()


@pytest.mark.asyncio
async def test_acceptance_process_timeout_is_reaped_and_lock_released(monkeypatch):
    lock = object()
    released = []
    monkeypatch.setattr(bsk_daemon, "_acceptance_process_lock", lambda: lock)
    monkeypatch.setattr(bsk_daemon, "_release_acceptance_process_lock", lambda handle: released.append(handle))
    monkeypatch.setattr(bsk_daemon, "read_browserskill_status", AsyncMock(
        return_value=SimpleNamespace(ready=True),
    ))
    process = SimpleNamespace(communicate=AsyncMock(), returncode=None)
    terminate = Mock()
    process.terminate = terminate
    process.kill = Mock(side_effect=lambda: setattr(process, "returncode", -9))
    process.wait = AsyncMock()
    calls = []

    async def wait_for(awaitable, timeout):
        if hasattr(awaitable, "close"):
            awaitable.close()
        calls.append(timeout)
        raise TimeoutError

    monkeypatch.setattr(bsk_daemon.asyncio, "wait_for", wait_for)
    monkeypatch.setattr(bsk_daemon.asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    with pytest.raises(HTTPException) as error:
        await bsk_daemon.run_runtime_acceptance(None)
    assert error.value.status_code == 504
    assert calls == [390, 5]
    terminate.assert_called_once()
    process.kill.assert_called_once()
    process.wait.assert_awaited_once()
    assert released == [lock]
    assert not bsk_daemon._ACCEPTANCE_LOCK.locked()
