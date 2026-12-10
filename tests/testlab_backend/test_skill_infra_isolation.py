from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, make_url, select
from sqlalchemy.ext.asyncio import create_async_engine

from deeptutor.testlab_backend.config import database
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.skill_evolution import SkillRevision
from deeptutor.testlab_backend.services import agent_skill_installer as installer
from deeptutor.testlab_backend.services import skill_evolution_revisions as revisions
from deeptutor.testlab_backend.services import skill_registry as registry
from deeptutor.testlab_backend.services import skill_store_service as store


@pytest.fixture
def require_directory_removal(tmp_path: Path):
    """Do not fail a runtime assertion solely because the sandbox denies rmdir."""
    probe = tmp_path / ".directory-removal-probe"
    probe.mkdir()
    try:
        probe.rmdir()
    except PermissionError:
        pytest.skip("sandboxed session denies project-tree rmdir; rerun in the user console")


_INITIAL_SKILL_NAMES = (
    "concurrency-design",
    "evalscope-llm",
    "gpu-telemetry",
    "key-topology",
    "load-modeling",
    "perf-env-precheck",
    "result-analysis",
    "scenario-genomes",
    "threshold-gating",
)

_DSH_AGENTS = {
    "chat_agent",
    "testcase_generator_agent",
    "api_agent",
    "web_agent",
    "perf_agent",
    "scheduler_agent",
    "infra_agent",
    "android_agent",
    "security_agent",
}


def _write_skill(skill_dir: Path, content: str) -> None:
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {skill_dir.name}\ndescription: test\n---\n{content}\n",
        encoding="utf-8",
    )


@pytest.fixture
def isolated_upstream_database(monkeypatch, tmp_path: Path):
    url = f"sqlite+aiosqlite:///{(tmp_path / 'upstream.sqlite').as_posix()}"

    async def initialize():
        engine = create_async_engine(url)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
        finally:
            await engine.dispose()

    asyncio.run(initialize())
    monkeypatch.setattr(database, "engine", SimpleNamespace(url=make_url(url)))
    monkeypatch.setattr(revisions, "group_dir", registry.group_dir)
    monkeypatch.setenv("DEEPTUTOR_SKILL_EVOLUTION_ROOT", str(tmp_path / "evolution-store"))
    return tmp_path / "upstream.sqlite"


def test_infra_snapshot_has_all_initial_skill_packages() -> None:
    infra_root = registry.group_dir("infra")

    for name in _INITIAL_SKILL_NAMES:
        source = registry.group_dir("perf") / name / "SKILL.md"
        copied = infra_root / name / "SKILL.md"
        assert copied.is_file(), copied
        assert copied.read_bytes() == source.read_bytes()

    source_disabled = registry.group_dir("perf") / ".skills-disabled.json"
    if source_disabled.exists():
        assert (infra_root / ".skills-disabled.json").read_bytes() == source_disabled.read_bytes()


def test_dsh_skill_target_mappings_include_infra_and_scheduler() -> None:
    assert store.AGENT_SKILL_TARGETS.keys() == _DSH_AGENTS
    assert "web_cli_agent" not in store.AGENT_SKILL_TARGETS
    assert registry.AGENT_SKILL_TARGETS["infra_agent"]["group"] == "infra"
    assert registry.AGENT_SKILL_TARGETS["scheduler_agent"]["group"] == "scheduler"
    assert registry.AGENT_SKILL_TARGETS["web_cli_agent"]["group"] == "web_cli"
    assert store.AGENT_SKILL_TARGETS["perf_agent"]["dir"] != store.AGENT_SKILL_TARGETS["infra_agent"]["dir"]


