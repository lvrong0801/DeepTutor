"""The project has one execution driver: DSH, with LangGraph only as its host."""
import ast
import asyncio
import inspect
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from langchain_core.messages import SystemMessage

from deeptutor.testlab_backend.agents._shared.messages import append_to_system_message
from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import (
    _ORIGINAL_MODULES,
    get_assets,
)


def test_web_loader_factory_is_zero_arg_and_rejects_untrusted_control(tmp_path):
    from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import DshRunControl
    from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_graph import (
        _build_pregel,
        _dsh_runner_node,
        make_dsh_agent_for_backend,
    )

    assert not inspect.signature(
        import_module("deeptutor.testlab_backend.agents.web_mcp.agent").agent
    ).parameters
    snapshots = tmp_path / "snapshots"
    control = DshRunControl(
        origin="replay", skill_variant="candidate", skills_snapshot_root=snapshots,
    )

    async def check():
        async with make_dsh_agent_for_backend(control)() as graph:
            response = await graph.ainvoke({"messages": []})
            # Empty input stops before any model, MCP, browser or tool calls.
            assert response["messages"][-1].content == "(空输入,dsh 未执行)"

    asyncio.run(check())
    # Direct node calls remain subject to the original runtime guard as well.
    with pytest.raises(TypeError, match="可信后端构造"):
        asyncio.run(_dsh_runner_node({"messages": []}, {}, run_control={"origin": "forged"}))
    forge = {"origin": "replay", "skills_snapshot_root": str(snapshots)}
    with pytest.raises(TypeError, match="可信后端构造"):
        make_dsh_agent_for_backend(forge)
    with pytest.raises(TypeError, match="可信后端构造"):
        _build_pregel(run_control=forge)


def test_web_control_is_kept_in_constructed_node_closure(monkeypatch):
    from langgraph.graph import StateGraph

    from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_graph as driver

    control = driver.DshRunControl(origin="trusted-isolated-probe")
    captured = []
    original_add_node = StateGraph.add_node

    def capture_node(self, node, action=None, **kwargs):
        captured.append(action)
        return original_add_node(self, node, action=action, **kwargs)

    monkeypatch.setattr(driver.StateGraph, "add_node", capture_node)
    driver._build_pregel(control)
    assert len(captured) == 1
    assert inspect.getclosurevars(captured[0]).nonlocals["control"] is control


@pytest.mark.integration
@pytest.mark.asyncio
async def test_web_loader_passes_host_config_only_through_the_config_injection(monkeypatch):
    from scripts.start_langgraph_2026 import _build_env_overrides
    from deeptutor.testlab_backend.agents.web_mcp import agent as entry

    os = import_module("os")
    os.environ.update(_build_env_overrides())
    graph_loader = import_module("langgraph_api.graph")
    from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_graph import (
        _build_pregel,
        make_dsh_agent_for_backend,
    )

    with pytest.raises(TypeError, match="可信后端构造"):
        make_dsh_agent_for_backend({"metadata": {"origin": "forged"}})
    with pytest.raises(TypeError, match="可信后端构造"):
        _build_pregel(run_control={"metadata": {"origin": "forged"}})

    factory = graph_loader._graph_from_spec(
        graph_loader.GraphSpec("web_agent", path=str(entry.__file__), variable="agent")
    )
    assert not inspect.signature(factory).parameters
    monkeypatch.setitem(graph_loader.GRAPHS, "web_agent", factory)
    monkeypatch.setitem(
        graph_loader.FACTORY_ACCEPTS_CONFIG, "web_agent",
        bool(inspect.signature(factory).parameters),
    )
    async with graph_loader.get_graph(
        "web_agent",
        {"configurable": {"thread_id": "loader-contract"},
         "metadata": {"run_control": {"origin": "forged"}}},
    ) as graph:
        response = await graph.ainvoke(
            {"messages": []},
            config={"configurable": {"thread_id": "loader-contract"},
                    "metadata": {"run_control": {"origin": "forged"}}},
        )
    assert response["messages"][-1].content == "(空输入,dsh 未执行)"


