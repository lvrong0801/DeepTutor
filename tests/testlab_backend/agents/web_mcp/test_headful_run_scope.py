from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from langchain_core.tools import BaseTool

from deeptutor.testlab_backend.agents.tools import mcp_plugins
from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_graph import _run_context
from deeptutor.testlab_backend.agents.web_mcp.browser_execution import (
    BROWSERSKILL_SLUGS,
    HeadfulRunGraph,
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


def headful_context_patches(cleaned: list[str], *, scoped: bool = True):
    from contextlib import ExitStack
    stack = ExitStack()
    context = patched_headful_arguments() if scoped else patched_general_headful_arguments()
    auth_allocation = {"browser_auth_dataset": "fake-dataset", "browser_auth_row": "0"} if scoped else {}
    auth_resolver = stack.enter_context(patch(
        "deeptutor.testlab_backend.agents.web_mcp.browser_auth.apply_browser_auth_context",
        new=AsyncMock(return_value=auth_allocation),
    ))
    for module in (
        "deeptutor.testlab_backend.agents.web_mcp.shared_browser",
        "deeptutor.testlab_backend.agents.web_mcp.dsh_assets",
    ):
        stack.enter_context(patch(f"{module}.browser_allocation", return_value=allocation()))
    stack.enter_context(patch(
        "deeptutor.testlab_backend.agents.web_mcp.browser_execution.ensure_headful_prerequisites",
        new=AsyncMock(),
    ))
    async def prepare_secrets(context, thread_id, generation, prepared):
        # The real worker returns only an exact-run dotenv path, never a secret
        # environment value. Keep the fake free of real account/dataset access.
        path = rf"D:\project\data\dsh_runtime\{thread_id}\.private\{generation}\playwright-secrets.env"
        prepared.servers[0].setdefault("_runtime_env", {})["PLAYWRIGHT_MCP_SECRETS_FILE"] = path
        return {"PLAYWRIGHT_MCP_SECRETS_FILE": path}, ("private-placeholder",)

    stack.enter_context(patch(
        "deeptutor.testlab_backend.agents.web_mcp.dsh_assets._browser_secret_bindings",
        new=AsyncMock(side_effect=prepare_secrets),
    ))
    cleanup = stack.enter_context(patch(
        "deeptutor.testlab_backend.agents.web_mcp.dsh_assets.cleanup_browser_secret_files",
        side_effect=lambda root, prepared: cleaned.append(str(root)),
    ))
    return stack, cleanup, context, auth_resolver


def patched_general_headful_arguments():
    """No scene: questions and public browsing require no secret allocation."""
    return {"configurable": {"web_execution_mode": "headful", "project_identifier": "PR-test"}}


def allocation():
    return {
        "TESTLAB_WEB_BROWSER_ROOT": r"D:\project\data\web_browser",
        "TESTLAB_WEB_BROWSER_PROFILE_DIR": r"D:\project\data\web_browser\chrome-profile",
        "TESTLAB_WEB_CDP_ENDPOINT": "http://127.0.0.1:9222",
        "TESTLAB_WEB_BSK_INSTANCE_ID": "verified-test-instance",
    }


def patched_headful_arguments():
    return {"configurable": {
        "web_execution_mode": "headful", "project_identifier": "PR-test",
        "sub_function_id": "test-scene-id",
    }}


class FakeTool(BaseTool):
    name: str = "playwright__browser_snapshot"
    description: str = "test"

    def _run(self):
        return "test"


@pytest.mark.asyncio
async def test_run_scope_reuses_exact_run_tool_and_never_reads_shared_pool():
    middleware = mcp_plugins.PluginMCPMiddleware("web_agent")
    tool = FakeTool()
    session = AsyncMock()
    client = Mock()
    client_configs = []
    exits = []

    @asynccontextmanager
    async def client_session(slug):
        yield session
        exits.append(slug)

    client.session = client_session
    observed = {}
    patches, cleanup, _, auth_resolver = headful_context_patches([])
    context = {"configurable": {
        "web_execution_mode": "headful", "project_identifier": "PR-test",
        "sub_function_id": "test-scene-id",
    }}

    async def model_handler(request):
        observed["dynamic_tools"] = list(request.tools)[-1]
        return "model"

    async def tool_handler(request):
        observed["executed_tool"] = request.tool
        return "tool"

    with patch.object(mcp_plugins, "get_bound_mcp_servers", new=AsyncMock(return_value=[FakeServer("playwright"), FakeServer("browserskill")])), patch.object(
        mcp_plugins, "MultiServerMCPClient", side_effect=lambda config: client_configs.append(config) or client,
    ), patch.object(mcp_plugins, "load_mcp_tools", new=AsyncMock(return_value=[tool])), patch.object(
        mcp_plugins, "_get_server_tools", new=AsyncMock(side_effect=AssertionError("shared pool used")),
    ), patch.object(mcp_plugins, "_load_bound_servers", new=AsyncMock(side_effect=AssertionError("stale execution lookup"))), patch(
        "deeptutor.testlab_backend.api.v2.bsk_daemon.require_browserskill_ready", new=AsyncMock(),
    ), patch.object(mcp_plugins, "append_to_system_message", side_effect=lambda message, text: message), patches:
        async with middleware.run_scope(context):
            from langchain.agents.middleware.types import ModelRequest
            request = ModelRequest(model=Mock(), messages=[], tools=[], system_prompt="base")
            await middleware.awrap_model_call(request, model_handler)
            request = SimpleNamespace(tool_call={"name": tool.name}, tool=tool, override=lambda **kw: SimpleNamespace(**kw))
            assert await middleware.awrap_tool_call(request, tool_handler) == "tool"
        assert middleware._run_tools.get() is None

    assert observed["dynamic_tools"] is observed["executed_tool"]
    auth_resolver.assert_awaited_once()
    assert auth_resolver.await_args.kwargs["required"] is False
    assert exits == ["browserskill", "playwright"]
    assert "--headless" not in client_configs[0]["playwright"]["args"]
    assert client_configs[0]["playwright"]["args"][client_configs[0]["playwright"]["args"].index("--cdp-endpoint") + 1] == "http://127.0.0.1:9222"
    assert "TESTLAB_AUTH_PASSWORD" not in client_configs[0]["playwright"]["env"]
    secret_path = client_configs[0]["playwright"]["env"]["PLAYWRIGHT_MCP_SECRETS_FILE"]
    assert secret_path.startswith(r"D:\project\data\dsh_runtime\native-")
    assert secret_path.endswith(r"\playwright-secrets.env")
    assert client_configs[0]["playwright"]["env"]["TESTLAB_WEB_CDP_ENDPOINT"] == "http://127.0.0.1:9222"
    assert client_configs[1]["browserskill"]["env"]["TESTLAB_WEB_BSK_INSTANCE_ID"] == "verified-test-instance"
    assert "TESTLAB_AUTH_PASSWORD" not in client_configs[1]["browserskill"]["env"]
    assert client_configs[1]["browserskill"]["args"][-2:] == ["--bsk", "bsk.cmd"]
    assert client_configs[1]["browserskill"]["env"]["BSK_AUTO_START"] == "0"
    cleanup.assert_called_once()
    for cfg in client_configs:
        for server in cfg.values():
            assert "password" not in server.get("args", [])
            assert "--isolated" not in server["args"]


@pytest.mark.asyncio
async def test_real_bsk_binding_is_connected_without_autostart_and_keeps_tool_prefix():
    patches, cleanup, context, _ = headful_context_patches([])
    middleware = mcp_plugins.PluginMCPMiddleware("web_agent")
    session, client, configs, exits = AsyncMock(), Mock(), [], []
    tool = FakeTool(name="browser_navigate")

    @asynccontextmanager
    async def client_session(slug):
        yield session
        exits.append(slug)

    client.session = client_session
    with patch.object(
        mcp_plugins, "get_bound_mcp_servers",
        new=AsyncMock(return_value=[FakeServer("playwright"), FakeServer("bsk")]),
    ), patch.object(
        mcp_plugins, "MultiServerMCPClient",
        side_effect=lambda config: configs.append(config) or client,
    ), patch.object(
        mcp_plugins, "load_mcp_tools",
        new=AsyncMock(side_effect=lambda _session: [FakeTool(name="browser_navigate")]),
    ), patch(
        "deeptutor.testlab_backend.api.v2.bsk_daemon.require_browserskill_ready",
        new=AsyncMock(),
    ), patches:
        async with middleware.run_scope(context):
            names = {loaded.name for loaded in middleware._run_tools.get()}
            assert names == {"playwright__browser_navigate", "bsk__browser_navigate"}

    assert exits == ["bsk", "playwright"]
    bsk_config = next(config["bsk"] for config in configs if "bsk" in config)
    assert bsk_config["env"]["BSK_AUTO_START"] == "0"
    assert all("--headless" not in config["playwright"]["args"] for config in configs if "playwright" in config)


@pytest.mark.asyncio
async def test_graph_scope_closes_when_real_pregel_stream_is_closed():
    """不冒充父类流：消费真实 Pregel 的第一个输出后提前关闭。"""
    class Plugin:
        closed = False

        @asynccontextmanager
        async def run_scope(self, config):
            try:
                yield
            finally:
                self.closed = True

    from langgraph.graph import StateGraph
    from typing import TypedDict

    class State(TypedDict):
        value: str

    compiled = StateGraph(State).add_node(
        "node", lambda x: x
    ).set_entry_point("node").set_finish_point("node").compile()
    plugin = Plugin()
    graph = HeadfulRunGraph(plugin, **compiled.__dict__)
    stream = graph.astream(
        {"value": "run"}, {"configurable": {"web_execution_mode": "headful"}}
    )
    assert (await anext(stream)) == {"node": {"value": "run"}}
    await stream.aclose()
    assert plugin.closed


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["completed", "failed", "cancelled", "events"])
async def test_graph_scope_wraps_real_pregel_execution(outcome):
    import asyncio
    from typing import TypedDict
    from langgraph.graph import StateGraph

    entered = asyncio.Event()

    class State(TypedDict):
        value: str

    def node(value):
        entered.set()
        if outcome == "failed":
            raise ValueError("node failure")
        if outcome == "cancelled":
            import time
            time.sleep(2)
        return value

    compiled = StateGraph(State).add_node("node", node).set_entry_point(
        "node"
    ).set_finish_point("node").compile()

    class Plugin:
        closed = False

        @asynccontextmanager
        async def run_scope(self, config):
            try:
                yield
            finally:
                self.closed = True

    plugin = Plugin()
    graph = HeadfulRunGraph(plugin, **compiled.__dict__)
    if outcome == "events":
        events = [
            event async for event in graph.astream_events({"value": "run"}, version="v2")
        ]
        assert events
    elif outcome == "cancelled":
        task = asyncio.create_task(anext(graph.astream({"value": "run"})))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    elif outcome == "failed":
        with pytest.raises(ValueError, match="node failure"):
            async for _ in graph.astream({"value": "run"}):
                pass
    else:
        assert [chunk async for chunk in graph.astream({"value": "run"})]
    assert plugin.closed


