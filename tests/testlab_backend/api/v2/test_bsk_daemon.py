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