def test_perf_and_infra_toggle_state_is_isolated(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(registry, "_SKILLS_BASE", tmp_path / "skills")
    _write_skill(registry.group_dir("perf") / "shared-skill", "perf")
    _write_skill(registry.group_dir("infra") / "shared-skill", "infra")

    registry.set_skill_enabled("perf_agent", "shared-skill", False)

    assert registry.read_disabled_names("perf") == {"shared-skill"}
    assert registry.read_disabled_names("infra") == set()
    assert registry.is_skill_enabled("infra_agent", "shared-skill")
    assert not (registry.group_dir("infra") / ".skills-disabled.json").exists()

    registry.set_skill_enabled("infra_agent", "shared-skill", False)
    registry.set_skill_enabled("perf_agent", "shared-skill", True)

    assert registry.read_disabled_names("perf") == set()
    assert registry.read_disabled_names("infra") == {"shared-skill"}
    assert json.loads(registry.disabled_file("perf").read_text(encoding="utf-8")) == {"disabled": []}
    assert json.loads(registry.disabled_file("infra").read_text(encoding="utf-8")) == {
        "disabled": ["shared-skill"]
    }


def test_synced_delete_only_removes_selected_agent_group(
    tmp_path: Path, monkeypatch, require_directory_removal
) -> None:
    monkeypatch.setattr(store, "REPO_ROOT", tmp_path)
    for agent in ("perf_agent", "infra_agent"):
        target = store._sync_target_dir(agent) / "shared-skill"
        _write_skill(target, agent)
        (target / store.SYNC_MARKER).write_text("{}", encoding="utf-8")

    store._remove_synced("perf_agent", "shared-skill")

    assert not (store._sync_target_dir("perf_agent") / "shared-skill").exists()
    infra_target = store._sync_target_dir("infra_agent") / "shared-skill"
    assert infra_target.is_dir()
    assert "infra" in (infra_target / "SKILL.md").read_text(encoding="utf-8")


def test_write_synced_preserves_evolution_modified_target(
    tmp_path: Path, monkeypatch, isolated_upstream_database
) -> None:
    monkeypatch.setattr(store, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(registry, "_SKILLS_BASE", tmp_path / ".claude" / "skills")
    source = tmp_path / "upstream" / "shared-skill"
    _write_skill(source, "upstream")
    target = store._sync_target_dir("infra_agent") / "shared-skill"
    _write_skill(target, "locally evolved")
    (target / store.SYNC_MARKER).write_text("{}", encoding="utf-8")
    (target / ".skill-evolution.json").write_text("{}", encoding="utf-8")

    warning = store._write_synced("infra_agent", source, "shared-skill")

    assert warning is not None
    assert ".skill-evolution.json" in warning
    assert "未覆盖" in warning
    assert "locally evolved" in (target / "SKILL.md").read_text(encoding="utf-8")


def test_git_reinstall_preserves_other_evolved_agent_and_installs_unmarked_copy(
    tmp_path: Path, monkeypatch, isolated_upstream_database, require_directory_removal
) -> None:
    monkeypatch.setattr(registry, "_SKILLS_BASE", tmp_path / "skills")
    source_root = tmp_path / "cloned"
    _write_skill(source_root / "skills" / "shared-skill", "upstream")
    monkeypatch.setattr(
        installer,
        "_clone_to",
        lambda _url, destination: installer.shutil.copytree(source_root, destination),
    )

    evolved = registry.group_dir("infra") / "shared-skill"
    _write_skill(evolved, "locally evolved")
    (evolved / installer._SOURCE_META).write_text("{}", encoding="utf-8")
    (evolved / ".skill-evolution.json").write_text("{}", encoding="utf-8")
    ordinary = registry.group_dir("perf") / "shared-skill"
    _write_skill(ordinary, "old upstream")
    (ordinary / installer._SOURCE_META).write_text("{}", encoding="utf-8")

    result = installer.install_to_agents(
        url="https://example.com/skills.git",
        subdir=None,
        in_repo_path="skills/shared-skill",
        skill_name=None,
        agents=["infra_agent", "perf_agent"],
    )

    by_agent = {item["agent"]: item["status"] for item in result["agents"]}
    assert by_agent == {"infra_agent": "skipped", "perf_agent": "installed"}
    assert not any("上游候选暂存失败" in warning for warning in result["warnings"])
    sync_engine = create_engine(f"sqlite:///{isolated_upstream_database.as_posix()}")
    with sync_engine.connect() as connection:
        staged = connection.execute(
            select(SkillRevision.agent, SkillRevision.skill_key, SkillRevision.status)
        ).all()
    sync_engine.dispose()
    assert staged == [("infra_agent", "shared-skill", "draft")]
    assert any(".skill-evolution.json" in warning and "未覆盖" in warning for warning in result["warnings"]), result["warnings"]
    assert "locally evolved" in (evolved / "SKILL.md").read_text(encoding="utf-8")
    assert "upstream" in (ordinary / "SKILL.md").read_text(encoding="utf-8")
