"""Offline contracts for the explicitly started Windows interactive hosts."""
from types import SimpleNamespace
from unittest.mock import Mock

from scripts import hosted_testlab


def result(code=0, stdout="", stderr=""):
    return SimpleNamespace(returncode=code, stdout=stdout, stderr=stderr)


def test_retain_manual_task_for_real_status_and_stop(monkeypatch):
    calls = []
    registered = False

    def scheduled(*args):
        nonlocal registered
        calls.append(args)
        if args[0] == "/Query":
            return result(stdout='"Status"\n"Running"\n') if registered else result(1)
        if args[0] == "/Create":
            registered = True
        return result()

    monkeypatch.setattr(hosted_testlab, "scheduled", scheduled)
    monkeypatch.setattr(hosted_testlab, "source_command", lambda args: ["python", *args])
    monkeypatch.setattr(hosted_testlab, "host_command", lambda _host: ["stack-child"])
    assert hosted_testlab.start_host("stack") == 0
    assert not any(call[0] == "/Delete" for call in calls)
    created = next(call for call in calls if call[0] == "/Create")
    assert "/SC" in created and "ONCE" in created and "/IT" in created
    assert "run-host" in created[-1] and "--foreground" not in created[-1]
    assert hosted_testlab.task_state("stack")["state"] == "Running"
    assert hosted_testlab.stop_host("stack") == 0
    assert any(call[:2] == ("/End", "/TN") for call in calls)
    assert any(call[:2] == ("/Delete", "/F") for call in calls)
    assert not any(call[:2] == ("/SC", "ONLOGON") for call in calls)


def test_unknown_task_query_does_not_start_or_stop_anything(monkeypatch):
    monkeypatch.setattr(hosted_testlab, "scheduled", Mock(return_value=result(5, stderr="denied")))
    monkeypatch.setattr(hosted_testlab, "host_command", Mock(side_effect=AssertionError("must not execute")))
    assert hosted_testlab.start_host("stack") == 1
    assert hosted_testlab.stop_host("stack") == 1


def test_blocked_scheduler_query_is_safe_and_actionable(monkeypatch):
    monkeypatch.setattr(hosted_testlab, "scheduled", Mock(
        side_effect=PermissionError(5, "denied"),
    ))
    state = hosted_testlab.task_state("stack")
    assert state["query_ok"] is False and state["present"] is None
    assert "PermissionError" in state["error"]
    assert hosted_testlab.start_host("stack") == 1
    assert hosted_testlab.stop_host("stack") == 1


def test_failed_batch_second_stage_rolls_back_previous_host_only(monkeypatch):
    monkeypatch.setattr(hosted_testlab, "time", SimpleNamespace(sleep=lambda _: None))
    monkeypatch.setattr(hosted_testlab, "start_host", lambda host: 0 if host == "stack" else 1)
    stopped = []
    monkeypatch.setattr(hosted_testlab, "stop_host", lambda host: stopped.append(host) or 0)
    assert hosted_testlab.main(["start"]) == 1
    assert stopped == ["stack"]


def test_stopping_stack_does_not_implicitly_stop_daemon(monkeypatch):
    monkeypatch.setattr(hosted_testlab, "task_state", lambda _host: {"query_ok": True, "present": False})
    calls = []
    monkeypatch.setattr(hosted_testlab, "scheduled", lambda *args: calls.append(args) or result())
    assert hosted_testlab.stop_host("stack") == 0
    assert not calls


def test_child_uses_project_temp_without_detaching_or_shell(monkeypatch, tmp_path):
    recorded = {}
    monkeypatch.setattr(hosted_testlab, "TEMP", tmp_path)

    class Process:
        def wait(self):
            return 7

    def spawn(command, **kwargs):
        recorded["command"] = command
        recorded.update(kwargs)
        kwargs["stdout"].write("child invoked once\n")
        kwargs["stdout"].flush()
        return Process()

    monkeypatch.setattr(hosted_testlab, "host_command", lambda _host: ["host", "foreground"])
    monkeypatch.setattr(hosted_testlab.subprocess, "Popen", spawn)
    assert hosted_testlab.run_host("daemon") == 7
    assert recorded["command"] == ["host", "foreground"]
    assert recorded["env"]["BSK_AUTO_START"] == "0"
    assert recorded["env"]["TEMP"] == recorded["env"]["TMP"] == str(tmp_path)
    assert "creationflags" not in recorded and "shell" not in recorded
