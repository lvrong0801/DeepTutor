"""Offline registration and ownership checks for the split performance agents."""
from __future__ import annotations

import ast
import asyncio
import importlib
import inspect
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from deeptutor.testlab_backend.agents.mcp import agent_code_tools
from deeptutor.testlab_backend.agents.mcp.testlab_agent_mcp import SUPPORTED_AGENTS
from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_generic as driver
from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import _AGENT_TO_BRIDGE
from deeptutor.testlab_backend.services import perf_report, perf_runner, perf_script
from deeptutor.testlab_backend.services.skill_registry import AGENT_SKILL_TARGETS
from scripts import agent_mcp_spawn


REPO_ROOT = Path(__file__).resolve().parents[4]
DOMAIN_GROUPS = {
    "perf_llm_agent": "perf_llm",
    "perf_business_agent": "perf_business",
}


def _registered_graphs(monkeypatch, tmp_path: Path) -> dict:
    """Execute only the real registry function, without startup healers or services."""
    startup = REPO_ROOT / "scripts" / "start_langgraph_2026.py"
    tree = ast.parse(startup.read_text(encoding="utf-8"), filename=str(startup))
    function = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_build_env_overrides"
    )
    module = ast.fix_missing_locations(ast.Module(body=[function], type_ignores=[]))
    namespace = {"json": json, "os": os, "Path": Path, "DEEP_ROOT": tmp_path}
    exec(compile(module, str(startup), "exec"), namespace)
    monkeypatch.setenv("TESTLAB_ENV_FILE", str(tmp_path / "missing.env"))
    return json.loads(namespace["_build_env_overrides"]()["LANGSERVE_GRAPHS"])


def _empty_graph_turn(factory) -> str:
    async def invoke() -> str:
        async with factory() as graph:
            response = await graph.ainvoke({"messages": []})
            return response["messages"][-1].content

    return asyncio.run(invoke())


def test_production_graph_registry_and_real_factories(monkeypatch, tmp_path):
    graphs = _registered_graphs(monkeypatch, tmp_path)
    for slug, group in {"perf_agent": "perf", **DOMAIN_GROUPS}.items():
        assert graphs[slug]["path"] == (
            f"./deeptutor/testlab_backend/agents/{group}/agent.py:agent"
        )
        entry = importlib.import_module(
            f"deeptutor.testlab_backend.agents.{group}.agent"
        )
        assert entry.agent is entry.make_agent
        assert driver.get_assets(slug).agent_slug == slug
        assert _empty_graph_turn(entry.agent) == "(空输入,dsh 未执行)"


def test_assets_split_prompt_memory_skills_and_mcp_identities():
    legacy = driver._build_assets_for("perf_agent")
    llm = driver._build_assets_for("perf_llm_agent")
    business = driver._build_assets_for("perf_business_agent")

    assert driver._ORIGINAL_MODULES["perf_agent"] == "perf"
    assert driver._ORIGINAL_MODULES["perf_llm_agent"] == "perf_llm"
    assert driver._ORIGINAL_MODULES["perf_business_agent"] == "perf_business"
    assert legacy.prompt_base_file == (
        REPO_ROOT / "data/dsh_profile_perf_agent/perf_agent_prompt.txt"
    )
    assert llm.prompt_base_file == (
        REPO_ROOT / "data/dsh_profile_perf_llm_agent/perf_llm_agent_prompt.txt"
    )
    assert business.prompt_base_file == (
        REPO_ROOT / "data/dsh_profile_perf_business_agent/perf_business_agent_prompt.txt"
    )
    assert (legacy.memory_label, llm.memory_label, business.memory_label) == (
        "性能测试助手", "大模型性能测试助手", "常规业务性能测试助手",
    )
    assert legacy.memory_ws_root.name == "perftest"
    assert llm.memory_ws_root.name == "perftest_llm"
    assert business.memory_ws_root.name == "perftest_business"
    assert llm.memory_ws_root.parent == business.memory_ws_root.parent == legacy.memory_ws_root.parent
    assert llm.memory_ws_root != business.memory_ws_root
    assert legacy.skills_dirs == [REPO_ROOT / ".claude/skills/perf"]
    assert llm.skills_dirs == [REPO_ROOT / ".claude/skills/perf_llm"]
    assert business.skills_dirs == [REPO_ROOT / ".claude/skills/perf_business"]
    assert (legacy.biz_mcp_server_name, legacy.biz_mcp_url) == (
        "testlab_perf", "http://127.0.0.1:8012/mcp",
    )
    assert (llm.biz_mcp_server_name, llm.biz_mcp_url) == (
        "testlab_perf_llm", "http://127.0.0.1:8018/mcp",
    )
    assert (business.biz_mcp_server_name, business.biz_mcp_url) == (
        "testlab_perf_business", "http://127.0.0.1:8019/mcp",
    )
    assert not llm.enable_playwright_mcp and not business.enable_playwright_mcp

    loaded_llm = driver.get_assets("perf_llm_agent").base_prompt()
    loaded_business = driver.get_assets("perf_business_agent").base_prompt()
    assert "perf_llm_agent" in loaded_llm
    assert "perf_business_agent" in loaded_business
    assert loaded_llm != loaded_business


