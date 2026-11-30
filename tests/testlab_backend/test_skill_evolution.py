from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from deeptutor.testlab_backend.agents.web_mcp import dsh_run_capture
from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import skill_manifest_sha256
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.skill_evolution import (
    SkillEvolutionJob,
    SkillExperienceCapture,
)
from deeptutor.testlab_backend.services import skill_evolution_service as service


@pytest_asyncio.fixture
async def isolated_db(monkeypatch, tmp_path: Path):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    tables = [
        Base.metadata.tables[name]
        for name in (
            "skill_learning_policies", "skill_experience_captures", "skill_revisions",
            "skill_evaluations", "skill_deployments", "skill_evolution_jobs",
        )
    ]
    async with engine.begin() as conn:
        await conn.run_sync(lambda sync_conn: Base.metadata.create_all(sync_conn, tables=tables))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(service, "async_session_factory", factory)
    monkeypatch.setattr(dsh_run_capture, "async_session_factory", factory)
    monkeypatch.setattr(service, "dsh_agent_slugs", lambda: ("api_agent", "infra_agent"))
    old_handlers = dict(service._job_handlers)
    yield factory
    service._job_handlers.clear()
    service._job_handlers.update(old_handlers)
    await engine.dispose()


@pytest.mark.asyncio
async def test_policy_defaults_and_disable_survive_restart(isolated_db):
    await service.ensure_learning_policies()
    initial = await service.list_learning_policies()
    assert [(item["agent"], item["enabled"]) for item in initial] == [
        ("api_agent", True), ("infra_agent", True)
    ]
    changed = await service.set_learning_enabled("infra_agent", False, 0)
    assert changed["revision"] == 1
    await service.initialize_skill_evolution()
    assert not await service.learning_enabled("infra_agent")
    with pytest.raises(ValueError, match="changed"):
        await service.set_learning_enabled("infra_agent", True, 0)


@pytest.mark.asyncio
async def test_capture_is_bounded_idempotent_and_enqueues_once(isolated_db, tmp_path: Path, monkeypatch):
    await service.ensure_learning_policies()
    calls = []

    async def handler(_job_id: UUID, _payload: dict):
        calls.append(_payload["execution_id"])
        return {"ok": True}

    service.register_job_handler("extract", handler)
    capture = await dsh_run_capture.DshRunCapture.begin(
        agent="api_agent", thread_id="thread", execution_id="execution-1",
        artifact_dir=tmp_path / "artifacts",
    )
    for index in range(3):
        capture.observe(SimpleNamespace(
            type="tool_result", tool_name="test_tool", session_id=None,
            text=None, usage=None, error=None, raw={"result": f"ok-{index}"},
        ))
    result = await capture.finish(
        session_id="session", outcome="completed", user_input="use the verified route",
        final_text="done", tool_calls=[{"name": "test_tool"}],
    )
    assert result["queued"] is True
    assert len(service._local_jobs) == 1
    await service.wait_for_local_jobs()
    assert calls == ["execution-1"]
    assert "events.jsonl" in (await _capture(isolated_db, "execution-1")).artifact_path
    jobs = (await _rows(isolated_db, SkillEvolutionJob))
    assert len(jobs) == 1 and jobs[0].status == "done"

    duplicate = await dsh_run_capture.DshRunCapture.begin(
        agent="api_agent", thread_id="thread", execution_id="execution-1",
        artifact_dir=tmp_path / "artifacts",
    )
    assert duplicate.enabled is False
    await capture.finish(session_id="session", outcome="cancelled")
    assert len(await _rows(isolated_db, SkillExperienceCapture)) == 1
    assert len(await _rows(isolated_db, SkillEvolutionJob)) == 1


@pytest.mark.asyncio
async def test_cancelled_capture_is_not_promoted_to_extraction(isolated_db, tmp_path: Path):
    await service.ensure_learning_policies()
    capture = await dsh_run_capture.DshRunCapture.begin(
        agent="infra_agent", thread_id="t2", execution_id="execution-2",
        artifact_dir=tmp_path,
    )
    await capture.finish(session_id="s2", outcome="cancelled", error="user cancelled")
    record = await _capture(isolated_db, "execution-2")
    assert record.outcome == "cancelled"
    assert await _rows(isolated_db, SkillEvolutionJob) == []


@pytest.mark.asyncio
async def test_capture_redacts_secret_like_text_and_tool_arguments(isolated_db, tmp_path: Path):
    await service.ensure_learning_policies()
    service.register_job_handler("extract", lambda _id, _payload: _ok())
    capture = await dsh_run_capture.DshRunCapture.begin(
        agent="api_agent", thread_id="secrets", execution_id="execution-secrets",
        artifact_dir=tmp_path,
    )
    capture.observe(SimpleNamespace(
        type="tool_result", tool_name="auth", session_id=None, text=None,
        usage=None, error=None, raw={"password": "sensitive-value"},
    ))
    await capture.finish(
        session_id="session", outcome="completed",
        user_input="api_key=secret-value", final_text="Bearer very-secret-token",
        tool_calls=[{"name": "login", "args": {"authorization": "secret-header"}}],
    )
    record = await _capture(isolated_db, "execution-secrets")
    serialized = str(record.evidence) + "".join(capture._events)
    assert "secret-value" not in serialized
    assert "very-secret-token" not in serialized
    assert "sensitive-value" not in serialized
    assert "secret-header" not in serialized


def test_manifest_hash_tracks_skill_content_not_execution_path(tmp_path: Path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    for root in (first, second):
        (root / "alpha").mkdir(parents=True, exist_ok=True)
        (root / "alpha" / "SKILL.md").write_text("same instructions", encoding="utf-8")
    assert skill_manifest_sha256([first]) == skill_manifest_sha256([second])
    (second / "alpha" / "SKILL.md").write_text("updated instructions", encoding="utf-8")
    assert skill_manifest_sha256([first]) != skill_manifest_sha256([second])


async def _ok():
    return {"ok": True}


async def _capture(factory, execution_id: str) -> SkillExperienceCapture:
    async with factory() as session:
        return (await session.execute(
            select(SkillExperienceCapture).where(
                SkillExperienceCapture.execution_id == execution_id
            )
        )).scalar_one()


async def _rows(factory, model):
    async with factory() as session:
        return list((await session.execute(select(model))).scalars().all())
