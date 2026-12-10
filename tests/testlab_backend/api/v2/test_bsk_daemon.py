import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from deeptutor.testlab_backend.api.v2 import bsk_daemon


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "returncode", "ready", "version_skew"),
    [
        ({"browsers": [{"instance_id": "daily", "unresponsive": False}]}, 0, True, False),
        ({"browsers": [{"instance_id": "daily", "unresponsive": False, "version_skew": True}]}, 0, True, True),
        ({"browsers": [{"instance_id": "daily", "unresponsive": True}]}, 0, False, False),
        ({"browsers": []}, 0, False, False),
        ({"browsers": [{"instance_id": "daily", "unresponsive": False}]}, 1, False, False),
    ],
)
async def test_status_requires_real_extension_not_only_listening_port(
    payload, returncode, ready, version_skew,
):
    completed = SimpleNamespace(
        returncode=returncode, stdout=json.dumps(payload), stderr="",
    )
    with patch.object(bsk_daemon, "_daemon_listening", return_value=bsk_daemon.DaemonListeningResult(pid=1234)), patch.object(
        bsk_daemon, "asyncio"
    ) as event_loop:
        event_loop.to_thread = AsyncMock(return_value=completed)
        status = await bsk_daemon.daemon_status(None)
    assert status.alive is True
    assert status.ready is ready
    assert bool(status.browsers and status.browsers[0].version_skew) is version_skew
    event_loop.to_thread.assert_awaited_once_with(bsk_daemon._run_daemon_script, "status", ["--json"])
    if ready:
        with patch.object(bsk_daemon, "read_browserskill_status", return_value=status):
            assert (await bsk_daemon.require_browserskill_ready()) is status


@pytest.mark.asyncio
async def test_unavailable_daemon_blocks_headful_request_without_starting_it():
    with patch.object(bsk_daemon, "_daemon_listening", return_value=bsk_daemon.DaemonListeningResult()):
        status = await bsk_daemon.read_browserskill_status()
        with pytest.raises(HTTPException) as error:
            await bsk_daemon.require_browserskill_ready()
    assert status.alive is False and not status.ready
    assert status.status_error == "" and "未运行" in status.message
    assert error.value.status_code == 503


@pytest.mark.asyncio
async def test_listener_probe_failure_uses_real_status_before_deciding_availability():
    with patch.object(
        bsk_daemon, "_daemon_listening",
        return_value=bsk_daemon.DaemonListeningResult(error="PowerShell 监听探测不可用"),
    ), patch.object(bsk_daemon, "_run_daemon_script", return_value=_completed({
        "pid": 27240,
        "browsers": [{"instance_id": "daily", "unresponsive": False}],
    })):
        status = await bsk_daemon.read_browserskill_status()

    assert status.alive and status.ready
    assert status.status_error == ""
    assert status.browsers[0].instance_id == "daily"
    assert "52800 listen" not in status.stdout
    assert "bsk status confirmed" in status.stdout


@pytest.mark.asyncio
async def test_probe_and_status_failures_preserve_unknown_not_stopped():
    with patch.object(
        bsk_daemon, "_daemon_listening",
        return_value=bsk_daemon.DaemonListeningResult(error="PowerShell 监听探测不可用"),
    ), patch.object(bsk_daemon, "_run_daemon_script", side_effect=HTTPException(
        504, "status 超过 45s 未返回",
    )):
        status = await bsk_daemon.read_browserskill_status()

    assert status.alive is None and not status.ready
    assert "PowerShell 监听探测不可用" in status.status_error
    assert "status 超过 45s 未返回" in status.message
    assert "未运行" not in status.message


def _completed(payload, returncode=0, stderr=""):
    """Arguments default to a status command; mutating actions must declare them."""
    return SimpleNamespace(
        args=["status"], returncode=returncode,
        stdout=json.dumps(payload), stderr=stderr,
    )


