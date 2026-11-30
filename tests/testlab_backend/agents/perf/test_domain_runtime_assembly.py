"""Real per-run assets without invoking an LLM, browser or measured workload."""
from dataclasses import replace
from pathlib import Path
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest

from deeptutor.testlab_backend.agents.web_mcp import dsh_assets
from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_generic as driver
from deeptutor.testlab_backend.services.skill_registry import list_agent_skills


@pytest.mark.asyncio
@pytest.mark.parametrize("slug,group,transport", [
    ("perf_llm_agent", "perf_llm", "testlab_perf_llm"),
    ("perf_business_agent", "perf_business", "testlab_perf_business"),
])
async def test_prepare_real_execution_tree_keeps_each_domain_independent(
    tmp_path, monkeypatch, slug, group, transport,
):
    isolated = Path(__file__).resolve().parents[4] / "logs" / "tmp" / "pd"
    isolated.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(dsh_assets, "RUNTIME_ROOT", isolated)
    monkeypatch.setattr(
        "deeptutor.testlab_backend.services.skill_evolution_service.learning_enabled",
        AsyncMock(return_value=False),
    )
    base = driver.get_assets(slug)
    assets = replace(base, memory_ws_root=tmp_path / group)
    thread_id = f"domain-check-{uuid4()}"
    prepared = await dsh_assets.prepare_runtime_config(
        assets, False, {"project_identifier": "PR-1"}, thread_id,
    )
    names = dsh_assets._list_skill_names(prepared.skills_dirs)
    assert set(names) == {"scenario-design", "evidence-analysis", "execution-contract", "environment-preflight"}
    original_server = next(item for item in prepared.servers if item["name"] == transport)
    assert original_server["args"][original_server["args"].index("--agent") + 1] == group
    assert f".claude/skills/{group}" in str(assets.skills_dirs[0]).replace("\\", "/")
    assert set(item["name"] for item in list_agent_skills(slug)) == set(names)
    assert assets.memory_ws_root == tmp_path / group

    prompt = driver._load_original_prompt(slug)()
    other_group = "perf_business" if group == "perf_llm" else "perf_llm"
    assert other_group not in str(base.memory_ws_root.name)
    assert prompt != driver._load_original_prompt("perf_business_agent" if group == "perf_llm" else "perf_llm_agent")()
    assert "自治" in prompt
    assert "非目标" in prompt
    for skill_md in Path(assets.skills_dirs[0]).glob("*/SKILL.md"):
        mirrored = next(
            path / skill_md.parent.name / "SKILL.md"
            for path in prepared.skills_dirs
            if (path / skill_md.parent.name / "SKILL.md").is_file()
        )
        assert mirrored.read_bytes() == skill_md.read_bytes()
