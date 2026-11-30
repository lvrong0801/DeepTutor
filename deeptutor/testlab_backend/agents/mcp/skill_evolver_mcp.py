"""Per-run, agent-scoped tools for reviewing and staging Skill candidates."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal

from fastmcp import FastMCP

from deeptutor.testlab_backend.agents.web_mcp.dsh_run_capture import annotate_experience
from deeptutor.testlab_backend.services.skill_registry import agent_spec, group_dir

mcp = FastMCP("skill_evolver", instructions="当前Agent专属技能经验提炼与候选起草。")
_SAFE_NAME = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")


def _current_group() -> str:
    agent = os.environ.get("TESTLAB_EVOLUTION_AGENT", "")
    spec = agent_spec(agent)
    if spec is None:
        raise RuntimeError("Current process has no valid DSH skill-evolution agent")
    injected = os.environ.get("TESTLAB_EVOLUTION_GROUP", "")
    if injected != spec.group:
        raise RuntimeError("Skill-evolution agent/group configuration mismatch")
    return spec.group


def _source_root() -> Path:
    return group_dir(_current_group()).resolve()


def _valid_name(name: str) -> str:
    normalized = name.strip().lower()
    if normalized == "skill-evolver" or not _SAFE_NAME.fullmatch(normalized):
        raise ValueError("Invalid or protected skill name")
    return normalized


@mcp.tool
async def capture_experience(note: str) -> dict[str, Any]:
    """追加当前执行需要保留的经验，不直接写入任何正式技能。"""
    return await annotate_experience(
        os.environ.get("TESTLAB_EVOLUTION_EXECUTION_ID", ""), note,
    )


@mcp.tool
async def read_source_skill(skill_name: str) -> dict[str, Any]:
    """读取本 Agent 当前已启用 Skill 的完整 SKILL.md。"""
    name = _valid_name(skill_name)
    root = _source_root()
    skill_root = root / name
    if any(path.is_symlink() for path in (root, skill_root)):
        raise ValueError("Symlinked skill sources are not accepted")
    path = skill_root / "SKILL.md"
    if not path.is_file():
        spec = agent_spec(os.environ["TESTLAB_EVOLUTION_AGENT"])
        if spec is None or name != spec.group:
            raise FileNotFoundError(f"Skill {name} is not available in this Agent")
        # Match the existing group-level single-skill layout.
        path = root / "SKILL.md"
    if not path.is_file():
        raise FileNotFoundError(f"Skill {name} is not available in this Agent")
    return {"skill_name": name, "content": path.read_text(encoding="utf-8")}


@mcp.tool
async def stage_skill_proposal(
    skill_name: str,
    operation: Literal["create", "new", "update"],
    skill_markdown: str,
    reason: str,
    passing_check: str,
    failure_pattern: str,
    dead_end: str,
) -> dict[str, Any]:
    """写入本 Agent 的候选区；仍需离线评测与管理员审核才能采用。"""
    from deeptutor.testlab_backend.services.skill_evolution_revisions import stage_revision

    if not all(value.strip() for value in (reason, passing_check, failure_pattern, dead_end)):
        raise ValueError("A proposal requires reason, passing check, failure pattern and dead end")
    name = _valid_name(skill_name)
    return await stage_revision(
        os.environ["TESTLAB_EVOLUTION_AGENT"],
        name,
        "new" if operation == "create" else operation,
        _source_root(),
        {"SKILL.md": skill_markdown},
        reason,
        [os.environ.get("TESTLAB_EVOLUTION_EXECUTION_ID", "")],
    )


@mcp.tool
async def list_my_candidates() -> dict[str, Any]:
    """列出当前 Agent 的候选；不会显示其他 Agent 的版本。"""
    from deeptutor.testlab_backend.services.skill_evolution_revisions import list_revisions

    items = await list_revisions(os.environ["TESTLAB_EVOLUTION_AGENT"])
    return {"items": items}


if __name__ == "__main__":
    mcp.run()
