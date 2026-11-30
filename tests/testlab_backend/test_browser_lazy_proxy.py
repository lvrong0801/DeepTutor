"""MCP metadata is not a browser request; first actual call activates the lease."""
from unittest.mock import AsyncMock, Mock, patch

import pytest

from scripts.browser_lazy_mcp import LazyBrowser, requires_browser


@pytest.mark.parametrize("message, expected", [
    ({"method": "initialize"}, False),
    ({"method": "tools/list"}, False),
    ({"method": "tools/call", "params": {"name": "rag_kb_query"}}, False),
    ({"method": "tools/call", "params": {"name": "browser_navigate"}}, True),
    ({"method": "tools/call", "params": ["invalid"]}, False),
    ("not-an-object", False),
])
def test_metadata_does_not_activate_chrome(message, expected):
    assert requires_browser(message) is expected


@pytest.mark.asyncio
async def test_actual_call_opens_once_and_is_closed_when_proxy_finishes():
    scope = Mock()
    ownership = []
    tasks = []
    import asyncio

    async def enter():
        ownership.append(True)
        tasks.append(asyncio.current_task())

    async def exit(*_args):
        assert tasks == [asyncio.current_task()]
        assert ownership == [True]
    scope.__aenter__ = AsyncMock(side_effect=enter)
    scope.__aexit__ = AsyncMock(side_effect=exit)
    check_calls = []

    async def check(*_args, **kwargs):
        # An unrelated desktop extension can respond before the dedicated
        # browser exists. Chrome creation must precede the exact-profile probe.
        check_calls.append(kwargs.get("probe", True))
        if kwargs.get("probe", True):
            assert ownership == [True]

    ready = AsyncMock(side_effect=check)
    with patch(
        "deeptutor.testlab_backend.agents.web_mcp.shared_browser.run_browser_scope",
        return_value=scope,
    ) as start, patch(
        "deeptutor.testlab_backend.agents.web_mcp.browser_execution.ensure_headful_prerequisites",
        new=ready,
    ):
        browser = LazyBrowser()
        start.assert_not_called()
        await __import__("asyncio").to_thread(browser.activate)
        assert check_calls == [False, True]
        await __import__("asyncio").to_thread(browser.activate)
        await __import__("asyncio").to_thread(browser.activate)
        assert start.call_count == 1
        from pathlib import Path
        assert str(Path(__file__).resolve().parents[2]) in __import__("sys").path
        scope.__aenter__.assert_awaited_once()
        assert ready.await_count == 2
        assert check_calls.index(True) > check_calls.index(False)
        assert ownership == [True]
        await __import__("asyncio").to_thread(browser.close)
        scope.__aexit__.assert_awaited_once()
        assert browser._loop is None
        assert browser._lease is None


@pytest.mark.asyncio
async def test_prelaunch_daemon_failure_finishes_and_releases_inflight_scope():
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifecycle():
        raise RuntimeError("launch failed")
        yield
    scope = lifecycle()
    entered = AsyncMock(wraps=scope.__aenter__)
    scope.__aenter__ = entered
    with patch(
        "deeptutor.testlab_backend.agents.web_mcp.shared_browser.run_browser_scope",
        return_value=scope,
    ) as start, patch(
        "deeptutor.testlab_backend.agents.web_mcp.browser_execution.ensure_headful_prerequisites",
        new=AsyncMock(side_effect=RuntimeError("daemon unavailable")),
    ) as ready:
        browser = LazyBrowser()
        with pytest.raises(RuntimeError, match="daemon unavailable"):
            await __import__("asyncio").to_thread(browser.activate)
        # A daemon preflight failure must not create even a partial Chrome lease.
        start.assert_not_called()
        entered.assert_not_awaited()
        ready.assert_awaited_once()
        assert ready.await_args.kwargs == {"probe": False}
        assert browser._loop is None
        assert browser._lease is None
        browser.close()


@pytest.mark.asyncio
async def test_probe_failure_closes_partial_lease():
    from contextlib import asynccontextmanager

    events = []

    @asynccontextmanager
    async def lifecycle(_context):
        events.append("enter")
        try:
            yield
        finally:
            events.append("exit")

    async def ready(_slug, _config, *, probe=True):
        if probe:
            raise RuntimeError("extension unavailable")

    with patch(
        "deeptutor.testlab_backend.agents.web_mcp.shared_browser.run_browser_scope",
        new=lifecycle,
    ), patch(
        "deeptutor.testlab_backend.agents.web_mcp.browser_execution.ensure_headful_prerequisites",
        new=ready,
    ):
        browser = LazyBrowser()
        with pytest.raises(RuntimeError, match="extension unavailable"):
            await __import__("asyncio").to_thread(browser.activate)
        assert events == ["enter", "exit"]
        assert browser._loop is None
        assert browser._lease is None
        assert browser._lease_task is None
        browser.close()
        assert events == ["enter", "exit"]


@pytest.mark.asyncio
async def test_cleanup_failure_is_observed_and_allows_a_fresh_lease():
    from contextlib import asynccontextmanager

    events = []

    @asynccontextmanager
    async def lifecycle(_context):
        events.append("enter")
        try:
            yield
        finally:
            events.append("exit")
            if len(events) == 2:
                raise RuntimeError("Chrome cleanup failed")

    async def ready(_slug, _config, *, probe=True):
        return None

    with patch(
        "deeptutor.testlab_backend.agents.web_mcp.shared_browser.run_browser_scope",
        new=lifecycle,
    ), patch(
        "deeptutor.testlab_backend.agents.web_mcp.browser_execution.ensure_headful_prerequisites",
        new=ready,
    ):
        browser = LazyBrowser()
        await __import__("asyncio").to_thread(browser.activate)
        lease_task = browser._lease_task
        await __import__("asyncio").to_thread(browser.activate)
        assert len(events) == 1
        with pytest.raises(RuntimeError, match="Chrome cleanup failed"):
            await __import__("asyncio").to_thread(browser.close)
        assert events == ["enter", "exit"]
        assert lease_task.done()
        assert lease_task.exception() is not None
        assert browser._loop is None
        assert browser._lease is None
        assert browser._lease_task is None
        # A failed close never leaves a pending task which can be closed by a
        # later activation or mistakenly adopted as a healthy browser lease.
        await __import__("asyncio").to_thread(browser.activate)
        assert len(events) == 3
        await __import__("asyncio").to_thread(browser.close)
        assert events == ["enter", "exit", "enter", "exit"]
