"""Durable authorization, operation idempotency and Host delivery evidence."""

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from deeptutor.testlab_backend.models.base import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class DomainRunGrant(Base):
    """A revocable, short-lived grant owned by the Host, not by the model."""

    __tablename__ = "dsh_domain_run_grants"
    __table_args__ = (
        CheckConstraint("length(run_id) > 0 AND length(session_id) > 0", name="chk_dsh_grant_binding"),
        {"comment": "DSH run-scoped authorization; bearer secrets are not stored"},
    )

    id: Mapped[UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    run_id: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    session_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    domain: Mapped[str] = mapped_column(String(32), nullable=False)
    plugin_id: Mapped[str] = mapped_column(String(128), nullable=False)
    project_id: Mapped[UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("projects.id"), index=True, nullable=False)
    user_id: Mapped[UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), index=True, nullable=False)
    operations: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class DomainOperationCall(Base):
    """One canonical operation under a grant; claim and business write commit together."""

    __tablename__ = "dsh_domain_operation_calls"
    __table_args__ = (
        UniqueConstraint("grant_id", "operation", "idempotency_key", name="uq_dsh_operation_idempotency"),
        UniqueConstraint("grant_id", "operation", "request_id", name="uq_dsh_operation_request"),
        CheckConstraint("status IN ('pending', 'committed')", name="chk_dsh_operation_status"),
        {"comment": "Atomic claim and committed result for one Provider operation"},
    )

    id: Mapped[UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid4, comment="Primary idempotency identifier")
    grant_id: Mapped[UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("dsh_domain_run_grants.id"), index=True, nullable=False)
    operation: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    request_id: Mapped[UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    tool_call_id: Mapped[str] = mapped_column(String(256), nullable=False)
    arguments_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    canonical_arguments: Mapped[dict | list] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    result_test_case: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    committed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DomainEventReceipt(Base):
    """Persisted typed envelopes. Receipt is not a fresh database business write."""

    __tablename__ = "dsh_domain_event_receipts"
    __table_args__ = (
        UniqueConstraint("grant_id", "session_id", "domain", "seq", "event_type", name="uq_dsh_event_identity"),
        UniqueConstraint("grant_id", "seq", "tool_call_id", name="uq_dsh_event_call"),
        CheckConstraint("seq >= 0", name="chk_dsh_event_seq"),
        {"comment": "Host acknowledged typed Session events and immutable payload hashes"},
    )

    id: Mapped[UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid4, comment="Primary receipt identifier")
    grant_id: Mapped[UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("dsh_domain_run_grants.id"), index=True, nullable=False)
    run_id: Mapped[str] = mapped_column(String(128), nullable=False)
    session_id: Mapped[str] = mapped_column(String(128), nullable=False)
    domain: Mapped[str] = mapped_column(String(32), nullable=False)
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    tool_call_id: Mapped[str] = mapped_column(String(128), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    envelope: Mapped[dict] = mapped_column(JSONB, nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class DomainBridgeCursor(Base):
    """Host's observed, acknowledged and next persisted-log positions."""

    __tablename__ = "dsh_domain_bridge_cursors"
    __table_args__ = (
        CheckConstraint("latest_observed_seq >= -1 AND ack_seq >= -1 AND next_offset >= 0", name="chk_dsh_cursor_watermarks"),
        {"comment": "Distinct Host delivery watermarks, never a pretended full replay"},
    )

    run_id: Mapped[str] = mapped_column(String(128), ForeignKey("dsh_domain_run_grants.run_id", ondelete="CASCADE"), primary_key=True)
    latest_observed_seq: Mapped[int] = mapped_column(BigInteger, default=-1, nullable=False)
    ack_seq: Mapped[int] = mapped_column(BigInteger, default=-1, nullable=False)
    next_offset: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)