REPO_ROOT = Path(__file__).resolve().parents[2]


def test_all_nine_graph_factories_use_dsh_only():
    from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_graph import make_dsh_agent
    assert make_dsh_agent is import_module("deeptutor.testlab_backend.agents.web_mcp.agent").agent
    for slug, group in _ORIGINAL_MODULES.items():
        module = import_module(f"deeptutor.testlab_backend.agents.{group}.agent")
        callable_factory = module.agent
        assert callable_factory is module.make_agent
        assert "_make_dsh_agent_for" not in module.__dict__
        assert get_assets(slug).agent_slug == slug
        async def check(factory=callable_factory):
            async with factory() as graph:
                assert hasattr(graph, "ainvoke")
        asyncio.run(check())


def test_no_executable_deepagents_imports_remain():
    import sys
    assert not any(name == "deepagents" or name.startswith("deepagents.") for name in sys.modules)
    for file in (REPO_ROOT / "deeptutor" / "testlab_backend").rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                assert not any(alias.name == "deepagents" or alias.name.startswith("deepagents.") for alias in node.names), file
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not (node.module == "deepagents" or node.module.startswith("deepagents.")), file


def test_removed_legacy_paths_are_absent():
    for relative in (
        "deeptutor/testlab_backend/agents/web_cli/agent.py",
        "deeptutor/testlab_backend/agents/base/backends.py",
        "deeptutor/testlab_backend/agents/base/skills_middleware.py",
        "deeptutor/testlab_backend/utils/filesystem.py",
    ):
        assert not (REPO_ROOT / relative).exists()


def test_message_helper_keeps_existing_blocks_without_old_library():
    original = SystemMessage(content_blocks=[{"type": "text", "text": "existing"}])
    result = append_to_system_message(original, "DSH")
    assert result.content_blocks == [
        {"type": "text", "text": "existing"}, {"type": "text", "text": "\n\nDSH"},
    ]
    assert original.content_blocks == [{"type": "text", "text": "existing"}]
    empty = append_to_system_message(None, "DSH")
    assert empty.content_blocks == [{"type": "text", "text": "DSH"}]


@pytest.mark.asyncio
async def test_generate_from_schema_uses_dsh_factory_not_legacy_ainvoke(monkeypatch):
    from deeptutor.testlab_backend.api.v2 import api_tests
    graph = Mock(ainvoke=AsyncMock(return_value={"messages": [SimpleNamespace(content="plan")]}))
    seen = {}

    class GraphLease:
        async def __aenter__(self):
            return graph

        async def __aexit__(self, *_args):
            seen["closed"] = True

    monkeypatch.setattr(api_tests, "agent", lambda: GraphLease(), raising=False)
    # Inject through the actual module import used by generate_from_schema.
    import deeptutor.testlab_backend.agents.api.agent as api_agent
    monkeypatch.setattr(api_agent, "agent", lambda: GraphLease())
    response = await api_tests.generate_from_schema(
        "PR-test", Mock(), schema_url=None, schema_path="local-schema.json",
        script_format="pytest", script_language="python", include_auth=False,
        include_security=False, include_error_handling=True,
    )
    assert response.data["test_plan"] == "plan"
    payload = graph.ainvoke.await_args.args[0]
    assert isinstance(payload["messages"][0], dict)
    assert payload["messages"][0]["role"] == "user"
    assert graph.ainvoke.await_args.kwargs["config"]["configurable"]["project_identifier"] == "PR-test"
    assert seen["closed"]


def test_no_dsh_runtime_rollback_switches():
    from scripts.start_langgraph_2026 import _build_env_overrides
    values = _build_env_overrides()
    assert not hasattr(__import__("scripts.start_langgraph_2026", fromlist=["AGENT_RUNTIME_ENV_KEYS"]), "AGENT_RUNTIME_ENV_KEYS")
    assert not any(key.endswith("_AGENT_RUNTIME") for key in values)
