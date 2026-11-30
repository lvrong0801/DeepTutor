from __future__ import annotations

import os
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.skill_evolution import (
    SkillDeployment,
    SkillEvaluation,
    SkillRevision,
)
from deeptutor.testlab_backend.services import skill_evolution_revisions as revisions


@pytest_asyncio.fixture
async def isolated_revision_store(monkeypatch, tmp_path: Path):
    groups = tmp_path / "groups"
    for group in ("infra", "perf"):
        (groups / group).mkdir(parents=True)
    data_root = tmp_path / "skill-evolution"
    monkeypatch.setenv(revisions.DATA_ROOT_ENV, str(data_root))
    monkeypatch.setattr(revisions, "group_dir", lambda group: groups / group)

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(
            Base.metadata.create_all,
            tables=[
                SkillRevision.__table__,
                SkillEvaluation.__table__,
                SkillDeployment.__table__,
            ],
        )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(revisions, "async_session_factory", factory)
    yield {"groups": groups, "factory": factory, "tmp": tmp_path}
    await engine.dispose()


def _write_package(root: Path, skill: str, skill_md: str, **files: str | bytes) -> Path:
    package = root / skill
    package.mkdir(parents=True, exist_ok=True)
    (package / "SKILL.md").write_text(skill_md, encoding="utf-8", newline="")
    for name, content in files.items():
        relative = name.replace("__", "/")
        target = package / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content, encoding="utf-8", newline="")
    return package


def _files(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


async def _stage(
    root: Path,
    files: dict[str, str | bytes],
    *,
    skill: str = "learned",
    operation: str = "new",
):
    skill_md = files["SKILL.md"]
    if isinstance(skill_md, str) and not skill_md.startswith("---"):
        files = {
            **files,
            "SKILL.md": f"---\nname: {skill}\ndescription: Lesson from verified executions\n---\n{skill_md}",
        }
    return await revisions.stage_revision(
        "infra_agent",
        skill,
        operation,
        root / "infra",
        files,
        "verified lesson",
        ["execution-1"],
    )


async def _ready(revision: dict) -> dict:
    return await revisions.record_evaluation_result(
        revision["id"],
        "pass",
        {"score": 1.0, "baseline_execution_id": "base-exec", "candidate_execution_id": "cand-exec"},
        frozen_config_sha256="a" * 64,
    )


@pytest.mark.asyncio
async def test_stage_snapshot_duplicate_scope_and_details(isolated_revision_store, monkeypatch):
    groups = isolated_revision_store["groups"]
    factory = isolated_revision_store["factory"]
    _write_package(groups / "infra", "learned", "old\n", references__old="unchanged\n")
    perf = _write_package(groups / "perf", "learned", "perf owns this\n", references__old="perf\n")
    perf_before = _files(perf)

    candidate_files = {
        "SKILL.md": "new\n",
        "references/old": "new attachment\n",
        "references/data.bin": b"\x00\x01binary",
    }
    first = await _stage(groups, candidate_files, operation="update")
    second = await _stage(groups, candidate_files, operation="update")
    assert first == second
    assert first["revision_no"] == 1
    assert first["status"] == "draft"
    assert first["bundle_sha256"] != revisions._disk_hash(groups / "infra" / "learned")
    assert "references/old" in first["diff"]
    assert "Binary files /dev/null and b/references/data.bin differ" in first["diff"]

    package_files = _files(Path(first["package_path"]))
    baseline_files = _files(Path(first["package_path"]).parent / "baseline")
    assert package_files["references/data.bin"] == b"\x00\x01binary"
    assert baseline_files["references/old"] == b"unchanged\n"
    assert _files(groups / "infra" / "learned")["SKILL.md"] == b"old\n"
    details = await revisions.revision_details(first["id"])
    assert details["content"].endswith("new\n")
    assert {item["path"] for item in details["files"]} == set(candidate_files)
    assert details["source_execution_ids"] == ["execution-1"]
    assert await revisions.list_revisions("infra_agent", ["ready"]) == []
    assert len(await revisions.list_revisions("infra_agent", "draft")) == 1
    assert _files(perf) == perf_before

    async with factory() as session:
        count = await session.scalar(select(func.count(SkillRevision.id)))
        assert count == 1
    with pytest.raises(revisions.SkillScopeError) as scope:
        await revisions.stage_revision(
            "infra_agent", "learned", "update", groups / "perf", candidate_files, "", []
        )
    assert scope.value.status_code == 403
    with pytest.raises(revisions.SkillPackageError):
        await _stage(groups, {"SKILL.md": "bad", "../outside": "escape"})
    monkeypatch.setattr(revisions, "MAX_FILE_BYTES", 4)
    with pytest.raises(revisions.SkillPackageError):
        await _stage(groups, {"SKILL.md": "too large"})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "skill_md, message",
    [
        ("no frontmatter", "start with complete YAML frontmatter"),
        ("---\nname: learned\ndescription: no closing delimiter", "start with complete YAML frontmatter"),
        ("---\nname: learned\ndescription: [invalid\n---\nbody", "not valid YAML"),
        ("---\n- learned\n---\nbody", "must be a YAML mapping"),
        ("---\nname: other\ndescription: Wrong scope\n---\nbody", "name must match"),
        ("---\nname: learned\ndescription: ' '\n---\nbody", "description must be non-empty"),
    ],
)
async def test_invalid_skill_metadata_is_rejected(isolated_revision_store, skill_md, message):
    with pytest.raises(revisions.SkillPackageError, match=message):
        await revisions.stage_revision(
            "infra_agent", "learned", "new", isolated_revision_store["groups"] / "infra",
            {"SKILL.md": skill_md}, "invalid candidate", [],
        )


