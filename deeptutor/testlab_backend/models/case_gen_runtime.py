"""用例生成管线运行状态落库。

api_case_pipeline 的 task_manager 纯内存,进程重启即亡(2026-10-31 实案:
agent 重启后仍轮询旧 task_id,用户看成"卡生成")。该表为每个管线任务落一行
状态(创建/心跳/终态),配合 runtime_patches._heal_case_gen_task_state
在进程启动时把残留 running 一律扶正为 cancelled,页面与轮询立即显真相。
"""

from uuid import UUID as PyUUID

from sqlalchemy import DateTime, ForeignKey, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, TimestampMixin, UUIDMixin


class CaseGenTaskState(Base, UUIDMixin, TimestampMixin):
    """管线任务运行状态(pending/running/done/error/cancelled)"""

    __tablename__ = "api_case_gen_task_state"
    __table_args__ = {"comment": "用例生成管线运行状态(防进程重启后假 running)"}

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
    current_stage: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="当前阶段(research/points/cases/scripts)"
    )
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