@pytest.mark.asyncio
async def test_explicit_missing_daemon_is_down_even_when_listener_probe_fails():
    missing = _completed({
        "status_error": {"returncode": 2, "message": "ensure daemon is running: automatic daemon startup is disabled"},
    }, 2)
    with patch.object(
        bsk_daemon, "_daemon_listening",
        return_value=bsk_daemon.DaemonListeningResult(error="PowerShell 监听探测不可用"),
    ), patch.object(bsk_daemon, "_run_daemon_script", return_value=missing):
        status = await bsk_daemon.read_browserskill_status()

    assert status.alive is False and not status.ready
    assert "未运行" in status.message
    assert "ensure daemon is running" in status.status_error
    assert "PowerShell 监听探测不可用" in status.status_error
    assert status.stdout.startswith("daemon: DOWN")
    assert "52800 listen" not in status.stdout and "UP" not in status.stdout


@pytest.mark.asyncio
async def test_confirmed_listener_and_missing_status_are_unknown_not_down():
    missing = _completed({
        "status_error": {"returncode": 2, "message": "ensure daemon is running"},
    }, 2)
    with patch.object(
        bsk_daemon, "_daemon_listening", return_value=bsk_daemon.DaemonListeningResult(pid=40060),
    ), patch.object(bsk_daemon, "_run_daemon_script", return_value=missing):
        status = await bsk_daemon.read_browserskill_status()

    assert status.alive is None and not status.ready
    assert "状态不一致" in status.message
    assert status.stdout.startswith("daemon: UNKNOWN pid=40060")
    assert "52800 已监听" in status.stdout and "UP" not in status.stdout


@pytest.mark.asyncio
async def test_pipe_access_denied_with_confirmed_listener_is_not_daemon_down():
    """bsk wraps ACL failures in 'ensure daemon is running'; that is not a DOWN verdict."""
    denied = _completed({
        "status_error": {
            "returncode": 2,
            "message": (
                "ensure daemon is running: connect to existing daemon: connect IPC named pipe "
                "\\\\.\\pipe\\bsk-daemon-3f789ab35f48e73b: access denied. "
                "The current account or access token lacks permission to open the daemon's pipe. (os error 5)"
            ),
        },
    }, 2)
    with patch.object(
        bsk_daemon, "_daemon_listening", return_value=bsk_daemon.DaemonListeningResult(pid=9584),
    ), patch.object(bsk_daemon, "_run_daemon_script", return_value=denied):
        status = await bsk_daemon.read_browserskill_status()

    assert status.alive and not status.ready and not status.browsers
    assert "状态不一致" not in status.message and "未运行" not in status.message
    assert "状态读取失败" in status.message and "access denied" in status.status_error
    assert status.stdout.startswith("daemon: UP pid=9584")
    assert "52800 listen" in status.stdout


@pytest.mark.asyncio
async def test_unconfirmed_listener_and_unreadable_status_remain_unknown():
    denied = _completed({
        "status_error": {"returncode": 2, "message": "IPC named pipe: access denied (os error 5)"},
    }, 2)
    with patch.object(
        bsk_daemon, "_daemon_listening",
        return_value=bsk_daemon.DaemonListeningResult(error="PowerShell 监听探测不可用"),
    ), patch.object(bsk_daemon, "_run_daemon_script", return_value=denied):
        status = await bsk_daemon.read_browserskill_status()

    assert status.alive is None and not status.ready
    assert "无法确认" in status.message and "已运行，但状态读取失败" not in status.message
    assert "os error 5" in status.status_error
    assert "PowerShell 监听探测不可用" in status.status_error
    assert status.stdout.startswith("daemon: UNKNOWN")
    assert "52800 listen" not in status.stdout and "UP" not in status.stdout


@pytest.mark.parametrize(
    ("side_effect", "expected"),
    [
        (FileNotFoundError(2, "No such file or directory"), "PowerShell 监听探测不可用"),
        (bsk_daemon.subprocess.TimeoutExpired("powershell", 5), "超过 5 秒"),
    ],
)
def test_listener_probe_preserves_infrastructure_errors(side_effect, expected):
    with patch.object(bsk_daemon.subprocess, "run", side_effect=side_effect):
        result = bsk_daemon._daemon_listening()

    assert result.pid is None and expected in result.error