def test_independent_bridges_mcp_endpoints_and_skill_groups():
    assert _AGENT_TO_BRIDGE["perf_agent"] == "perf"
    assert _AGENT_TO_BRIDGE["perf_llm_agent"] == "perf_llm"
    assert _AGENT_TO_BRIDGE["perf_business_agent"] == "perf_business"
    expected = {
        "perf_llm": ("perf_llm", 8018),
        "perf_business": ("perf_business", 8019),
    }
    for bridge, (group, port) in expected.items():
        assert SUPPORTED_AGENTS[bridge] == (
            f"deeptutor.testlab_backend.agents.{group}.tool_registry"
        )
        script, actual_port, arguments = agent_mcp_spawn.AGENTS[bridge]
        assert script == "deeptutor/testlab_backend/agents/mcp/testlab_agent_mcp.py"
        assert actual_port == port
        assert arguments == ["--agent", bridge, "--port", str(port)]
        assert AGENT_SKILL_TARGETS[f"{group}_agent"]["group"] == group
    assert agent_mcp_spawn.AGENTS["perf"][1] == 8012
    assert AGENT_SKILL_TARGETS["perf_agent"]["group"] == "perf"


def test_only_llm_and_legacy_agents_mount_the_perf_control_plugin():
    source = inspect.getsource(driver._make_runner_node)
    condition = (
        'if slug in ("perf_agent", "perf_llm_agent") '
        "and control.perf_binding_file is not None:"
    )
    assert source.count(condition) == 2
    assert "perf_business_agent" not in source


def test_frontend_domain_slugs_and_legacy_fallback():
    domain_source = (REPO_ROOT / "web/features/testlab/perf-domain.ts").read_text(encoding="utf-8")
    page_source = (
        REPO_ROOT
        / "web/app/(workspace)/testlab/projects/[projectId]/perf-tests/scenarios/page.tsx"
    ).read_text(encoding="utf-8")
    assert 'agentSlug: "perf_llm_agent"' in domain_source
    assert 'agentSlug: "perf_business_agent"' in domain_source
    assert 'PERF_DOMAINS[domain].agentSlug : "perf_agent"' in page_source
    assert "assistant_id: agentSlug" in page_source
    assert "graph_id: agentSlug" in page_source


def _seed_owned_source(root: Path, group: str, workspace: str) -> Path:
    for relative in (
        "deeptutor/testlab_backend/services",
        "deeptutor/testlab_backend/api/v2",
        f"deeptutor/testlab_backend/agents/{group}",
    ):
        (root / relative).mkdir(parents=True, exist_ok=True)
    source = root / "backend/workspace" / workspace / "PR-1/PS-001/scene.py"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("domain = 'original'\n", encoding="utf-8")
    return source


