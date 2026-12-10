"""Offline contract checks for the first-party skills shipped with the source tree."""
from __future__ import annotations

from pathlib import Path
import subprocess

import yaml

from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import (
    DshAgentAssets,
    _enabled_skills_dirs,
)
from deeptutor.testlab_backend.services import skill_registry as registry


_REPOSITORY = Path(__file__).resolve().parents[2]


def test_capacity_skill_keeps_executor_and_resources_resolvable() -> None:
    skill = registry.group_dir("perf_llm") / "capacity-framework"
    metadata = yaml.safe_load((skill / "SKILL.md").read_text(encoding="utf-8").split("---", 2)[1])
    assert metadata["name"] == "llm-capacity-testing"
    assert dict(registry.scan_group_skills("perf_llm"))["capacity-framework"] == skill / "SKILL.md"
    framework = _REPOSITORY / "backend/workspace/perftest_llm/capacity_framework"
    assert (framework / "capacity.py").is_file()
    assert (framework / "configs/model-capacity.example.json").is_file()
    for group in ("scripts", "references", "assets"):
        assert any((skill / group).iterdir()), group


def test_dsh_skill_mirror_preserves_capacity_resources(tmp_path: Path) -> None:
    assets = DshAgentAssets(
        agent_slug="perf_llm_agent",
        prompt_base_file=None,
        skills_dirs=[registry.group_dir("perf_llm")],
    )
    mirrored = _enabled_skills_dirs(assets, tmp_path, use_live_registry=False)
    skill = mirrored[0] / "capacity-framework"
    assert (skill / "SKILL.md").is_file()
    assert (skill / "scripts/self_check.py").is_file()
    for filename in ("operator-contract.md", "workloads-and-slo.md", "report-contract.md",
                     "recovery-and-evidence.md", "production-checklist.md"):
        assert (skill / "references" / filename).is_file(), filename
    assert (skill / "assets/prompts.md").is_file()
    assert not (mirrored[0] / ".skills-disabled.json").exists()


def test_skill_metadata_is_yaml_consumable() -> None:
    for group in ("api", "testcase", "perf", "perf_llm", "perf_business",
                  "infra", "scheduler", "web_mcp"):
        for name, skill in registry.scan_group_skills(group):
            text = skill.read_text(encoding="utf-8")
            assert text.startswith("---\n"), skill
            metadata = yaml.safe_load(text.split("---", 2)[1])
            assert isinstance(metadata, dict) and metadata.get("name"), skill
            assert isinstance(metadata.get("description"), str) and metadata["description"].strip(), skill
            assert name == skill.parent.name, skill


def test_runtime_state_and_browser_artifacts_are_ignored() -> None:
    # This test only checks exact repository paths, never opens runtime evidence.
    ignored = (
        ".claude/skills/perf/.skills-disabled.json",
        ".claude/skills/web_mcp/planner/login-test-plan.md",
        ".claude/skills/web_mcp/case-designer/test-cases.json",
    )
    for path in ignored:
        result = subprocess.run(
            ["git", "check-ignore", "-q", "--", path], cwd=_REPOSITORY, check=False,
        )
        assert result.returncode == 0, path
