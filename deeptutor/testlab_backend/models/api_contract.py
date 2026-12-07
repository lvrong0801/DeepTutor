"""Versioned API specifications, contract checks and authorized exploration runs."""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from deeptutor.testlab_backend.models.base import Base, TimestampMixin, UUIDMixin


class APISpecVersion(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "api_spec_versions"
    __table_args__ = (
        UniqueConstraint("project_id", "content_hash", "state", "import_id", name="uq_api_spec_version_content"),
        {"comment": "完整 OpenAPI 修订及已确认基线"},
    )

    project_id: Mapped[UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    content_hash: Mapped[str] = mapped_column(String(64))
    spec: Mapped[dict] = mapped_column(JSONB)
    source: Mapped[str] = mapped_column(String(32), default="openapi")
    state: Mapped[str] = mapped_column(String(32), default="confirmed", index=True)
    import_id: Mapped[UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True, index=True)
    contract_check: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_by: Mapped[UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)


class APIContractApproval(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "api_contract_approvals"
    __table_args__ = {"comment": "限定规格摘要和操作的破坏性变更审批"}

    project_id: Mapped[UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    spec_hash: Mapped[str] = mapped_column(String(64), index=True)
    operation: Mapped[str] = mapped_column(String(2080))
    change_key: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    base_version_id: Mapped[UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    revision_version_id: Mapped[UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    reason: Mapped[str] = mapped_column(Text)
    approved_by: Mapped[UUID] = mapped_column(UUID(as_uuid=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class APIContractExplorationRun(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "api_contract_exploration_runs"
    __table_args__ = {"comment": "明确环境、数据集、白名单和预算的契约探索运行"}

    project_id: Mapped[UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    spec_version_id: Mapped[UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("api_spec_versions.id", ondelete="RESTRICT"), index=True
    )
    environment: Mapped[str] = mapped_column(String(256))
    base_url: Mapped[str] = mapped_column(String(2048))
    auth_dataset_id: Mapped[str] = mapped_column(String(256))
    operations: Mapped[list] = mapped_column(JSONB, default=list)
    policy: Mapped[dict] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(32), default="running", index=True)
    report: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by: Mapped[UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
