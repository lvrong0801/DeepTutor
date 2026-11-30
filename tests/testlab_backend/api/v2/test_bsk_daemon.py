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
    with patch.object(bsk_daemon, "_daemon_listening", return_value=1234), patch.object(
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
    with patch.object(bsk_daemon, "_daemon_listening", return_value=None):
        status = await bsk_daemon.read_browserskill_status()
        with pytest.raises(HTTPException) as error:
            await bsk_daemon.require_browserskill_ready()
    assert not status.alive and not status.ready
    assert error.value.status_code == 503


def _completed(payload, returncode=0, stderr=""):
    return SimpleNamespace(
        args=["status"], returncode=returncode,
        stdout=json.dumps(payload), stderr=stderr,
    )


@pytest.mark.asyncio
async def test_windows_ipc_permission_denied_reads_real_desktop_status():
    denied = _completed(
        {"status_error": {"returncode": 2, "message": "IPC named pipe: access denied (os error 5)"}}, 2,
    )
    ready = _completed({"pid": 40060, "browsers": [{"instance_id": "real-extension", "unresponsive": False}]})
    with patch.object(bsk_daemon, "_daemon_listening", return_value=40060), patch.object(
        bsk_daemon.os, "name", "nt",
    ), patch.object(bsk_daemon, "_run_daemon_script", return_value=denied), patch.object(
        bsk_daemon, "_windows_shell_status", return_value=ready,
    ) as shell:
        status = await bsk_daemon.read_browserskill_status()
    shell.assert_called_once_with()
    assert status.ready and status.status_error == ""
    assert [browser.instance_id for browser in status.browsers] == ["real-extension"]


@pytest.mark.asyncio
async def test_desktop_failure_does_not_invent_disconnected_extension():
    denied = _completed(
        {"status_error": {"returncode": 2, "message": "IPC named pipe: access denied (os error 5)"}}, 2,
    )
    with patch.object(bsk_daemon, "_daemon_listening", return_value=40060), patch.object(
        bsk_daemon.os, "name", "nt",
    ), patch.object(bsk_daemon, "_run_daemon_script", return_value=denied), patch.object(
        bsk_daemon, "_windows_shell_status", side_effect=RuntimeError("capture missing"),
    ):
        status = await bsk_daemon.read_browserskill_status()
    assert status.alive and not status.ready and not status.browsers
    assert "capture missing" in status.status_error
    assert "状态读取失败" in status.message
    assert "扩展未连接" not in status.message


@pytest.mark.asyncio
async def test_non_permission_failure_keeps_original_ipc_path():
    failed = _completed({}, 1, stderr="protocol mismatch")
    with patch.object(bsk_daemon, "_daemon_listening", return_value=40060), patch.object(
        bsk_daemon, "_run_daemon_script", return_value=failed,
    ), patch.object(bsk_daemon, "_windows_shell_status") as shell:
        status = await bsk_daemon.read_browserskill_status()
    shell.assert_not_called()
    assert status.status_error == "protocol mismatch"
    assert "扩展未连接" not in status.message


@pytest.mark.asyncio
async def test_empty_browsers_is_reported_only_after_successful_status_read():
    with patch.object(bsk_daemon, "_daemon_listening", return_value=40060), patch.object(
        bsk_daemon, "_run_daemon_script", return_value=_completed({"browsers": []}),
    ):
        status = await bsk_daemon.read_browserskill_status()
    assert status.status_error == "" and not status.ready
    assert "扩展未连接" in status.message


@pytest.mark.asyncio
async def test_shell_fallback_preserves_nonzero_extension_status():
    denied = _completed(
        {"status_error": {"returncode": 2, "message": "IPC named pipe: access denied"}}, 2,
    )
    failed = _completed(
        {"status_error": {"returncode": 3, "message": "desktop pipe unavailable"}}, 3,
    )
    with patch.object(bsk_daemon, "_daemon_listening", return_value=40060), patch.object(
        bsk_daemon.os, "name", "nt",
    ), patch.object(bsk_daemon, "_run_daemon_script", return_value=denied), patch.object(
        bsk_daemon, "_windows_shell_status", return_value=failed,
    ):
        status = await bsk_daemon.read_browserskill_status()
    assert status.returncode == 3 and "desktop pipe unavailable" in status.status_error
    assert "扩展未连接" not in status.message