@pytest.mark.asyncio
async def test_concurrent_runs_reuse_only_their_own_tool_catalog():
    """同一中间件并发执行时，模型绑定与实际调用不得跨 run 串工具。"""
    import asyncio

    middleware = mcp_plugins.PluginMCPMiddleware("web_agent")
    tools = {
        slug: FakeTool(name=f"{slug}__browser_snapshot")
        for slug in ("playwright", "browserskill")
    }
    clients = {}

    def make_client(config):
        slug = next(iter(config))
        client = Mock()

        @asynccontextmanager
        async def session(_slug):
            yield slug

        client.session = session
        clients[slug] = client
        return client

    async def load_tools(session):
        return [tools[session]]

    observed = []

    async def run(slug):
        async with middleware.run_scope(patched_general_headful_arguments()):
            await asyncio.sleep(0)
            from langchain.agents.middleware.types import ModelRequest

            async def model_handler(request):
                return list(request.tools)[-1]

            bound = await middleware.awrap_model_call(
                ModelRequest(model=Mock(), messages=[], tools=[], system_prompt="base"),
                model_handler,
            )

            async def tool_handler(request):
                return request.tool

            request = SimpleNamespace(
                tool_call={"name": tools[slug].name}, tool=tools[slug],
                override=lambda **kw: SimpleNamespace(**kw),
            )
            executed = await middleware.awrap_tool_call(request, tool_handler)
            observed.append((slug, bound, executed))

    patches, _, _, _ = headful_context_patches([], scoped=False)
    with patch.object(
        mcp_plugins, "get_bound_mcp_servers", new=AsyncMock(
            return_value=[FakeServer("playwright"), FakeServer("browserskill")]
        )
    ), patch.object(
        mcp_plugins, "MultiServerMCPClient", side_effect=make_client
    ), patch.object(
        mcp_plugins, "load_mcp_tools", side_effect=load_tools
    ), patches:
        await asyncio.gather(run("playwright"), run("browserskill"))

    assert len(observed) == 2
    for slug, bound, executed in observed:
        # The model gets this run's last server; execution stays on its own tool.
        assert bound is tools["browserskill"]
        assert executed is tools[slug]
    assert middleware._run_tools.get() is None