@pytest.mark.parametrize(
    ("completed", "pid", "expected"),
    [
        (SimpleNamespace(returncode=0, stdout=" 30560\n", stderr=""), 30560, ""),
        (SimpleNamespace(returncode=0, stdout="", stderr=""), None, ""),
        (SimpleNamespace(returncode=1, stdout="", stderr="not recognized"), None, "not recognized"),
        (SimpleNamespace(returncode=0, stdout="not-a-pid", stderr=""), None, "无效进程标识"),
        (SimpleNamespace(returncode=0, stdout="0", stderr=""), None, "无效进程标识"),
    ],
)
def test_listener_probe_distinguishes_listening_absence_and_invalid_output(
    completed, pid, expected,
):
    with patch.object(bsk_daemon.subprocess, "run", return_value=completed):
        result = bsk_daemon._daemon_listening()

    assert result.pid == pid
    assert expected in result.error


def _controller_process(returncode=0, stdout="", stderr=""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


@pytest.mark.asyncio
async def test_controller_failure_preserves_stdout_for_start_action(monkeypatch):
    monkeypatch.delenv("TESTLAB_EXTERNAL_MANAGEMENT", raising=False)
    failed = SimpleNamespace(
        returncode=5, stdout="daemon 尚未 ready；请检查原日志", stderr="",
    )
    with patch.object(bsk_daemon, "_run_daemon_script", return_value=failed):
        action = await bsk_daemon.start_daemon(None)
    assert action.returncode == 5
    assert action.stdout == failed.stdout
    assert action.stderr == ""


@pytest.mark.asyncio
async def test_controller_exception_retains_http_detail_in_action_result(monkeypatch):
    monkeypatch.delenv("TESTLAB_EXTERNAL_MANAGEMENT", raising=False)
    with patch.object(bsk_daemon, "_run_daemon_script", side_effect=HTTPException(
        500, "控制脚本执行失败（退出码 5）",
    )):
        action = await bsk_daemon.start_daemon(None)
    assert not action.ok and action.returncode == 1
    assert "退出码 5" in action.stderr


@pytest.mark.asyncio
async def test_action_http_result_retains_empty_output_diagnostic(monkeypatch):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    monkeypatch.setenv("TESTLAB_EXTERNAL_MANAGEMENT", "1")
    app = FastAPI()
    app.include_router(bsk_daemon.router, prefix="/api/v2/bsk-daemon")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
        response = await client.post("/api/v2/bsk-daemon/start")
    assert response.status_code == 200
    assert response.json()["recovery_required"] is True
    assert "受限后端" in response.json()["stdout"]


@pytest.mark.asyncio
async def test_action_failure_retains_controller_stdout_in_http_result():
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    app = FastAPI()
    app.include_router(bsk_daemon.router, prefix="/api/v2/bsk-daemon")
    failed = _controller_process(returncode=5, stdout="原始启动输出")
    with patch.dict(bsk_daemon.os.environ, {}, clear=True), patch.object(
        bsk_daemon, "_run_daemon_script", return_value=failed,
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            response = await client.post("/api/v2/bsk-daemon/start")
    assert response.status_code == 200
    assert response.json()["returncode"] == 5
    assert response.json()["stdout"] == "原始启动输出"


def test_acceptance_status_never_promotes_unknown_stale_evidence(tmp_path, monkeypatch):
    evidence = tmp_path / "data" / "runtime-acceptance"
    evidence.mkdir(parents=True)
    (evidence / "latest.json").write_text(json.dumps({"schema_version": "other", "status": "passed"}))
    monkeypatch.setattr(bsk_daemon, "_REPO_ROOT", tmp_path)
    result = bsk_daemon.read_runtime_acceptance()
    assert result.status == "failed" and "版本未知" in result.error


@pytest.mark.asyncio
async def test_restricted_daemon_start_returns_supported_host_without_spawn(monkeypatch):
    monkeypatch.setenv("TESTLAB_EXTERNAL_MANAGEMENT", "1")
    with patch.object(bsk_daemon, "_run_daemon_script") as run:
        action = await bsk_daemon.start_daemon(None)
    run.assert_not_called()
    assert action.recovery_required and "hosted_testlab.py" in action.recovery_command


@pytest.mark.asyncio
async def test_acceptance_public_http_path_is_explicit_and_not_part_of_status(monkeypatch):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from deeptutor.testlab_backend.api import api_router

    path = "/api/v2/bsk-daemon/runtime-acceptance/run"
    app = FastAPI()
    app.include_router(api_router)
    paths = app.openapi()["paths"]
    assert "post" in paths[path]
    monkeypatch.setattr(bsk_daemon, "_acceptance_process_lock", lambda: object())
    monkeypatch.setattr(bsk_daemon, "_release_acceptance_process_lock", lambda _lock: None)
    monkeypatch.setattr(bsk_daemon, "read_browserskill_status", AsyncMock(
        return_value=SimpleNamespace(ready=False),
    ))
    create = AsyncMock()
    monkeypatch.setattr(bsk_daemon.asyncio, "create_subprocess_exec", create)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
        response = await client.post(path)
        assert response.status_code == 409
        assert "未创建业务验收任务" in response.json()["detail"]
        assert (await client.get("/api/v2/bsk-daemon/runtime-acceptance")).status_code == 200
    create.assert_not_awaited()


def _controller_process(returncode=0, stdout="", stderr=""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


@pytest.mark.asyncio
async def test_windows_ipc_permission_denied_never_relays_desktop_status():
    denied = _completed(
        {"status_error": {"returncode": 2, "message": "IPC named pipe: access denied (os error 5)"}}, 2,
    )
    assert not hasattr(bsk_daemon, "_windows_shell_status")
    with patch.object(bsk_daemon, "_daemon_listening", return_value=bsk_daemon.DaemonListeningResult(pid=40060)), patch.object(
        bsk_daemon.os, "name", "nt",
    ), patch.object(bsk_daemon, "_run_daemon_script", return_value=denied):
        status = await bsk_daemon.read_browserskill_status()
    assert status.alive and not status.ready and not status.browsers
    assert "os error 5" in status.status_error
    assert "扩展未连接" not in status.message


@pytest.mark.asyncio
async def test_desktop_failure_does_not_invent_disconnected_extension():
    denied = _completed(
        {"status_error": {"returncode": 2, "message": "IPC named pipe: access denied (os error 5)"}}, 2,
    )
    with patch.object(bsk_daemon, "_daemon_listening", return_value=bsk_daemon.DaemonListeningResult(pid=40060)), patch.object(
        bsk_daemon.os, "name", "nt",
    ), patch.object(bsk_daemon, "_run_daemon_script", return_value=denied):
        status = await bsk_daemon.read_browserskill_status()
    assert status.alive and not status.ready and not status.browsers
    assert "os error 5" in status.status_error
    assert "状态读取失败" in status.message
    assert "扩展未连接" not in status.message


@pytest.mark.asyncio
async def test_non_permission_failure_keeps_original_ipc_path():
    failed = _completed({}, 1, stderr="protocol mismatch")
    with patch.object(bsk_daemon, "_daemon_listening", return_value=bsk_daemon.DaemonListeningResult(pid=40060)), patch.object(
        bsk_daemon, "_run_daemon_script", return_value=failed,
    ):
        status = await bsk_daemon.read_browserskill_status()
    assert status.status_error == "protocol mismatch"
    assert "扩展未连接" not in status.message


@pytest.mark.asyncio
async def test_empty_browsers_is_reported_only_after_successful_status_read():
    with patch.object(bsk_daemon, "_daemon_listening", return_value=bsk_daemon.DaemonListeningResult(pid=40060)), patch.object(
        bsk_daemon, "_run_daemon_script", return_value=_completed({"browsers": []}),
    ):
        status = await bsk_daemon.read_browserskill_status()
    assert status.status_error == "" and not status.ready
    assert "扩展未连接" in status.message


@pytest.mark.asyncio
async def test_permission_status_preserves_nonzero_read_result():
    denied = _completed(
        {"status_error": {"returncode": 2, "message": "IPC named pipe: access denied"}}, 2,
    )
    failed = _completed(
        {"status_error": {"returncode": 3, "message": "desktop pipe unavailable"}}, 3,
    )
    with patch.object(bsk_daemon, "_daemon_listening", return_value=bsk_daemon.DaemonListeningResult(pid=40060)), patch.object(
        bsk_daemon.os, "name", "nt",
    ), patch.object(bsk_daemon, "_run_daemon_script", return_value=failed):
        status = await bsk_daemon.read_browserskill_status()
    assert status.returncode == 3 and "desktop pipe unavailable" in status.status_error
    assert "扩展未连接" not in status.message