@pytest.mark.asyncio
async def test_evaluation_gate_deployment_lock_and_fastapi_mapping(isolated_revision_store):
    groups = isolated_revision_store["groups"]
    factory = isolated_revision_store["factory"]
    live = _write_package(groups / "infra", "learned", "v0\n", references__config="old\n")
    original = _files(live)
    staged = await _stage(
        groups,
        {"SKILL.md": "v1\n", "references/config": "new\n"},
        operation="update",
    )

    with pytest.raises(revisions.RevisionStateError) as not_ready:
        await revisions.adopt_revision(staged["id"], 0)
    assert not_ready.value.status_code == 409
    assert _files(live) == original
    failed = await revisions.record_evaluation_result(staged["id"], "fail", {"score": 0}, "regressed")
    assert failed["status"] == "failed"
    with pytest.raises(revisions.RevisionStateError):
        await revisions.adopt_revision(staged["id"], 0)
    blocked = await revisions.record_evaluation_result(staged["id"], "blocked", {}, "no holdout")
    assert blocked["status"] == "blocked"
    await _ready(staged)
    with pytest.raises(revisions.DeploymentConflictError):
        await revisions.adopt_revision(staged["id"], 2)

    adopted = await revisions.adopt_revision(staged["id"], 0)
    assert adopted["status"] == "adopted"
    assert adopted["deployment_revision"] == 1
    assert (live / "references/config").read_text(encoding="utf-8") == "new\n"
    marker = (live / revisions._DEPLOYMENT_MARKER).read_text(encoding="utf-8")
    assert staged["bundle_sha256"] in marker
    assert revisions._disk_hash(live) == staged["bundle_sha256"]
    assert revisions._disk_hash(live) == revisions._bundle_hash(_files(live))

    async with factory() as session:
        evaluations = (await session.execute(select(SkillEvaluation))).scalars().all()
        assert [item.status for item in evaluations] == ["failed", "blocked", "passed"]
        assert evaluations[-1].baseline_revision_id is None
        assert evaluations[-1].baseline_execution_id == "base-exec"
        assert evaluations[-1].candidate_execution_id == "cand-exec"
        deployment = (await session.execute(select(SkillDeployment))).scalar_one()
        assert deployment.revision == 1
        assert deployment.current_revision_id == evaluations[-1].candidate_revision_id
    http_error = not_ready.value.as_http_exception()
    assert http_error.status_code == 409
    assert http_error.detail["code"] == "invalid_revision_state"


