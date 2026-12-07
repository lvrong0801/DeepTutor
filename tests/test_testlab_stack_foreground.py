"""前台跟随器的生命周期契约，不创建真实服务。"""

from pathlib import Path
from types import SimpleNamespace

import pytest

import scripts.testlab_stack as stack


def test_child_exit_does_not_kill_healthy_siblings(monkeypatch, tmp_path: Path):
    services = [
        stack.Service("backend_8200", "backend", 8200, "/health", log_path=tmp_path / "backend.log"),
        stack.Service("web_3782", "web", 3782, "/", log_path=tmp_path / "web.log"),
    ]
    removed = []
    monkeypatch.setattr(stack, "pid_alive", lambda pid: pid == 101)
    monkeypatch.setattr(stack, "terminate", lambda *_: removed.append("terminate"))
    monkeypatch.setattr(stack, "clear_pid", lambda service, expected_pid=None: removed.append((service.key, expected_pid)))
    monkeypatch.setattr(stack.time, "sleep", lambda _: None)

    assert stack.follow(services, [(services[0], 101), (services[1], 202)]) == 1
    assert removed == [("web_3782", 202)]


def test_scoped_web_restart_adopts_only_verified_healthy_pid(monkeypatch, tmp_path: Path):
    backend = stack.Service("backend_8200", "backend", 8200, "/health", log_path=tmp_path / "backend.log")
    web = stack.Service("web_3782", "web", 3782, "/", log_path=tmp_path / "web.log")
    terminated = []
    monkeypatch.setattr(stack, "pid_alive", lambda pid: pid == 101)
    monkeypatch.setattr(stack, "health_ok", lambda service: service is web)
    monkeypatch.setattr(stack, "read_pid", lambda service: 303 if service is web else None)
    monkeypatch.setattr(stack, "read_pid_record", lambda service: {"launch_id": "external-management"} if service is web else {})
    monkeypatch.setattr(stack, "pid_matches_service", lambda service, pid: service is web and pid == 303)
    monkeypatch.setattr(stack, "terminate", lambda *_: terminated.append(True) or True)
    monkeypatch.setattr(stack, "clear_pid", lambda service, expected_pid=None: None)

    def interrupted_sleep(_seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(stack, "pid_matches_service", lambda *_: True)
    monkeypatch.setattr(stack.time, "sleep", interrupted_sleep)

    assert stack.follow([backend, web], [(backend, 101), (web, 202)]) == 0
    assert terminated == [True]


def test_healthy_unverified_replacement_does_not_keep_manager_alive(monkeypatch, tmp_path: Path):
    service = stack.Service("web_3782", "web", 3782, "/", log_path=tmp_path / "web.log")
    removed = []
    monkeypatch.setattr(stack, "pid_alive", lambda _: False)
    monkeypatch.setattr(stack, "health_ok", lambda _: True)
    monkeypatch.setattr(stack, "read_pid", lambda _: 303)
    monkeypatch.setattr(stack, "read_pid_record", lambda _: {"launch_id": "external-management"})
    monkeypatch.setattr(stack, "pid_matches_service", lambda *_: False)
    monkeypatch.setattr(stack, "terminate", lambda *_: removed.append("terminate"))
    monkeypatch.setattr(stack, "clear_pid", lambda service, expected_pid=None: removed.append(expected_pid))

    assert stack.follow([service], [(service, 202)]) == 1
    assert removed == [202]


def test_explicit_interrupt_still_terminates_owned_service(monkeypatch, tmp_path: Path):
    service = stack.Service("backend_8200", "backend", 8200, "/health", log_path=tmp_path / "backend.log")
    checks = 0
    terminated = []

    def alive(_pid):
        nonlocal checks
        checks += 1
        if checks == 2:
            raise KeyboardInterrupt
        return True

    monkeypatch.setattr(stack, "pid_alive", alive)
    monkeypatch.setattr(stack, "pid_matches_service", lambda *_: True)
    monkeypatch.setattr(stack, "terminate", lambda *_: terminated.append(True) or True)
    monkeypatch.setattr(stack.time, "sleep", lambda _: None)

    assert stack.follow([service], [(service, 101)]) == 0
    assert terminated == [True]


def test_external_host_follows_only_verified_new_children(monkeypatch):
    backend = stack.Service("backend_8200", "backend", 8200, "/health")
    web = stack.Service("web_3782", "web", 3782, "/")
    monkeypatch.setattr(stack, "pid_alive", lambda pid: pid == 202)
    monkeypatch.setattr(stack, "pid_matches_service", lambda service, pid: service is web and pid == 202)
    assert stack._active_launch_records([(backend, 101), (web, 202)]) == [(web, 202)]


def test_uncertain_new_pid_is_not_promoted_to_a_managed_host():
    assert stack._active_launch_records([]) == []


def test_foreground_web_build_inherits_diagnostic_output(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(
        stack,
        "source_python_command",
        lambda _root, command: command,
    )
    monkeypatch.setattr(stack, "configure_source_runtime", lambda *_: None)

    def record(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(stack.subprocess, "run", record)
    stack._run_web_build(
        tmp_path, "npm", api_base="http://127.0.0.1:8200",
        auth_enabled=False, dist_dir=".next-build", foreground=True,
    )
    assert calls[0][1]["env"]["DEEPTUTOR_FOREGROUND_LAUNCH"] == "1"
    assert "stdout" not in calls[0][1]
    assert calls[0][1]["check"] is False

    calls.clear()
    stack._run_web_build(
        tmp_path, "npm", api_base="http://127.0.0.1:8200",
        auth_enabled=False, dist_dir=".next-build",
    )
    assert "DEEPTUTOR_FOREGROUND_LAUNCH" not in calls[0][1]["env"]


def test_child_env_separates_dsh_node_from_the_host_path(monkeypatch, tmp_path):
    dsh_node = tmp_path / "node-24.9.0.exe"
    dsh_node.write_text("fixture", encoding="utf-8")
    monkeypatch.delenv("TESTLAB_DSH_NODE_BIN", raising=False)
    monkeypatch.setattr(stack, "IS_WINDOWS", True)
    monkeypatch.setattr(stack, "DSH_NODE_BIN_LOCAL", dsh_node)
    monkeypatch.setattr(stack, "configure_source_runtime", lambda *_: None)

    env = stack.child_env()
    assert env["TESTLAB_DSH_NODE_BIN"] == str(dsh_node)

    monkeypatch.setenv("TESTLAB_DSH_NODE_BIN", "D:/custom-node-24.9.0/node.exe")
    assert stack.child_env()["TESTLAB_DSH_NODE_BIN"] == "D:/custom-node-24.9.0/node.exe"
