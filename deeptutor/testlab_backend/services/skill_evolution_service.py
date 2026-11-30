"""Agent-scoped skill-learning policy and durable background-job coordination."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.models.skill_evolution import (
    SkillEvolutionJob,
    SkillExperienceCapture,
    SkillLearningPolicy,
)

logger = logging.getLogger(__name__)

_JOB_LEASE_SECONDS = 300
_job_handlers: dict[str, Callable[[UUID, dict[str, Any]], Awaitable[dict[str, Any]]]] = {}
_local_jobs: set[asyncio.Task[None]] = set()


def dsh_agent_slugs() -> tuple[str, ...]:
    from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import _ORIGINAL_MODULES

    return tuple(_ORIGINAL_MODULES)


async def ensure_learning_policies() -> None:
    async with async_session_factory() as session:
        existing = set((await session.execute(select(SkillLearningPolicy.agent))).scalars().all())
        missing = [agent for agent in dsh_agent_slugs() if agent not in existing]
        if not missing:
            return
        session.add_all([SkillLearningPolicy(agent=agent, enabled=True) for agent in missing])
        try:
            await session.commit()
        except IntegrityError:
            # Another worker may initialize the same defaults. Existing user
            # choices are intentionally never overwritten by this bootstrap.
            await session.rollback()


async def learning_enabled(agent: str) -> bool:
    async with async_session_factory() as session:
        policy = (await session.execute(
            select(SkillLearningPolicy).where(SkillLearningPolicy.agent == agent)
        )).scalar_one_or_none()
        return bool(policy and policy.enabled)


async def set_learning_enabled(agent: str, enabled: bool, expected_revision: int) -> dict[str, Any]:
    async with async_session_factory() as session:
        policy = (await session.execute(
            select(SkillLearningPolicy).where(SkillLearningPolicy.agent == agent)
        )).scalar_one_or_none()
        if policy is None:
            raise KeyError(f"Unknown DSH agent: {agent}")
        if policy.revision != expected_revision:
            raise ValueError("Learning policy changed; reload before saving")
        if policy.enabled != enabled:
            policy.enabled = enabled
            policy.revision += 1
            await session.commit()
            if not enabled:
                await session.execute(
                    update(SkillEvolutionJob)
                    .where(SkillEvolutionJob.agent == agent, SkillEvolutionJob.status == "queued")
                    .values(status="cancelled", error="Learning disabled before job started")
                )
                await session.commit()
        return {"agent": agent, "enabled": policy.enabled, "revision": policy.revision}


async def list_learning_policies() -> list[dict[str, Any]]:
    async with async_session_factory() as session:
        rows = (await session.execute(select(SkillLearningPolicy))).scalars().all()
        by_agent = {row.agent: row for row in rows}
        return [
            {
                "agent": agent,
                "enabled": bool(by_agent[agent].enabled) if agent in by_agent else False,
                "revision": by_agent[agent].revision if agent in by_agent else 0,
            }
            for agent in dsh_agent_slugs()
        ]


def register_job_handler(
    kind: str,
    handler: Callable[[UUID, dict[str, Any]], Awaitable[dict[str, Any]]],
) -> None:
    _job_handlers[kind] = handler


def _schedule_job(job_id: UUID) -> None:
    task = asyncio.create_task(_process_job(job_id))
    _local_jobs.add(task)
    task.add_done_callback(_local_jobs.discard)


async def enqueue_job(
    kind: str,
    *,
    agent: str,
    idempotency_key: str,
    payload: dict[str, Any] | None = None,
) -> SkillEvolutionJob:
    async with async_session_factory() as session:
        job = SkillEvolutionJob(
            kind=kind,
            agent=agent,
            idempotency_key=idempotency_key,
            payload=payload or {},
        )
        session.add(job)
        try:
            await session.commit()
            await session.refresh(job)
        except IntegrityError:
            await session.rollback()
            job = (await session.execute(
                select(SkillEvolutionJob).where(SkillEvolutionJob.idempotency_key == idempotency_key)
            )).scalar_one()
        should_start = job.status == "queued" and await learning_enabled(agent)
        job_id = job.id
    if should_start:
        _schedule_job(job_id)
    return job


async def _claim_job(job_id: UUID, owner: str) -> dict[str, Any] | None:
    now = datetime.now(UTC)
    async with async_session_factory() as session:
        result = await session.execute(
            update(SkillEvolutionJob)
            .where(
                SkillEvolutionJob.id == job_id,
                SkillEvolutionJob.status.in_(["queued", "running"]),
                (SkillEvolutionJob.lease_until.is_(None)) | (SkillEvolutionJob.lease_until <= now),
            )
            .values(
                status="running",
                lease_owner=owner,
                lease_until=now + timedelta(seconds=_JOB_LEASE_SECONDS),
                attempts=SkillEvolutionJob.attempts + 1,
            )
        )
        if result.rowcount != 1:
            current = await session.get(SkillEvolutionJob, job_id)
            logger.warning(
                "Skill evolution job claim rejected: id=%s status=%s lease_until=%r now=%r rowcount=%s",
                job_id, current.status if current else None,
                current.lease_until if current else None, now, result.rowcount,
            )
            await session.rollback()
            return None
        await session.commit()
        job = await session.get(SkillEvolutionJob, job_id)
        return dict(job.payload) if job else None


async def _process_job(job_id: UUID) -> None:
    owner = uuid4().hex
    payload = await _claim_job(job_id, owner)
    if payload is None:
        return
    try:
        async with async_session_factory() as session:
            job = await session.get(SkillEvolutionJob, job_id)
            if job is None or job.kind not in _job_handlers:
                raise ValueError("Job is missing or no handler is registered")
            kind = job.kind
            agent = job.agent or ""
        if agent and not await learning_enabled(agent):
            raise ValueError("Learning is disabled for this agent")
        result = await _job_handlers[kind](job_id, payload)
        async with async_session_factory() as session:
            completion = await session.execute(
                update(SkillEvolutionJob)
                .where(SkillEvolutionJob.id == job_id, SkillEvolutionJob.lease_owner == owner)
                .values(status="done", result=result, error=None, lease_until=None)
            )
            if completion.rowcount != 1:
                actual = await session.get(SkillEvolutionJob, job_id)
                raise RuntimeError(
                    "Job completion lost ownership before commit: "
                    f"status={actual.status if actual else None} "
                    f"owner={actual.lease_owner if actual else None} expected={owner}"
                )
            await session.commit()
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.exception("Skill evolution job %s failed", job_id)
        async with async_session_factory() as session:
            await session.execute(
                update(SkillEvolutionJob)
                .where(SkillEvolutionJob.id == job_id, SkillEvolutionJob.lease_owner == owner)
                .values(status="error", error=str(exc)[:2000], lease_until=None)
            )
            await session.commit()


async def initialize_skill_evolution() -> None:
    from deeptutor.testlab_backend.services.skill_evolution_extractor import (
        ensure_extractor_registered,
    )

    ensure_extractor_registered()
    from deeptutor.testlab_backend.services.skill_evolution_replay import (
        ensure_evaluation_registered,
    )

    ensure_evaluation_registered()
    await ensure_learning_policies()
    async with async_session_factory() as session:
        await session.execute(
            update(SkillExperienceCapture)
            .where(SkillExperienceCapture.status == "capturing")
            .values(status="interrupted", error="Application restarted before capture finished")
        )
        jobs = (await session.execute(
            select(SkillEvolutionJob).where(SkillEvolutionJob.status == "running")
        )).scalars().all()
        for job in jobs:
            # Extraction is idempotent by content/evidence hashes. Evaluations
            # are never replayed automatically after an interrupted run.
            job.status = "queued" if job.kind == "extract" else "interrupted"
            job.lease_owner = ""
            job.lease_until = None
        queued_ids = list((await session.execute(
            select(SkillEvolutionJob.id).where(SkillEvolutionJob.status == "queued")
        )).scalars().all())
        await session.commit()
    for job_id in queued_ids:
        _schedule_job(job_id)


async def wait_for_local_jobs() -> None:
    """Drain current-process jobs for focused requests and tests."""
    while _local_jobs:
        await asyncio.gather(*tuple(_local_jobs))
