from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.skill_evolution import (
    SkillDeployment,
    SkillEvaluation,
    SkillExperienceCapture,
    SkillRevision,
)
from deeptutor.testlab_backend.services import skill_evolution_extractor as extractor
from deeptutor.testlab_backend.services import skill_evolution_revisions as revisions
from deeptutor.testlab_backend.services import skill_registry


@pytest_asyncio.fixture
async def extraction_store(monkeypatch, tmp_path: Path):
    groups = tmp_path / "groups"
    (groups / "api").mkdir(parents=True)
    (groups / "perf").mkdir(parents=True)
    monkeypatch.setenv(revisions.DATA_ROOT_ENV, str(tmp_path / "store"))
    monkeypatch.setattr(revisions, "group_dir", lambda group: groups / group)
    monkeypatch.setattr(skill_registry, "group_dir", lambda group: groups / group)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(
            Base.metadata.create_all,
            tables=[
                SkillRevision.__table__, SkillDeployment.__table__,
                SkillEvaluation.__table__, SkillExperienceCapture.__table__,
            ],
        )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(extractor, "async_session_factory", factory)
    monkeypatch.setattr(revisions, "async_session_factory", factory)
    async with factory() as session:
        session.add(SkillExperienceCapture(
            execution_id="source-1", agent="api_agent", outcome="completed", status="captured",
            evidence={"user_input": "A complex debugging path", "final_text": "fixed",
                      "manual_notes": ["user requested capture"], "tool_calls": [{"name": "verify"}]},
        ))
        session.add(SkillExperienceCapture(
            execution_id="earlier", agent="api_agent", outcome="completed", status="captured",
            evidence={"user_input": "earlier task", "final_text": "earlier result"},
        ))
        await session.commit()
    yield factory
    await engine.dispose()


@pytest.mark.asyncio
async def test_extractor_creates_new_agent_scoped_candidate_and_isolates_holdout(extraction_store):
    async def provider(_prompt):
        return {
            "decision": "create", "skill_name": "verified-deploy", "reason": "reusable golden path",
            "passing_check": "pytest passed", "failure_pattern": "wrong working directory",
            "dead_end": "running from repository root",
            "skill_markdown": "---\nname: verified-deploy\ndescription: verified deployment path\n---\nUse the tested directory.\n",
        }

    extractor.set_proposal_provider(provider)
    result = await extractor._extract_job(uuid4(), {"execution_id": "source-1"})
    assert result["holdout_case_count"] == 1
    details = await revisions.revision_details(result["candidate_id"])
    assert details["operation"] == "new"
    assert details["agent"] == "api_agent"
    async with extraction_store() as session:
        current = (await session.execute(
            select(SkillExperienceCapture).where(SkillExperienceCapture.execution_id == "source-1")
        )).scalar_one()
        assert current.status == "extracted"
        assert current.evidence["holdout_cases"][0]["source_execution_id"] == "earlier"
        assert current.evidence["holdout_cases"][0]["source_execution_id"] != "source-1"
    assert await revisions.list_revisions("perf_agent") == []


@pytest.mark.asyncio
async def test_discarded_experience_creates_no_revision(extraction_store):
    extractor.set_proposal_provider(lambda _prompt: _discard())
    result = await extractor._extract_job(uuid4(), {"execution_id": "source-1"})
    assert result["discarded"] is True
    assert await revisions.list_revisions("api_agent") == []
    async with extraction_store() as session:
        row = (await session.execute(
            select(SkillExperienceCapture).where(SkillExperienceCapture.execution_id == "source-1")
        )).scalar_one()
        assert row.status == "discarded"


async def _discard():
    return {"decision": "discard"}


@pytest.mark.asyncio
async def test_invalid_extraction_marks_capture_error(extraction_store):
    async def provider(_prompt):
        return {
            "decision": "create", "skill_name": "unsafe-skill", "reason": "incomplete",
            "passing_check": "", "failure_pattern": "not enough", "dead_end": "none",
        }

    extractor.set_proposal_provider(provider)
    with pytest.raises(ValueError, match="required evidence"):
        await extractor._extract_job(uuid4(), {"execution_id": "source-1"})
    async with extraction_store() as session:
        row = (await session.execute(
            select(SkillExperienceCapture).where(SkillExperienceCapture.execution_id == "source-1")
        )).scalar_one()
        assert row.status == "error"
