import json
from contextlib import asynccontextmanager

from types import SimpleNamespace

from unittest.mock import AsyncMock, Mock, patch

import pytest

from langchain_core.tools import BaseTool

from deeptutor.testlab_backend.agents.tools import mcp_plugins

from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_graph import _run_context

from deeptutor.testlab_backend.agents.web_mcp.browser_execution import (
    BROWSERSKILL_SLUGS,
    execution_config,
    has_browser_bindings,
    is_headful_run,
)

def test_visible_mode_is_web_agent_only():
    config = {"configurable": {"web_execution_mode": "headful"}}
    assert is_headful_run("web_agent", config)
    assert not is_headful_run("api_agent", config)
    assert not is_headful_run("web_agent", {"configurable": {}})

def test_legacy_web_test_chat_uses_visible_mode_unless_explicitly_headless():
    legacy = {"configurable": {"template_type": "web_test"}}
    assert execution_config(legacy)["web_execution_mode"] == "headful"
    assert is_headful_run("web_agent", legacy)
    assert not is_headful_run("web_agent", {
        "configurable": {"template_type": "web_test", "web_execution_mode": "headless"},
    })
    assert not is_headful_run("chat_agent", {"configurable": {"template_type": "web_test"}})
    assert not is_headful_run("web_agent", {"configurable": {"template_type": "test_case"}})

def test_dsh_driver_preserves_legacy_web_test_type_for_mode_selection():
    context, override = _run_context({"configurable": {"template_type": "web_test"}})
    assert context["template_type"] == "web_test"
    assert is_headful_run("web_agent", {"configurable": context})
    assert override == {}

@pytest.mark.parametrize("browser_skill_slug", ["browserskill", "bsk"])
def test_browser_binding_accepts_real_and_legacy_bsk_slug(browser_skill_slug):
    assert has_browser_bindings([FakeServer("playwright"), FakeServer(browser_skill_slug)])
    assert not has_browser_bindings([FakeServer(browser_skill_slug)])
    assert not has_browser_bindings([FakeServer("playwright")])

class FakeTool(BaseTool):
    name: str = "playwright__browser_snapshot"
    description: str = "test"

    def _run(self):
        return "test"


class FakeServer:
    def __init__(self, slug):
        self.slug = slug
        self.transport = "stdio" if slug in {"browserskill", "bsk"} else "streamable_http"
        self.command = "bsk.cmd" if slug in {"browserskill", "bsk"} else "npx.cmd"
        self.args = ["mcp"] if slug in {"browserskill", "bsk"} else ["@playwright/mcp@latest", "--port", "8931", "--headless"]
        self.url = None if slug in {"browserskill", "bsk"} else "http://127.0.0.1:8931/mcp"
        self.enabled_tools = []
        self.disabled_tools = []
        self.env = {}
        self.headers = {}
        self.tool_timeout_seconds = 120

def patched_general_headful_arguments():
    return {"configurable": {"web_execution_mode": "headful", "project_identifier": "PR-test"}}


def allocation():
    return {
        "TESTLAB_WEB_BROWSER_ROOT": r"D:\project\data\web_browser",
        "TESTLAB_WEB_BROWSER_PROFILE_DIR": r"D:\project\data\web_browser\chrome-profile",
        "TESTLAB_WEB_CDP_ENDPOINT": "http://127.0.0.1:9222",
        "TESTLAB_WEB_BSK_INSTANCE_ID": "verified-test-instance",
    }

@pytest.mark.asyncio
async def test_first_browser_call_does_not_require_a_desktop_extension():
    """Only Chrome creation may establish the extension that the final probe awaits."""
    from deeptutor.testlab_backend.agents.web_mcp.browser_execution import ensure_headful_prerequisites

    status = SimpleNamespace(
        alive=True, ready=True, status_error="", message="desktop Chrome online",
        browsers=[],
    )
    status_read = AsyncMock(return_value=status)
    with patch(
        "deeptutor.testlab_backend.api.v2.bsk_daemon.read_browserskill_status", status_read,
    ), patch.object(mcp_plugins, "get_bound_mcp_servers", AsyncMock(return_value=[
        FakeServer("playwright"), FakeServer("browserskill"),
    ])), patch(
        "deeptutor.testlab_backend.agents.web_mcp.shared_browser.browser_allocation"
    ) as allocation_mock:
        await ensure_headful_prerequisites(
            "web_agent", patched_general_headful_arguments(), probe=False,
        )
    status_read.assert_awaited_once_with()
    allocation_mock.assert_not_called()