@pytest.mark.asyncio
async def test_headful_prerequisites_reject_unregistered_extension_before_daemon_or_run():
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
    ), patch.object(mcp_plugins, "get_bound_mcp_servers", bound):
        with pytest.raises(FileNotFoundError, match="no operator-verified extension ID"):
            await ensure_headful_prerequisites("web_agent", patched_general_headful_arguments())
    allocation_mock.assert_called_once_with()
    ready.assert_not_awaited()
    probe.assert_not_called()
    bound.assert_not_awaited()


@pytest.mark.asyncio
async def test_headful_prerequisites_reject_unavailable_daemon_without_browser_fallback():
    from fastapi import HTTPException
    from deeptutor.testlab_backend.agents.web_mcp.browser_execution import ensure_headful_prerequisites

    ready = AsyncMock(side_effect=HTTPException(status_code=503, detail="BrowserSkill offline"))
    with patch(
        "deeptutor.testlab_backend.agents.web_mcp.shared_browser.browser_allocation",
        return_value=allocation(),
    ), patch(
        "deeptutor.testlab_backend.api.v2.bsk_daemon.require_browserskill_ready", ready,
    ), patch(
        "deeptutor.testlab_backend.agents.web_mcp.shared_browser.probe_managed_chrome",
        side_effect=AssertionError("CDP must not replace the unavailable daemon"),
    ):
        with pytest.raises(HTTPException) as error:
            await ensure_headful_prerequisites("web_agent", patched_general_headful_arguments())
    assert error.value.status_code == 503
    ready.assert_awaited_once_with()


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
