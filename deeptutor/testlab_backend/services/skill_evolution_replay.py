"""Frozen-case, fresh-process evaluation for agent-local Skill revisions."""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select

from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import DshRunControl
from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.models.skill_evolution import (
    SkillExperienceCapture,
    SkillRevision,
)
from deeptutor.testlab_backend.services.skill_evolution_revisions import (
    RevisionConflictError,
    RevisionNotFoundError,
    record_evaluation_result,
)
from deeptutor.testlab_backend.services.skill_evolution_service import enqueue_job
from deeptutor.testlab_backend.services.skill_registry import agent_spec, group_dir

_ALLOWED_AGENTS = {"testcase_generator_agent", "api_agent"}
FreshRunner = Callable[[str, dict[str, Any], DshRunControl, str], Awaitable[dict[str, Any]]]


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def _safe_cases(cases: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    result = []
    seen = set()
    for case in cases:
        if not isinstance(case, dict) or not str(case.get("input") or "").strip():
            raise ValueError("Each frozen case requires a non-empty input")
        source = str(case.get("source_execution_id") or case.get("id") or case["input"])
        if source in seen:
            continue
        seen.add(source)
        result.append({
            "input": str(case["input"]),
            "expected_output": str(case.get("expected_output") or ""),
            "source_execution_id": source,
            "requires_tools": bool(case.get("requires_tools")),
        })
    return result


async def _default_cases(revision: SkillRevision) -> list[dict[str, Any]]:
    cases = []
    async with async_session_factory() as session:
        for execution_id in revision.source_execution_ids:
            row = (await session.execute(
                select(SkillExperienceCapture).where(
                    SkillExperienceCapture.execution_id == execution_id,
                    SkillExperienceCapture.agent == revision.agent,
                )
            )).scalar_one_or_none()
            if row:
                cases.extend((row.evidence or {}).get("holdout_cases") or [])
    return _safe_cases(cases)


async def queue_evaluation(revision_id: str, cases: Sequence[dict[str, Any]] | None = None) -> dict[str, Any]:
    async with async_session_factory() as session:
        revision = await session.get(SkillRevision, UUID(revision_id))
        if revision is None:
            raise RevisionNotFoundError("Skill revision does not exist")
        agent = revision.agent
        source_hash = revision.bundle_sha256
    frozen_cases = _safe_cases(cases) if cases is not None else None
    job = await enqueue_job(
        "evaluate",
        agent=agent,
        idempotency_key=f"evaluate:{source_hash}:{_hash(frozen_cases)}",
        payload={"revision_id": str(revision_id), "cases": frozen_cases},
    )
    return {"job_id": str(job.id), "status": job.status}


async def _fresh_dsh_run(
    agent: str,
    case: dict[str, Any],
    control: DshRunControl,
    thread_id: str,
) -> dict[str, Any]:
    from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import make_dsh_agent_for

    async with make_dsh_agent_for(agent, run_control=control) as graph:
        response = await graph.ainvoke(
            {"messages": [{"role": "user", "content": case["input"]}]},
            config={
                "configurable": {"thread_id": thread_id},
                "metadata": {"enable_rag": "0", "skill_evolution_evaluation": True},
            },
        )
    messages = list(response.get("messages") or [])
    if not messages:
        raise RuntimeError("DSH evaluation returned no message")
    message = messages[-1]
    meta = message.additional_kwargs.get("dsh_meta") or {}
    return {
        "actual_output": str(message.content or ""),
        "execution_id": meta.get("execution_id") or control.skills_snapshot_root.name,
        "error": meta.get("dsh_error"),
    }


async def _score_agents(
    agent: str,
    cases: list[dict[str, Any]],
    control: DshRunControl,
    runner: FreshRunner,
) -> list[dict[str, Any]]:
    outputs = []
    for case in cases:
        outputs.append(await runner(agent, case, control, uuid4().hex))
    from deeptutor.testlab_backend.services.quality_eval.runner import run_quality_eval
    from deeptutor.testlab_backend.services.quality_eval.schemas import GoldenCase, QualityEvalRequest
    from deeptutor.testlab_backend.config.settings import settings

    golden = [
        GoldenCase(
            input=case["input"],
            actual_output=output["actual_output"],
            expected_output=case["expected_output"] or None,
        )
        for case, output in zip(cases, outputs, strict=True)
    ]
    evaluated = await run_quality_eval(
        golden,
        QualityEvalRequest(
            metrics=["GEval"],
            geval_name=f"{agent} skill evolution",
            geval_criteria=(
                "Whether the response completes the requested test workflow accurately, "
                "faithfully and with actionable output, without invented results."
            ),
            log_to_mlflow=False,
        ),
        settings,
    )
    return [
        {
            **case,
            "actual_output": output["actual_output"],
            "execution_id": output["execution_id"],
            "passed": bool(case_result.overall_passed),
            "metrics": [metric.model_dump() for metric in case_result.metrics],
            "error": output.get("error"),
        }
        for case, output, case_result in zip(cases, outputs, evaluated.cases, strict=True)
    ]


def _copy_group(source: Path, target: Path) -> None:
    if any(path.is_symlink() for path in [source, *source.rglob("*")]):
        raise ValueError("Skill source contains a symlink; evaluation snapshot rejected")
    shutil.copytree(source, target)


def _variant_root(root: Path, group: str, revision: SkillRevision, package: Path | None) -> Path:
    target = root / "variants" / uuid4().hex / group
    target.parent.mkdir(parents=True, exist_ok=True)
    _copy_group(group_dir(group), target)
    skill_root = target / revision.skill_key
    if skill_root.exists():
        shutil.rmtree(skill_root)
    if package is not None:
        shutil.copytree(package, skill_root)
    return target.parent


async def evaluate_revision(
    revision_id: str,
    *,
    cases: Sequence[dict[str, Any]] | None = None,
    runner: FreshRunner = _fresh_dsh_run,
) -> dict[str, Any]:
    async with async_session_factory() as session:
        revision = await session.get(SkillRevision, UUID(revision_id))
        if revision is None:
            raise RevisionNotFoundError("Skill revision does not exist")
        if revision.status not in {"draft", "ready", "failed", "blocked", "error"}:
            raise RevisionConflictError(f"Revision cannot be evaluated in state {revision.status}")
        agent = revision.agent
        package_path = Path(revision.package_path)
        parent_id = revision.parent_revision_id
        baseline_package = None
        if parent_id:
            parent = await session.get(SkillRevision, parent_id)
            if parent is None:
                raise RevisionConflictError("The baseline revision is missing")
            baseline_package = Path(parent.package_path)
        else:
            baseline_package = Path(revision.package_path).parent / "baseline"
        revision.status = "evaluating"
        await session.commit()

    spec = agent_spec(agent)
    if spec is None:
        raise RevisionConflictError("Unknown evaluation Agent")
    if agent not in _ALLOWED_AGENTS:
        return await record_evaluation_result(
            revision_id, "blocked", {"agent": agent},
            reason="No side-effect-free DSH replay adapter is available for this Agent",
        )
    frozen_cases = _safe_cases(cases) if cases is not None else await _default_cases(revision)
    if not frozen_cases:
        return await record_evaluation_result(
            revision_id, "blocked", {"agent": agent},
            reason="No independent holdout cases are available for this candidate",
        )
    if any(case["requires_tools"] for case in frozen_cases):
        return await record_evaluation_result(
            revision_id, "blocked", {"cases": frozen_cases},
            reason="Tool-dependent cases need an approved mock/fixture before replay",
        )

    root = Path(__file__).resolve().parents[3] / "data" / "skill_evolution" / "evaluations" / uuid4().hex
    frozen_config = {
        "revision_id": revision_id,
        "baseline_bundle": str(baseline_package),
        "candidate_bundle": revision.bundle_sha256,
        "cases": frozen_cases,
        "business_tools": False,
        "rubric": "fresh DSH output + isolated GEval",
    }
    try:
        baseline_root = _variant_root(root, spec.group, revision, baseline_package)
        candidate_root = _variant_root(root, spec.group, revision, package_path)
        baseline_cases = await _score_agents(
            agent, frozen_cases,
            DshRunControl(
                origin="evaluation", skill_variant="baseline", learning_enabled=False,
                skills_snapshot_root=baseline_root,
                session_home=root / "baseline-home", workspace_root=root / "baseline-workspace",
                use_business_tools=False,
            ), runner,
        )
        candidate_cases = await _score_agents(
            agent, frozen_cases,
            DshRunControl(
                origin="evaluation", skill_variant="candidate", learning_enabled=False,
                skills_snapshot_root=candidate_root,
                session_home=root / "candidate-home", workspace_root=root / "candidate-workspace",
                use_business_tools=False,
            ), runner,
        )
        baseline_pass = all(case["passed"] for case in baseline_cases)
        candidate_pass = all(case["passed"] for case in candidate_cases)
        improved = candidate_pass and not baseline_pass
        report = {
            "baseline_cases": baseline_cases,
            "candidate_cases": candidate_cases,
            "frozen_config_sha256": _hash(frozen_config),
            "baseline_passed": baseline_pass,
            "candidate_passed": candidate_pass,
        }
        return await record_evaluation_result(
            revision_id, "pass" if improved else "fail", report,
            reason="Candidate improves the frozen target cases" if improved else "Candidate did not improve the frozen baseline outcome",
            baseline_revision_id=parent_id,
            frozen_config_sha256=report["frozen_config_sha256"],
        )
    except Exception as exc:
        return await record_evaluation_result(
            revision_id, "error", {"frozen_config_sha256": _hash(frozen_config)},
            reason=str(exc)[:2000], baseline_revision_id=parent_id,
            frozen_config_sha256=_hash(frozen_config),
        )


async def _evaluation_job(_job_id: UUID, payload: dict[str, Any]) -> dict[str, Any]:
    return await evaluate_revision(str(payload["revision_id"]), cases=payload.get("cases"))


def ensure_evaluation_registered() -> None:
    from deeptutor.testlab_backend.services.skill_evolution_service import (
        _job_handlers,
        register_job_handler,
    )

    if "evaluate" not in _job_handlers:
        register_job_handler("evaluate", _evaluation_job)