@pytest.mark.asyncio
async def test_headful_prerequisites_reject_unregistered_extension_after_browser_lease():
    """Do not let a CDP-only browser or an unregistered ID masquerade as headful ready."""
    from deeptutor.testlab_backend.agents.web_mcp.browser_execution import ensure_headful_prerequisites
    from deeptutor.testlab_backend.agents.web_mcp.shared_browser import ROOT_ENV

    allocation_mock = Mock(side_effect=FileNotFoundError("no operator-verified extension ID"))
    ready = AsyncMock()
    probe = Mock()
    bound = AsyncMock()
    with patch.dict("os.environ", {ROOT_ENV: "D:/synthetic-browser-root"}, clear=False), patch(
        "deeptutor.testlab_backend.agents.web_mcp.shared_browser.browser_allocation", allocation_mock,
    ), patch(
        "deeptutor.testlab_backend.api.v2.bsk_daemon.require_browserskill_ready", ready,
    ), patch(
        "deeptutor.testlab_backend.agents.web_mcp.shared_browser.probe_managed_chrome", probe,
    ), patch.object(mcp_plugins, "get_bound_mcp_servers", AsyncMock(return_value=[
        FakeServer("playwright"), FakeServer("browserskill"),
    ])) as bound:
        with pytest.raises(FileNotFoundError, match="no operator-verified extension ID"):
            await ensure_headful_prerequisites("web_agent", patched_general_headful_arguments())
    allocation_mock.assert_called_once_with()
    ready.assert_awaited_once_with(wait_timeout=20.0)
    probe.assert_called_once_with()
    bound.assert_awaited_once_with("web_agent")

@pytest.mark.asyncio
async def test_headful_prerequisites_reject_unavailable_daemon_without_browser_fallback():
    from fastapi import HTTPException
    from deeptutor.testlab_backend.agents.web_mcp.browser_execution import ensure_headful_prerequisites

    ready = AsyncMock(side_effect=HTTPException(status_code=503, detail="BrowserSkill offline"))
    status_read = AsyncMock(side_effect=ready.side_effect)
    with patch(
        "deeptutor.testlab_backend.agents.web_mcp.shared_browser.browser_allocation",
        return_value=allocation(),
    ), patch(
        "deeptutor.testlab_backend.api.v2.bsk_daemon.require_browserskill_ready", ready,
    ), patch(
        "deeptutor.testlab_backend.api.v2.bsk_daemon.read_browserskill_status", status_read,
    ), patch(
        "deeptutor.testlab_backend.agents.web_mcp.shared_browser.probe_managed_chrome",
        side_effect=AssertionError("CDP must not replace the unavailable daemon"),
    ), patch.object(mcp_plugins, "get_bound_mcp_servers", AsyncMock(return_value=[
        FakeServer("playwright"), FakeServer("browserskill"),
    ])):
        with pytest.raises(HTTPException) as error:
            await ensure_headful_prerequisites(
                "web_agent", patched_general_headful_arguments(), probe=False,
            )
    assert error.value.status_code == 503
    # This is the pre-lease daemon check. It must not use a desktop CDP or
    # extension as a substitute for launching and verifying the test Chrome.
    ready.assert_not_awaited()
    status_read.assert_awaited_once_with()

@pytest.mark.asyncio
async def test_general_visible_chat_does_not_read_or_allocate_credentials():
    """Visible Chrome is a display mode, not a requirement for authentication."""
    from deeptutor.testlab_backend.agents.web_mcp.browser_auth import apply_browser_auth_context
    resolver = AsyncMock(side_effect=AssertionError("project datasets must not be queried"))
    with patch(
        "deeptutor.testlab_backend.agents.web_mcp.browser_auth.resolve_browser_auth", resolver,
    ):
        await apply_browser_auth_context({
            "project_identifier": "PR-test", "web_execution_mode": "headful",
        }, required=False)
    resolver.assert_not_awaited()

@pytest.mark.asyncio
async def test_explicit_auth_or_scene_is_still_strict():
    from deeptutor.testlab_backend.agents.web_mcp import browser_auth
    failure = ValueError("无法从当前项目数据集或登录场景唯一确定账号")
    for context in (
        {"project_identifier": "PR-test", "browser_auth_dataset": "dataset"},
        {"project_identifier": "PR-test", "sub_function_id": "scene-id"},
    ):
        with patch.object(browser_auth, "resolve_browser_auth", new=AsyncMock(side_effect=failure)):
            with pytest.raises(ValueError, match="唯一确定账号"):
                await browser_auth.apply_browser_auth_context(context, required=False)

