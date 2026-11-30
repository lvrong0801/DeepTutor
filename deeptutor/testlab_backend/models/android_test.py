"""Android 测试场景模型。"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from deeptutor.testlab_backend.models.base import Base, TimestampMixin, UUIDMixin


class AndroidTestScenario(Base, UUIDMixin, TimestampMixin):
    """Android 测试场景表。"""

    __tablename__ = "android_test_scenarios"
    __table_args__ = {"comment": "Android 测试场景表"}

    project_id: Mapped[UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="所属项目 ID",
    )
    folder_id: Mapped[UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("folders.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="所属文件夹 ID",
    )
    identifier: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(500), nullable=False, comment="场景名称")
    description: Mapped[str | None] = mapped_column(Text, nullable=True, comment="场景描述")
    priority: Mapped[str] = mapped_column(String(20), nullable=False, default="P1")
    tags: Mapped[list | None] = mapped_column(JSONB, nullable=True, default=list)
    app_package: Mapped[str | None] = mapped_column(String(500), nullable=True)
    device_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    apk_path: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    status: Mapped[str] = mapped_column(String(50), nullable=False, default="draft")
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_test_runs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_run_status: Mapped[str | None] = mapped_column(String(50), nullable=True)
    custom_config: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    script_path: Mapped[str | None] = mapped_column(
        String(2048), nullable=True, comment="当前场景绑定的 Android 测试脚本附件对象路径",
    )

    def __repr__(self) -> str:
        return f"<AndroidTestScenario(id={self.id}, identifier={self.identifier}, name={self.name})>"


class AndroidTestRun(Base, UUIDMixin, TimestampMixin):
    """一次 Android 场景选择对应一条公开运行，子结果保存完整步骤与设备。"""

    __tablename__ = "android_test_runs"
    __table_args__ = (Index("ux_android_test_runs_project_identifier", "project_id", "identifier", unique=True),)
    project_id: Mapped[UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    scenario_id: Mapped[UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("android_test_scenarios.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    identifier: Mapped[str] = mapped_column(String(50), nullable=False)
    status: Mapped[str] = mapped_column(String(50), nullable=False, default="running", index=True)
    execution_config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    total_tests: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    passed_tests: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_tests: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_tests: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    report_path: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
