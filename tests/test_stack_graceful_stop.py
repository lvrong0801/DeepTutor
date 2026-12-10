"""停止链契约:后端先优雅关闭(释放宿主租约),其余服务仍然直接强杀。

restart = stop + start,若 stop 直接 taskkill /F,旧 backend 的 API 用例生成
宿主租约最长还能活 90 秒,紧接着的 start 会因为「另有活跃 backend」失败。
"""
from types import SimpleNamespace

import pytest

from scripts import testlab_stack

pytestmark = pytest.mark.skipif(not testlab_stack.IS_WINDOWS, reason="仅 Windows 有 CTRL_BREAK 停止路径")


def _service(key="backend_8200", port=8200):
    return testlab_stack.Service(key=key, name=f"{key} :{port}", port=port, health_path="/health")


def test_backend_stop_sends_ctrl_break_before_force_kill(monkeypatch, capsys):
    calls = []
    alive = iter([True, True, False])

    monkeypatch.setattr(testlab_stack, "pid_matches_service", lambda service, pid: True)
    monkeypatch.setattr(testlab_stack, "pid_alive", lambda pid: next(alive, False))
    monkeypatch.setattr(testlab_stack, "send_ctrl_break", lambda pid: calls.append(("break", pid)) or True)
    monkeypatch.setattr(testlab_stack.subprocess, "run", lambda *a, **k: calls.append(("run", a[0])))

    assert testlab_stack.terminate(_service(), 4321) is True
    assert calls == [("break", 4321)]
    assert "taskkill" not in capsys.readouterr().out


def test_backend_stop_force_kills_when_graceful_window_expires(monkeypatch, capsys):
    calls = []
    killed = {"done": False}

    def fake_run(argv, **kwargs):
        calls.append(argv)
        killed["done"] = True
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(testlab_stack, "GRACEFUL_STOP_SECONDS", 0.0)
    monkeypatch.setattr(testlab_stack, "pid_matches_service", lambda service, pid: True)
    monkeypatch.setattr(testlab_stack, "pid_alive", lambda pid: not killed["done"])
    monkeypatch.setattr(testlab_stack, "send_ctrl_break", lambda pid: True)
    monkeypatch.setattr(testlab_stack.subprocess, "run", fake_run)

    assert testlab_stack.terminate(_service(), 4321) is True
    assert calls and calls[0][:2] == ["taskkill", "/PID"]
    assert "/F" in calls[0]
    assert "转为强制终止" in capsys.readouterr().out


def test_non_backend_service_keeps_force_kill_only(monkeypatch):
    calls = []
    killed = {"done": False}

    def fake_run(argv, **kwargs):
        calls.append(argv)
        killed["done"] = True
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(testlab_stack, "pid_matches_service", lambda service, pid: True)
    monkeypatch.setattr(testlab_stack, "pid_alive", lambda pid: not killed["done"])

    def unexpected_break(pid):
        raise AssertionError("worker 不应走 CTRL_BREAK 优雅关闭")

    monkeypatch.setattr(testlab_stack, "send_ctrl_break", unexpected_break)
    monkeypatch.setattr(testlab_stack.subprocess, "run", fake_run)

    assert testlab_stack.terminate(_service("langgraph_worker_1", 2027), 8765) is True
    assert calls and "/F" in calls[0]


def test_unknown_service_identity_is_refused_without_killing(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(testlab_stack, "pid_matches_service", lambda service, pid: None)
    monkeypatch.setattr(testlab_stack, "send_ctrl_break", lambda pid: calls.append(pid) or True)
    monkeypatch.setattr(testlab_stack.subprocess, "run", lambda *a, **k: calls.append(a[0]))

    assert testlab_stack.terminate(_service(), 999) is False
    assert calls == []
    assert "拒绝停止" in capsys.readouterr().out