@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "failed", "cancelled"])
async def test_shared_connection_owns_or_closes_session_stack(outcome):
    import asyncio

    entry = mcp_plugins._ServerEntry("playwright")
    exited = False

    @asynccontextmanager
    async def session(_slug):
        nonlocal exited
        try:
            yield object()
        finally:
            exited = True

    client = Mock()
    client.session = session
    tools = [FakeTool(name="browser_snapshot")]

    async def load_tools(_session):
        if outcome == "cancelled":
            await asyncio.sleep(60)
        if outcome == "failed":
            raise RuntimeError("load failed")
        return tools

    with patch.object(mcp_plugins, "MultiServerMCPClient", return_value=client), patch.object(
        mcp_plugins, "load_mcp_tools", side_effect=load_tools
    ):
        task = asyncio.create_task(mcp_plugins._connect(entry, "playwright", {}, "hash"))
        if outcome == "cancelled":
            await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            await task
        if outcome == "success":
            assert not exited
            assert entry.stack is not None
            assert entry.tools[0].name == "playwright__browser_snapshot"
            await entry.stack.aclose()
            assert exited
        else:
            assert exited
            assert entry.stack is None
            assert entry.tools == []


@pytest.mark.asyncio
async def test_explicit_shared_helper_resolves_the_declared_login_dataset():
    from deeptutor.testlab_backend.agents.web_mcp import browser_auth

    scenario = SimpleNamespace(
        id="target-suite-id", script_path="target/test.py",
        base_url="http://10.99.135.249:50020",
    )
    db = Mock(execute=AsyncMock(return_value=Mock(
        scalars=Mock(return_value=Mock(first=Mock(return_value=scenario))),
    )))
    @asynccontextmanager
    async def isolated_session():
        yield db
    dataset = SimpleNamespace(
        name="50020-超级管理员", module="web", description="test fixture",
        content=json.dumps([{"username": "fixture-admin", "password": "fixture-secret"}]),
    )
    scene = browser_auth.BrowserAuthScene(
        base_url="http://10.99.135.249:50020",
        sub_function_id="00000000-0000-0000-0000-000000000001",
    )
    source = b"from utils.super_admin_session import admin_page, super_admin_state\n"
    with patch.object(browser_auth, "async_session_factory", new=isolated_session), patch.object(
        browser_auth.MinIOClient, "download_file", Mock(return_value=source),
    ) as download:
        resolved = await browser_auth._login_script_fallback(
            SimpleNamespace(id="project-id"), [dataset], scene, "",
        )
    assert resolved is not None
    selected, source_id, flow = resolved
    assert selected.dataset_name == dataset.name
    assert selected.username == "fixture-admin"
    assert (source_id, flow) == ("target-suite-id", "token_factory")
    download.assert_called_once_with("target/test.py")


@pytest.mark.asyncio
async def test_declared_helper_reuses_the_registered_workspace_suite(tmp_path):
    from deeptutor.testlab_backend.agents.web_mcp import browser_auth

    script = tmp_path / "tests/PR-1/WT-1/test_case.py"
    script.parent.mkdir(parents=True)
    script.write_text("from utils.super_admin_session import admin_page\n", encoding="utf-8")
    scenario = SimpleNamespace(
        id="target-suite-id", script_path="tests/PR-1/WT-1/test_case.py",
        base_url="http://10.99.135.249:50020",
    )
    db = Mock(execute=AsyncMock(return_value=Mock(
        scalars=Mock(return_value=Mock(first=Mock(return_value=scenario))),
    )))
    @asynccontextmanager
    async def isolated_session():
        yield db
    dataset = SimpleNamespace(
        name="50020-超级管理员", module="web", description="workspace fixture",
        content=json.dumps([{"username": "fixture-admin", "password": "fixture-secret"}]),
    )
    scene = browser_auth.BrowserAuthScene(
        base_url=scenario.base_url, sub_function_id="00000000-0000-0000-0000-000000000001",
    )
    with patch.object(browser_auth, "async_session_factory", new=isolated_session), patch.object(
        browser_auth.MinIOClient, "download_file", Mock(side_effect=RuntimeError("attachment absent")),
    ), patch(
        "deeptutor.testlab_backend.services.webtest_workspace.webtest_root", lambda: tmp_path,
    ):
        resolved = await browser_auth._login_script_fallback(
            SimpleNamespace(id="project-id"), [dataset], scene, "",
        )
    assert resolved[0].username == "fixture-admin"
    assert resolved[1:] == ("target-suite-id", "token_factory")
