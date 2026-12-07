"""Persistent state for backend-owned API case generation tasks."""

from typing import Any
from uuid import UUID as PyUUID

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, TimestampMixin, UUIDMixin


class CaseGenBackendOwner(Base):
    """Exclusive live owner for this testbed's API generation task event chain."""

    __tablename__ = "api_case_gen_backend_owner"
    __table_args__ = {"comment": "短租约宿主防误取消；不代表任务跨重启续跑"}

    id: Mapped[int] = mapped_column(primary_key=True)
    generation: Mapped[int] = mapped_column(nullable=False)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CaseGenTaskState(Base, UUIDMixin, TimestampMixin):
    """管线任务运行状态(pending/running/done/error/cancelled)"""

    __tablename__ = "api_case_gen_task_state"
    __table_args__ = {"comment": "后端托管的用例生成状态与可重放事件"}

    task_id: Mapped[str] = mapped_column(
        String(32), nullable=False, unique=True, index=True, comment="api_case_pipeline uuid4 hex16"
    )
    project_id: Mapped[PyUUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending",
        comment="pending/running/done/error/cancelled",
    )
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False)
    generation: Mapped[int] = mapped_column(
        nullable=False, comment="任务权威宿主代际，已失去宿主的写入必须拒绝"
    )
    current_stage: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="当前阶段(research/points/cases/scripts)"
    )
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    events: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    event_seq: Mapped[int] = mapped_column(nullable=False, default=0)
