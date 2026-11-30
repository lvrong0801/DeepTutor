"""Durable records for agent-scoped skill learning and reviewed promotion."""

from datetime import datetime
from uuid import UUID as PyUUID

from sqlalchemy import JSON, Boolean, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, TimestampMixin, UUIDMixin


class SkillLearningPolicy(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "skill_learning_policies"

    agent: Mapped[str] = mapped_column(String(80), unique=True, index=True, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class SkillExperienceCapture(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "skill_experience_captures"

    execution_id: Mapped[str] = mapped_column(String(80), unique=True, index=True, nullable=False)
    agent: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    thread_id: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    dsh_session_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    origin: Mapped[str] = mapped_column(String(24), default="production", nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="capturing", index=True, nullable=False)
    outcome: Mapped[str] = mapped_column(String(24), default="", nullable=False)
    skill_manifest_sha256: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    artifact_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class SkillRevision(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "skill_revisions"
    __table_args__ = (
        UniqueConstraint("agent", "skill_key", "revision_no", name="uq_skill_revision_number"),
        UniqueConstraint("agent", "skill_key", "bundle_sha256", name="uq_skill_revision_content"),
    )

    agent: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    skill_key: Mapped[str] = mapped_column(String(220), index=True, nullable=False)
    revision_no: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_revision_id: Mapped[PyUUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    operation: Mapped[str] = mapped_column(String(16), default="update", nullable=False)
    package_path: Mapped[str] = mapped_column(Text, nullable=False)
    bundle_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="draft", index=True, nullable=False)
    source_execution_ids: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    reason: Mapped[str] = mapped_column(Text, default="", nullable=False)
    diff: Mapped[str] = mapped_column(Text, default="", nullable=False)
    evaluation_summary: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)


class SkillEvaluation(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "skill_evaluations"

    candidate_revision_id: Mapped[PyUUID] = mapped_column(UUID(as_uuid=True), index=True, nullable=False)
    baseline_revision_id: Mapped[PyUUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    frozen_config_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    baseline_execution_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    candidate_execution_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="queued", nullable=False)
    report: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    reason: Mapped[str] = mapped_column(Text, default="", nullable=False)


class SkillDeployment(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "skill_deployments"
    __table_args__ = (UniqueConstraint("agent", "skill_key", name="uq_skill_deployment"),)

    agent: Mapped[str] = mapped_column(String(80), nullable=False)
    skill_key: Mapped[str] = mapped_column(String(220), nullable=False)
    current_revision_id: Mapped[PyUUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    revision: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    live_path: Mapped[str] = mapped_column(Text, nullable=False)
    history: Mapped[list] = mapped_column(JSON, default=list, nullable=False)


class SkillEvolutionJob(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "skill_evolution_jobs"

    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(220), unique=True, nullable=False)
    agent: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(24), default="queued", index=True, nullable=False)
    lease_owner: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    result: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
