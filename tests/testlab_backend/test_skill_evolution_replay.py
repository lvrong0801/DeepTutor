from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.skill_evolution import (
    SkillDeployment,
    SkillEvaluation,
    SkillExperienceCapture,
    SkillRevision,
)
from deeptutor.testlab_backend.services import skill_evolution_replay as replay
from deeptutor.testlab_backend.services import skill_evolution_revisions as revisions


@pytest_asyncio.fixture
async def evaluation_store(monkeypatch, tmp_path: Path):
    groups = tmp_path / "groups"
    (groups / "api").mkdir(parents=True)
    (groups / "perf").mkdir(parents=True)
    monkeypatch.setenv(revisions.DATA_ROOT_ENV, str(tmp_path / "store"))
    monkeypatch.setattr(revisions, "group_dir", lambda group: groups / group)
    monkeypatch.setattr(replay, "group_dir", lambda group: groups / group)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(
            Base.metadata.create_all,
            tables=[
                SkillRevision.__table__, SkillEvaluation.__table__,
                SkillDeployment.__table__, SkillExperienceCapture.__table__,
            ],
        )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(revisions, "async_session_factory", factory)
    monkeypatch.setattr(replay, "async_session_factory", factory)
    yield factory
    await engine.dispose()


async def _candidate():
    return await revisions.stage_revision(
        "api_agent", "case-design", "new",
        revisions.group_dir("api"),
        {"SKILL.md": "---\nname: case-design\ndescription: safer design\n---\nUse verified routes.\n"},
        "verified debugging experience", ["source-1"],
    )


@pytest.mark.asyncio
async def test_frozen_ab_verifies_variant_isolation_and_promotes_only_improvement(
    evaluation_store, monkeypatch,
):
    candidate = await _candidate()
    controls = []
    case_inputs = []

    async def fake_score(agent, cases, control, _runner):
        controls.append(control)
        case_inputs.append([case["input"] for case in cases])
        return [{
            **case,
            "actual_output": "candidate" if control.skill_variant == "candidate" else "baseline",
            "execution_id": control.skill_variant + "-" + uuid4().hex,
            "passed": control.skill_variant == "candidate",
            "metrics": [],
            "error": None,
        } for case in cases]

    async def should_not_run(*_args):
        raise AssertionError("The fake scorer must own fresh runs")

    monkeypatch.setattr(replay, "_score_agents", fake_score)
    result = await replay.evaluate_revision(
        candidate["id"],
        cases=[{"input": "same frozen request", "expected_output": "a verified route"}],
        runner=should_not_run,
    )
    details = await revisions.revision_details(candidate["id"])
    assert result["status"] == "ready"
    assert details["evaluation_summary"]["report"]["candidate_passed"] is True
    assert len(controls) == 2
    assert case_inputs[0] == case_inputs[1]
    for control in controls:
        assert control.origin == "evaluation"
        assert control.learning_enabled is False
        assert control.use_business_tools is False
        assert control.skills_snapshot_root is not None
        assert control.session_home is not None
        assert control.workspace_root is not None
    assert controls[0].session_home != controls[1].session_home


@pytest.mark.asyncio
async def test_blocked_agent_never_spawns_runner(evaluation_store, monkeypatch):
    candidate = await revisions.stage_revision(
        "perf_agent", "load-modeling", "new",
        revisions.group_dir("perf"), {"SKILL.md": "---\nname: load-modeling\ndescription: Model realistic load\n---\nuse verified measurements\n"},
        "lesson", ["source-2"],
    )
    called = False

    async def no_runner(*_args):
        nonlocal called
        called = True
        raise AssertionError("Blocked evaluation must not call DSH")

    result = await replay.evaluate_revision(
        candidate["id"], cases=[{"input": "test"}], runner=no_runner,
    )
    assert result["status"] == "blocked"
    assert called is False


@pytest.mark.asyncio
async def test_default_cases_come_from_prior_execution_not_training_execution(evaluation_store, monkeypatch):
    candidate = await _candidate()
    async with evaluation_store() as session:
        session.add(SkillExperienceCapture(
            execution_id="source-1", agent="api_agent", outcome="completed", status="extracted",
            evidence={
                "user_input": "training request", "final_text": "training response",
                "holdout_cases": [{
                    "input": "independent request", "expected_output": "desired response",
                    "source_execution_id": "previous-execution",
                }],
            },
        ))
        await session.commit()
    inputs = []
    async def fake_score(_agent, cases, control, _runner):
        inputs.append([case["source_execution_id"] for case in cases])
        return [{**case, "actual_output": "ok", "execution_id": uuid4().hex,
                 "passed": True, "metrics": [], "error": None} for case in cases]
    monkeypatch.setattr(replay, "_score_agents", fake_score)
    result = await replay.evaluate_revision(candidate["id"])
    assert inputs == [["previous-execution"], ["previous-execution"]]
    assert result["status"] == "failed"


@pytest.mark.asyncio
async def test_missing_holdout_is_blocked_without_subprocess(evaluation_store):
    candidate = await _candidate()
    result = await replay.evaluate_revision(candidate["id"], cases=[])
    assert result["status"] == "blocked"
    assert "holdout" in result["evaluation_summary"]["reason"]