def test_domain_code_ownership_cannot_cross_write(monkeypatch, tmp_path):
    monkeypatch.setattr(agent_code_tools, "_REPO", tmp_path)
    monkeypatch.setenv("TESTLAB_ENABLE_CODE_EDIT", "1")
    sources = {
        group: _seed_owned_source(tmp_path, group, workspace)
        for group, workspace in (
            ("perf_llm", "perftest_llm"),
            ("perf_business", "perftest_business"),
        )
    }
    for slug, own_group, other_group in (
        ("perf_llm_agent", "perf_llm", "perf_business"),
        ("perf_business_agent", "perf_business", "perf_llm"),
    ):
        monkeypatch.setenv("TESTLAB_AGENT_SLUG", slug)
        ownership = agent_code_tools._OWNERSHIP[slug]
        assert ownership[:3] == (
            own_group, own_group, "perftest_llm" if own_group == "perf_llm" else "perftest_business",
        )
        assert ownership[3] == ("perf_",)
        own = sources[own_group]
        other = sources[other_group]
        assert agent_code_tools.read_code(own.relative_to(tmp_path).as_posix())["success"]
        with pytest.raises((OSError, ValueError)):
            agent_code_tools.edit_code(
                other.relative_to(tmp_path).as_posix(), "original", "cross-domain",
            )
        assert other.read_text(encoding="utf-8") == "domain = 'original'\n"


@pytest.mark.asyncio
async def test_llm_dataset_materializes_only_in_llm_workspace(monkeypatch, tmp_path):
    monkeypatch.setattr(perf_script, "workspace_root", lambda: tmp_path / "perftest")
    monkeypatch.setattr(
        perf_runner,
        "_load_dataset_rows",
        AsyncMock(return_value=SimpleNamespace(
            kind="text", content="first prompt\nsecond prompt", name="offline-prompts",
        )),
    )
    merged = await perf_runner._materialize_llm_dataset(
        object(), uuid4(), {"dataset_id": str(uuid4()), "total_requests": 1},
        "PR-offline", "PS-001",
    )
    output = Path(merged["dataset_path"])
    assert output == tmp_path / "perftest_llm/PR-offline/PS-001/dataset_prompts.txt"
    assert output.read_text(encoding="utf-8") == "first prompt\nsecond prompt"
    assert not (tmp_path / "perftest/PR-offline/PS-001/dataset_prompts.txt").exists()


def _write_series_artifact(root: Path, category: str, project: str, scenario: str) -> Path:
    scene = root / project / scenario
    if category == "llm":
        artifact = scene / "outputs" / scenario / "parallel_1/workload_timeline.json"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text("[]", encoding="utf-8")
    else:
        artifact = scene / "results/stats_stats_history.csv"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text("Timestamp,Name\n", encoding="utf-8")
    return scene


@pytest.mark.parametrize("category,root_name", [("llm", "perftest_llm"), ("business", "perftest_business")])
def test_scene_dir_uses_domain_and_only_falls_back_to_real_legacy_artifacts(
    monkeypatch, tmp_path, category, root_name,
):
    monkeypatch.setattr(perf_script, "workspace_root", lambda: tmp_path / "perftest")
    domain_root = tmp_path / root_name
    domain_scene = domain_root / "PR-offline/PS-001"
    assert perf_report._scene_dir_for("PR-offline", "PS-001", category) == domain_scene

    legacy_scene = _write_series_artifact(
        tmp_path / "perftest", category, "PR-offline", "PS-001",
    )
    assert perf_report._scene_dir_for("PR-offline", "PS-001", category) == legacy_scene

    _write_series_artifact(domain_root, category, "PR-offline", "PS-001")
    assert perf_report._scene_dir_for("PR-offline", "PS-001", category) == domain_scene
