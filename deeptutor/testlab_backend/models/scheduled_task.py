"""定时测试任务模型(跨模块调度:api/web/perf 场景按 cron/interval/once 自动执行)"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, TimestampMixin, UUIDMixin


class ScheduledTask(Base, UUIDMixin, TimestampMixin):
    """定时测试任务

    target_type 与 module 组合:
    - api + api_scenarios:按场景名集合执行其下 api_cases 脚本
    - api + test_scenarios:按 TS 编排引擎执行场景(target_config 可带 dataset_name/base_url/variables)
    - web + sub_functions:执行子功能下全部 web_tests 套件
    - perf + scenarios:执行业务压测场景
    - android + scenarios:按一次选择执行一个 Android 父运行
    trigger_type: cron / interval / once;max_rounds 为空 = 不限轮次。
    """

    __tablename__ = "scheduled_tasks"
    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_scheduled_tasks_project_name"),
        {"comment": "定时测试任务表"},
    )

    project_id: Mapped[UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False, comment="任务名称")
    module: Mapped[str] = mapped_column(String(16), nullable=False, comment="api/web/perf/android")
    target_type: Mapped[str] = mapped_column(String(32), nullable=False, comment="api_scenarios/test_scenarios/sub_functions/scenarios")
    target_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list, comment="目标 id 数组(uuid 字符串)")
    target_config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict, comment="执行配置(dataset_name/base_url/variables/headless 等)")
    trigger_type: Mapped[str] = mapped_column(String(16), nullable=False, comment="cron/interval/once")
    trigger_config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict, comment="{cron}|{minutes|hours|days}|{run_at}")
    max_rounds: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="最大执行轮次, None=不限")
    rounds_done: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active", comment="active/paused/completed")
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="最近一轮结果 passed/failed/error")
    created_by: Mapped[UUID] = mapped_column(UUID(as_uuid=True), nullable=False)


class ScheduledTaskRun(Base, UUIDMixin, TimestampMixin):
    """任务执行历史(每轮一行,summary 记录每个目标的执行结果)"""

    __tablename__ = "scheduled_task_runs"
    __table_args__ = (
        UniqueConstraint("task_id", "round_no", name="uq_scheduled_task_runs_task_round"),
        Index("uq_scheduled_task_runs_running_task", "task_id", unique=True,
              postgresql_where=text("status = 'running'")),
        {"comment": "调度轮次；同一任务同一时刻只允许一个已认领轮次"},
    )

    task_id: Mapped[UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("scheduled_tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    round_no: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="running", comment="running/passed/failed/error")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    summary: Mapped[list] = mapped_column(JSONB, nullable=False, default=list, comment="[{target_id,name,status,detail}]")