@pytest.mark.asyncio
async def test_stale_parent_cannot_overwrite_manual_production(isolated_revision_store):
    groups = isolated_revision_store["groups"]
    live = _write_package(groups / "infra", "learned", "v0\n", references__cases="original\n")
    first = await _stage(groups, {"SKILL.md": "v1\n", "references/cases": "v1\n"}, operation="update")
    await _ready(first)
    await revisions.adopt_revision(first["id"], 0)
    second = await _stage(groups, {"SKILL.md": "v2\n", "references/cases": "v2\n"}, operation="update")
    await _ready(second)
    assert second["parent_revision_id"] == first["id"]

    (live / "references/cases").write_text("manually edited\n", encoding="utf-8")
    manually_changed = _files(live)
    with pytest.raises(revisions.StaleRevisionError) as stale:
        await revisions.adopt_revision(second["id"], 1)
    assert stale.value.code == "stale_revision"
    assert _files(live) == manually_changed
    assert (await revisions.revision_details(second["id"]))["status"] == "stale"
    with pytest.raises(revisions.RevisionStateError):
        await revisions.adopt_revision(second["id"], 1)
    with pytest.raises(revisions.StaleRevisionError):
        await _stage(
            groups,
            {"SKILL.md": "v3\n", "references/cases": "v3\n"},
            operation="update",
        )


@pytest.mark.asyncio
async def test_failed_swap_restores_every_original_file_and_db_state(isolated_revision_store, monkeypatch):
    groups = isolated_revision_store["groups"]
    factory = isolated_revision_store["factory"]
    live = groups / "infra" / "learned"
    first = await _stage(groups, {"SKILL.md": "v1\n", "references/case": "v1\n"})
    await _ready(first)
    await revisions.adopt_revision(first["id"], 0)
    old_live = _files(live)

    second = await _stage(groups, {"SKILL.md": "v2\n", "references/case": "v2\n"}, operation="update")
    await _ready(second)
    real_replace = os.replace
    injected = False

    def fail_new_package_swap(source, destination):
        nonlocal injected
        if not injected and str(source).endswith(".staging") and Path(destination) == live:
            injected = True
            raise OSError("injected rename failure")
        return real_replace(source, destination)

    monkeypatch.setattr(revisions.os, "replace", fail_new_package_swap)
    with pytest.raises(revisions.DeploymentError) as failed:
        await revisions.adopt_revision(second["id"], 1)
    assert injected
    assert failed.value.status_code == 500
    assert _files(live) == old_live
    assert revisions._disk_hash(live) == first["bundle_sha256"]
    async with factory() as session:
        deployment = (await session.execute(select(SkillDeployment))).scalar_one()
        assert deployment.revision == 1
        assert str(deployment.current_revision_id) == first["id"]
        assert len(deployment.history) == 1
        persisted_second = await session.get(SkillRevision, revisions._uuid(second["id"]))
        assert persisted_second.status == "ready"


