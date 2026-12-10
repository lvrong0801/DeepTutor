"""Offline branch contracts for the BrowserSkill daemon ensure step in the stack.

The ensure step must never block or fail the application stack, never start a
daemon from a restricted host (WorkBuddy sandbox Job), and only go through the
explicit interactive-host registration on a clean desktop tree.
"""
from types import SimpleNamespace

import pytest

from scripts import testlab_stack


def _no_spawn(calls):
    def fake_run(*args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    return fake_run


def test_scoped_start_never_touches_daemon(monkeypatch):
    probed = []
    monkeypatch.setattr(testlab_stack, "_bsk_daemon_alive", lambda: probed.append(1) or True)
    assert testlab_stack.ensure_bsk_daemon_best_effort(full_stack=False) is False
    assert probed == []


def test_running_daemon_is_reused_without_hosted_registration(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(testlab_stack, "_bsk_daemon_alive", lambda: True)
    monkeypatch.setattr(testlab_stack.subprocess, "run", _no_spawn(calls))
    assert testlab_stack.ensure_bsk_daemon_best_effort(full_stack=True) is True
    assert calls == []
    assert "已在运行" in capsys.readouterr().out


def test_undecidable_status_never_starts_anything(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(testlab_stack, "_bsk_daemon_alive", lambda: None)
    monkeypatch.setattr(testlab_stack.subprocess, "run", _no_spawn(calls))
    assert testlab_stack.ensure_bsk_daemon_best_effort(full_stack=True) is False
    assert calls == []
    out = capsys.readouterr().out
    assert "不自动启动或停止浏览器服务" in out
    assert testlab_stack.BSK_DAEMON_GUIDANCE in out


@pytest.mark.parametrize("restricted", [True, None])
def test_restricted_or_unknown_host_only_guides(monkeypatch, capsys, restricted):
    calls = []
    monkeypatch.setattr(testlab_stack, "_bsk_daemon_alive", lambda: False)
    monkeypatch.setattr(testlab_stack, "_workbuddy_sandbox_ancestor", lambda: restricted)
    monkeypatch.setattr(testlab_stack.subprocess, "run", _no_spawn(calls))
    assert testlab_stack.ensure_bsk_daemon_best_effort(full_stack=True) is False
    assert calls == []
    out = capsys.readouterr().out
    assert "本启动器不代拉" in out
    assert testlab_stack.BSK_DAEMON_GUIDANCE in out


def test_desktop_host_registers_daemon_and_confirms(monkeypatch, capsys):
    calls = []
    confirmations = iter([None, True])
    monkeypatch.setattr(testlab_stack, "_workbuddy_sandbox_ancestor", lambda: False)
    monkeypatch.setattr(
        testlab_stack, "_bsk_daemon_alive",
        lambda: next(confirmations) if calls else False,
    )
    monkeypatch.setattr(testlab_stack.subprocess, "run", _no_spawn(calls))
    monkeypatch.setattr(testlab_stack.time, "sleep", lambda _seconds: None)
    assert testlab_stack.ensure_bsk_daemon_best_effort(full_stack=True) is True
    assert len(calls) == 1
    command = calls[0][0][0]
    assert any("hosted_testlab.py" in part for part in command)
    assert command[-2:] == ["start", "daemon"]
    out = capsys.readouterr().out
    assert "ON_DEMAND" in out and "已由交互宿主拉起并就绪" in out


def test_hosted_registration_failure_is_advisory(monkeypatch, capsys):
    def failing_run(*args, **kwargs):
        return SimpleNamespace(returncode=1, stdout="denied", stderr="")

    monkeypatch.setattr(testlab_stack, "_workbuddy_sandbox_ancestor", lambda: False)
    monkeypatch.setattr(testlab_stack, "_bsk_daemon_alive", lambda: False)
    monkeypatch.setattr(testlab_stack.subprocess, "run", failing_run)
    assert testlab_stack.ensure_bsk_daemon_best_effort(full_stack=True) is False
    out = capsys.readouterr().out
    assert "rc=1" in out and "应用栈启动不受影响" in out


def test_hosted_registration_oserror_is_advisory(monkeypatch, capsys):
    def raising_run(*args, **kwargs):
        raise OSError("spawn failed")

    monkeypatch.setattr(testlab_stack, "_workbuddy_sandbox_ancestor", lambda: False)
    monkeypatch.setattr(testlab_stack, "_bsk_daemon_alive", lambda: False)
    monkeypatch.setattr(testlab_stack.subprocess, "run", raising_run)
    assert testlab_stack.ensure_bsk_daemon_best_effort(full_stack=True) is False
    assert "宿主注册未完成" in capsys.readouterr().out


def test_registered_daemon_still_unconfirmed_stays_advisory(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(testlab_stack, "_workbuddy_sandbox_ancestor", lambda: False)
    monkeypatch.setattr(testlab_stack, "_bsk_daemon_alive", lambda: False if not calls else None)
    monkeypatch.setattr(testlab_stack.subprocess, "run", _no_spawn(calls))
    monkeypatch.setattr(testlab_stack.time, "sleep", lambda _seconds: None)
    assert testlab_stack.ensure_bsk_daemon_best_effort(full_stack=True) is False
    assert "30 秒内未确认就绪" in capsys.readouterr().out


def test_sandbox_ancestor_detection_branches(monkeypatch):
    import sys

    class Node:
        def __init__(self, name, parent=None, error=None):
            self._name, self._parent, self._error = name, parent, error

        def name(self):
            return self._name

        def parent(self):
            if self._error is not None:
                raise self._error
            return self._parent

    sandboxed = SimpleNamespace(Process=lambda: Node("", Node("bash.exe", Node("sandbox-cli.exe"))))
    monkeypatch.setitem(sys.modules, "psutil", sandboxed)
    assert testlab_stack._workbuddy_sandbox_ancestor() is True

    clean = SimpleNamespace(Process=lambda: Node("", Node("powershell.exe", None)))
    monkeypatch.setitem(sys.modules, "psutil", clean)
    assert testlab_stack._workbuddy_sandbox_ancestor() is False

    denied = SimpleNamespace(Process=lambda: Node("", None, error=PermissionError("denied")))
    monkeypatch.setitem(sys.modules, "psutil", denied)
    assert testlab_stack._workbuddy_sandbox_ancestor() is None
