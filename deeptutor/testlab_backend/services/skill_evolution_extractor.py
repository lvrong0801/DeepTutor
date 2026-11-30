"""Turn bounded DSH evidence into deduplicated, agent-local Skill revisions."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from sqlalchemy import select

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.models.skill_evolution import SkillExperienceCapture
from deeptutor.testlab_backend.services.skill_registry import agent_spec

_NAME = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
_JSON_SCHEMA = """Return one JSON object only:
{"decision":"discard|create|update","skill_name":"lowercase-hyphen-name","reason":"...",
"passing_check":"...","failure_pattern":"...","dead_end":"...",
"skill_markdown":"complete SKILL.md when decision is create, otherwise a requested change summary"}
All of reason, passing_check, failure_pattern and dead_end are required to create or update.
"""

ProposalProvider = Callable[[str], Awaitable[dict[str, Any]]]


def _json_object(content: Any) -> dict[str, Any]:
    if isinstance(content, list):
        content = "\n".join(
            str(part.get("text", "")) if isinstance(part, dict) else str(part)
            for part in content
        )
    text = str(content or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.DOTALL).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        decoder = json.JSONDecoder()
        for index, char in enumerate(text):
            if char != "{":
                continue
            try:
                value, _ = decoder.raw_decode(text[index:])
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                return value
        raise ValueError("Extractor returned no valid JSON object")


async def _model_proposal(prompt: str) -> dict[str, Any]:
    from deeptutor.testlab_backend.core.llms import get_text_model

    response = await get_text_model().ainvoke(prompt)
    return _json_object(response.content)


_provider: ProposalProvider = _model_proposal


def set_proposal_provider(provider: ProposalProvider) -> None:
    global _provider
    _provider = provider


def _skill_manifest(agent: str) -> dict[str, str]:
    spec = agent_spec(agent)
    if spec is None:
        raise KeyError(f"Unknown DSH agent: {agent}")
    from deeptutor.testlab_backend.services.skill_registry import list_agent_skills

    result: dict[str, str] = {}
    for item in list_agent_skills(agent):
        name = item["name"]
        if name == "skill-evolver" or not item.get("enabled", True):
            continue
        result[name] = str(item.get("description") or "")
    return result


def _holdout_cases(capture: SkillExperienceCapture) -> list[dict[str, str]]:
    return list((capture.evidence or {}).get("holdout_cases") or [])


def _validate_proposal(proposal: dict[str, Any]) -> tuple[str, str]:
    decision = str(proposal.get("decision") or "discard")
    name = str(proposal.get("skill_name") or "").lower()
    if decision not in {"discard", "create", "update"}:
        raise ValueError("Unknown skill extraction decision")
    if decision == "discard":
        return decision, name
    if not _NAME.fullmatch(name) or name == "skill-evolver":
        raise ValueError("Extractor selected an invalid or protected skill name")
    for field in ("reason", "passing_check", "failure_pattern", "dead_end"):
        if not str(proposal.get(field) or "").strip():
            raise ValueError(f"Extractor omitted required evidence: {field}")
    return decision, name


async def _extract_job_impl(_job_id: UUID, payload: dict[str, Any]) -> dict[str, Any]:
    from deeptutor.testlab_backend.services.skill_evolution_revisions import stage_revision

    execution_id = str(payload["execution_id"])
    async with async_session_factory() as session:
        capture = (await session.execute(
            select(SkillExperienceCapture).where(
                SkillExperienceCapture.execution_id == execution_id
            )
        )).scalar_one()
        if capture.origin != "production":
            return {"discarded": True, "reason": "Non-production execution"}
        if capture.status not in {"captured", "extracting"}:
            return {"discarded": True, "reason": f"Invalid capture state: {capture.status}"}
        agent = capture.agent
        capture.status = "extracting"
        await session.commit()
        evidence = dict(capture.evidence or {})
        prior = (await session.execute(
            select(SkillExperienceCapture)
            .where(
                SkillExperienceCapture.agent == agent,
                SkillExperienceCapture.execution_id != execution_id,
                SkillExperienceCapture.outcome == "completed",
            )
            .order_by(SkillExperienceCapture.created_at.desc())
            .limit(4)
        )).scalars().all()

    # These previous runs never include the capture used to propose this edit.
    holdout_cases = [
        {
            "input": str((item.evidence or {}).get("user_input") or "")[:4000],
            "expected_output": str((item.evidence or {}).get("final_text") or "")[:8000],
            "source_execution_id": item.execution_id,
        }
        for item in prior
        if (item.evidence or {}).get("user_input")
    ]
    source = {
        "execution_id": execution_id,
        "user_input": str(evidence.get("user_input") or ""),
        "final_text": str(evidence.get("final_text") or ""),
        "tool_calls": list(evidence.get("tool_calls") or []),
        "manual_notes": list(evidence.get("manual_notes") or []),
        "outcome": capture.outcome,
    }
    manifest = _skill_manifest(agent)
    proposal = await _provider(
        "You are the skill-learning extractor for one specific DeepTutor Agent. "
        f"The trusted current agent is {agent}. Never name another agent.\n"
        "Learn only from the supplied evidence. Require a passing check, a named failure "
        "pattern and a ruled-out dead end. Prefer updating a matching existing skill. "
        "Do not propose editing the shared skill-evolver. Never include credential values.\n"
        + _JSON_SCHEMA
        + f"\nAvailable current skills (name and description only):\n{json.dumps(manifest, ensure_ascii=False)}"
        + f"\nEvidence:\n{json.dumps(source, ensure_ascii=False, default=str)}"
    )
    decision, name = _validate_proposal(proposal)
    if decision == "discard":
        async with async_session_factory() as session:
            row = await session.get(SkillExperienceCapture, capture.id)
            row.status = "discarded"
            await session.commit()
        return {"discarded": True}
    if decision == "update":
        if name not in manifest:
            raise ValueError("Extractor selected a skill outside this Agent's current scope")
        source_text = (await _read_current_source(agent, name))
        update_prompt = (
            "Rewrite the complete SKILL.md for the same Agent using the reviewed extraction. "
            "Preserve the correct frontmatter name, valuable instructions and resource links. "
            "Return only the complete Markdown document, not JSON. Do not invent tools or secrets.\n"
            f"Extraction:\n{json.dumps(proposal, ensure_ascii=False)}\n"
            f"Current SKILL.md:\n{source_text}"
        )
        if _provider is _model_proposal:
            from deeptutor.testlab_backend.core.llms import get_text_model

            response = await get_text_model().ainvoke(update_prompt)
            candidate_markdown = str(response.content or "")
        else:
            response = await _provider(update_prompt)
            candidate_markdown = str(response.get("skill_markdown") or "")
    else:
        candidate_markdown = str(proposal.get("skill_markdown") or "")
    if not candidate_markdown.strip():
        raise ValueError("Extractor produced an empty candidate")
    spec = agent_spec(agent)
    assert spec is not None
    from deeptutor.testlab_backend.services.skill_registry import group_dir

    candidate = await stage_revision(
        agent,
        name,
        "new" if decision == "create" else decision,
        group_dir(spec.group),
        {"SKILL.md": candidate_markdown},
        str(proposal["reason"]),
        [execution_id],
    )
    async with async_session_factory() as session:
        row = await session.get(SkillExperienceCapture, capture.id)
        row.status = "extracted"
        row.evidence = {
            **dict(row.evidence or {}),
            "candidate_revision_id": candidate["id"],
            "holdout_cases": holdout_cases,
        }
        await session.commit()
    return {"candidate_id": candidate["id"], "holdout_case_count": len(holdout_cases)}


async def _read_current_source(agent: str, skill_name: str) -> str:
    # The read tool derives scope from its own trusted process environment;
    # offline extraction uses the explicit registry lookup instead.
    spec = agent_spec(agent)
    if spec is None:
        raise KeyError(f"Unknown DSH agent: {agent}")
    from deeptutor.testlab_backend.services.skill_registry import group_dir, read_disabled_names

    if skill_name in read_disabled_names(spec.group):
        raise ValueError("Cannot update a skill disabled for this Agent")
    root = group_dir(spec.group)
    path = root / skill_name / "SKILL.md"
    if not path.is_file():
        raise FileNotFoundError(f"Current source Skill is missing: {skill_name}")
    return path.read_text(encoding="utf-8")


async def _extract_job(job_id: UUID, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        return await _extract_job_impl(job_id, payload)
    except Exception as exc:
        execution_id = str(payload.get("execution_id") or "")
        if execution_id:
            async with async_session_factory() as session:
                record = (await session.execute(
                    select(SkillExperienceCapture).where(
                        SkillExperienceCapture.execution_id == execution_id
                    )
                )).scalar_one_or_none()
                if record is not None:
                    record.status = "error"
                    record.error = str(exc)[:2000]
                    await session.commit()
        raise


def ensure_extractor_registered() -> None:
    from deeptutor.testlab_backend.services.skill_evolution_service import (
        _job_handlers,
        register_job_handler,
    )

    if "extract" not in _job_handlers:
        register_job_handler("extract", _extract_job)