@pytest.mark.asyncio
async def test_database_failure_after_swap_restores_live_and_optimistic_revision(
    isolated_revision_store, monkeypatch
):
    groups = isolated_revision_store["groups"]
    factory = isolated_revision_store["factory"]
    live = groups / "infra" / "learned"
    first = await _stage(groups, {"SKILL.md": "v1\n", "references/case": "v1\n"})
    await _ready(first)
    await revisions.adopt_revision(first["id"], 0)
    old_live = _files(live)
    second = await _stage(
        groups, {"SKILL.md": "v2\n", "references/case": "v2\n"}, operation="update"
    )
    await _ready(second)
    injected = False

    async def fail_deployment_update(*_args, **_kwargs):
        nonlocal injected
        injected = True
        raise revisions.DeploymentError("injected database failure")

    monkeypatch.setattr(revisions, "_save_deployment", fail_deployment_update)
    with pytest.raises(revisions.DeploymentError, match="injected"):
        await revisions.adopt_revision(second["id"], 1)
    assert injected
    assert _files(live) == old_live
    assert revisions._disk_hash(live) == first["bundle_sha256"]
    async with factory() as session:
        deployment = (await session.execute(select(SkillDeployment))).scalar_one()
        assert deployment.revision == 1
        assert str(deployment.current_revision_id) == first["id"]
        assert len(deployment.history) == 1
        persisted_first = await session.get(SkillRevision, revisions._uuid(first["id"]))
        persisted_second = await session.get(SkillRevision, revisions._uuid(second["id"]))
        assert persisted_first.status == "adopted"
        assert persisted_second.status == "ready"


@pytest.mark.asyncio
async def test_full_rollback_removes_added_resources_and_new_skill(isolated_revision_store):
    groups = isolated_revision_store["groups"]
    perf = _write_package(groups / "perf", "learned", "perf\n", references__same="untouched\n")
    perf_before = _files(perf)
    first = await _stage(
        groups,
        {"SKILL.md": "v1\n", "references/case": "one\n", "scripts/raw.bin": b"\x00v1"},
    )
    await _ready(first)
    await revisions.adopt_revision(first["id"], 0)
    live = groups / "infra" / "learned"
    original_business_files = {
        path: data for path, data in _files(live).items() if path != revisions._DEPLOYMENT_MARKER
    }

    second = await _stage(
        groups,
        {
            "SKILL.md": "v2\n",
            "references/case": "two\n",
            "references/added.json": '{"new":true}',
            "scripts/raw.bin": b"\x00v2",
        },
        operation="update",
    )
    await _ready(second)
    await revisions.adopt_revision(second["id"], 1)
    assert (live / "references/added.json").is_file()
    with pytest.raises(revisions.DeploymentConflictError):
        await revisions.revert_skill("infra_agent", "learned", first["id"], 1)

    restored = await revisions.revert_skill("infra_agent", "learned", first["id"], 2)
    assert restored["deployment_revision"] == 3
    assert restored["revision"]["status"] == "adopted"
    restored_business_files = {
        path: data for path, data in _files(live).items() if path != revisions._DEPLOYMENT_MARKER
    }
    assert restored_business_files == original_business_files
    assert revisions._disk_hash(live) == first["bundle_sha256"]
    assert not (live / "references/added.json").exists()

    removed = await revisions.revert_skill("infra_agent", "learned", None, 3)
    assert removed["deployment_revision"] == 4
    assert removed["revision"] is None
    assert removed["deployment"]["current_revision_id"] is None
    assert not live.exists()
    assert _files(perf) == perf_before


@pytest.mark.asyncio
async def test_reject_only_preserves_production_and_rejects_bad_updates(isolated_revision_store):
    groups = isolated_revision_store["groups"]
    live = _write_package(groups / "infra", "existing", "native\n")
    before = _files(live)
    with pytest.raises(revisions.StaleRevisionError):
        await _stage(groups, {"SKILL.md": "missing\n"}, skill="missing", operation="update")

    draft = await _stage(groups, {"SKILL.md": "v1\n"})
    rejected = await revisions.reject_revision(draft["id"], "not useful")
    assert rejected["status"] == "rejected"
    assert rejected["reason"] == "not useful"
    with pytest.raises(revisions.RevisionStateError):
        await revisions.adopt_revision(draft["id"], 0)
    assert not (groups / "infra" / "learned").exists()
    assert _files(live) == before
