from __future__ import annotations

from pathlib import Path

import pytest

from deeptutor.testlab_backend.agents.mcp import skill_evolver_mcp as tools
from deeptutor.testlab_backend.services import skill_evolution_revisions as revisions


@pytest.fixture
def agent_environment(monkeypatch, tmp_path: Path):
    source = tmp_path / "api"
    source.mkdir()
    (source / "safe-path").mkdir()
    (source / "safe-path" / "SKILL.md").write_text("verified instructions", encoding="utf-8")
    monkeypatch.setattr(tools, "group_dir", lambda _group: source)
    monkeypatch.setenv("TESTLAB_EVOLUTION_AGENT", "api_agent")
    monkeypatch.setenv("TESTLAB_EVOLUTION_GROUP", "api")
    monkeypatch.setenv("TESTLAB_EVOLUTION_EXECUTION_ID", "execution-1")
    return source


@pytest.mark.asyncio
async def test_source_read_uses_only_current_agent_scope(agent_environment):
    result = await tools.read_source_skill("safe-path")
    assert result["content"] == "verified instructions"
    with pytest.raises(ValueError):
        await tools.read_source_skill("../other-agent")
    with pytest.raises(ValueError):
        await tools.read_source_skill("skill-evolver")
    with pytest.raises(FileNotFoundError):
        await tools.read_source_skill("api")
    (agent_environment / "SKILL.md").write_text("group single skill", encoding="utf-8")
    assert (await tools.read_source_skill("api"))["content"] == "group single skill"


@pytest.mark.asyncio
async def test_stage_proposal_maps_create_to_new_and_uses_injected_identity(agent_environment, monkeypatch):
    calls = []

    async def stage(*args):
        calls.append(args)
        return {"status": "draft"}

    monkeypatch.setattr(revisions, "stage_revision", stage)
    result = await tools.stage_skill_proposal(
        "safe-path", "create", "candidate markdown", "reason",
        "test passed", "failure pattern", "dead end",
    )
    assert result["status"] == "draft"
    assert calls[0][0] == "api_agent"
    assert calls[0][2] == "new"
    assert calls[0][3] == agent_environment.resolve()


def test_agent_group_mismatch_is_rejected(monkeypatch):
    monkeypatch.setenv("TESTLAB_EVOLUTION_AGENT", "api_agent")
    monkeypatch.setenv("TESTLAB_EVOLUTION_GROUP", "web_mcp")
    with pytest.raises(RuntimeError, match="mismatch"):
        tools._current_group()
