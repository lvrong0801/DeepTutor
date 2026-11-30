"""Bounded, one-shot evidence capture shared by both DSH runner surfaces."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.models.skill_evolution import SkillExperienceCapture
from deeptutor.testlab_backend.services.skill_evolution_service import (
    enqueue_job,
    learning_enabled,
)

logger = logging.getLogger(__name__)

_MAX_EVENTS = 4000
_MAX_EVENT_CHARS = 48_000
_MAX_TOTAL_CHARS = 5_000_000
_SECRET_FIELD = re.compile(r"(?i)(password|passwd|secret|api.?key|authorization|token)")
_SECRET_ASSIGNED = re.compile(
    r"(?i)(api[_-]?key|password|passwd|secret|authorization|token)\s*[:=]\s*[^,\s;\"'\n]+"
)
_BEARER = re.compile(r"(?i)Bearer\s+[A-Za-z0-9._~+\-/=]{8,}")


def _redact_text(value: str) -> str:
    value = _SECRET_ASSIGNED.sub(r"\1=[REDACTED]", value)
    return _BEARER.sub("Bearer [REDACTED]", value)


def _redact_value(value: Any, key: str = "") -> Any:
    if key and _SECRET_FIELD.search(key):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(name): _redact_value(item, str(name)) for name, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_value(item) for item in value]
    if isinstance(value, str):
        return _redact_text(value)
    return value


def _bounded_json(value: Any) -> tuple[str, bool]:
    text = json.dumps(_redact_value(value), ensure_ascii=False, default=str)
    if len(text) > _MAX_EVENT_CHARS:
        return text[:_MAX_EVENT_CHARS] + "…[truncated]", True
    return text, False


@dataclass
class DshRunCapture:
    agent: str
    thread_id: str
    execution_id: str
    artifact_dir: Path
    origin: str = "production"
    enabled: bool = False
    skill_manifest_sha256: str = ""
    _events: list[str] = field(default_factory=list)
    _total_chars: int = 0
    _truncated: bool = False
    _finished: bool = False

    @classmethod
    async def begin(
        cls,
        *,
        agent: str,
        thread_id: str,
        execution_id: str,
        artifact_dir: Path,
        origin: str = "production",
        skill_manifest_sha256: str = "",
    ) -> DshRunCapture:
        capture = cls(
            agent=agent,
            thread_id=thread_id,
            execution_id=execution_id,
            artifact_dir=artifact_dir,
            origin=origin,
            skill_manifest_sha256=skill_manifest_sha256,
        )
        if origin != "production" or not await learning_enabled(agent):
            return capture
        async with async_session_factory() as session:
            existing = (await session.execute(
                select(SkillExperienceCapture).where(
                    SkillExperienceCapture.execution_id == execution_id
                )
            )).scalar_one_or_none()
            if existing is not None:
                return capture
            session.add(SkillExperienceCapture(
                execution_id=execution_id,
                agent=agent,
                thread_id=thread_id,
                origin=origin,
                skill_manifest_sha256=skill_manifest_sha256,
                evidence={
                    "redaction_version": 2,
                    "config_hashes": {"skill_manifest": skill_manifest_sha256},
                },
            ))
            await session.commit()
        capture.enabled = True
        return capture

    def observe(self, event: Any) -> None:
        if not self.enabled or self._finished:
            return
        if len(self._events) >= _MAX_EVENTS or self._total_chars >= _MAX_TOTAL_CHARS:
            self._truncated = True
            return
        raw = dict(getattr(event, "raw", {}) or {})
        if getattr(event, "session_id", None):
            raw.setdefault("sessionId", event.session_id)
        text, truncated = _bounded_json({
            "type": getattr(event, "type", "unknown"),
            "tool_name": getattr(event, "tool_name", None),
            "text": getattr(event, "text", None),
            "usage": getattr(event, "usage", None),
            "error": getattr(event, "error", None),
            "raw": raw,
        })
        self._truncated = self._truncated or truncated
        remaining = _MAX_TOTAL_CHARS - self._total_chars
        if len(text) > remaining:
            text = text[:remaining]
            self._truncated = True
        self._events.append(text)
        self._total_chars += len(text) + 1

    async def finish(
        self,
        *,
        session_id: str = "",
        outcome: str,
        error: str | None = None,
        user_input: str = "",
        final_text: str = "",
        tool_calls: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if not self.enabled or self._finished:
            return {"execution_id": self.execution_id, "enabled": self.enabled, "queued": False}
        self._finished = True
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        events_path = self.artifact_dir / "events.jsonl"
        temporary = self.artifact_dir / ".events.jsonl.tmp"
        payload = "\n".join(self._events)
        if self._truncated:
            payload += ("\n" if payload else "") + json.dumps(
                {"type": "capture_truncated", "reason": "Event or size limit reached"},
                ensure_ascii=False,
            )
        temporary.write_text(payload + ("\n" if payload else ""), encoding="utf-8")
        temporary.replace(events_path)
        summary = {
            "execution_id": self.execution_id,
            "outcome": outcome,
            "event_count": len(self._events),
            "truncated": self._truncated,
            "session_id": session_id,
        }
        async with async_session_factory() as session:
            record = (await session.execute(
                select(SkillExperienceCapture).where(
                    SkillExperienceCapture.execution_id == self.execution_id
                )
            )).scalar_one()
            record.dsh_session_id = session_id or None
            record.status = "captured"
            record.outcome = outcome
            record.error = _redact_text(error or "")[:2000] or None
            record.artifact_path = str(events_path)
            record.evidence = {
                **dict(record.evidence or {}),
                "user_input": _redact_text(user_input)[:16_000],
                "final_text": _redact_text(final_text)[:24_000],
                "tool_calls": _redact_value((tool_calls or [])[:500]),
                "event_count": len(self._events),
                "truncated": self._truncated,
                "redaction_version": 2,
            }
            await session.commit()
        if outcome != "completed":
            return {**summary, "enabled": True, "queued": False}
        job = await enqueue_job(
            "extract",
            agent=self.agent,
            idempotency_key=f"extract:{self.execution_id}",
            payload={"execution_id": self.execution_id, "agent": self.agent},
        )
        return {**summary, "enabled": True, "queued": job.status == "queued"}


async def annotate_experience(execution_id: str, note: str) -> dict[str, Any]:
    note = _redact_text(note.strip())
    if not note:
        raise ValueError("Experience note cannot be empty")
    async with async_session_factory() as session:
        record = (await session.execute(
            select(SkillExperienceCapture)
            .where(SkillExperienceCapture.execution_id == execution_id)
            .with_for_update()
        )).scalar_one_or_none()
        if record is None:
            raise KeyError("Current execution is not being captured")
        evidence = dict(record.evidence or {})
        notes = list(evidence.get("manual_notes") or [])
        if note not in notes:
            notes.append(note[:4000])
        evidence["manual_notes"] = notes[-20:]
        evidence["explicit_capture_requested"] = True
        record.evidence = evidence
        await session.commit()
        return {"execution_id": execution_id, "captured": True}
