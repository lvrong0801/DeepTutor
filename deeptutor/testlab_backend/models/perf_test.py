"""性能测试模型

perf_scenarios: 压测业务场景定义（大模型/智能体/常规业务三类）。
perf_runs:      压测运行记录（指标聚合 + 阈值判定）。
"""

from datetime import datetime
from uuid import UUID as PyUUID

from sqlalchemy import BigInteger, ForeignKey, Integer, String, Text, DateTime
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, TimestampMixin, UUIDMixin
from .infra_target import InfraTarget  # noqa: F401  # Register the worker FK reliably.

PERF_CATEGORIES = ("llm", "agent", "business")


class PerfScenario(Base, UUIDMixin, TimestampMixin):
    """性能测试业务场景"""

    __tablename__ = "perf_scenarios"
    __table_args__ = {"comment": "性能测试业务场景表"}

    project_id: Mapped[PyUUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[PyUUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    identifier: Mapped[str] = mapped_column(
        String(20), nullable=False, index=True, comment="场景编号,如 PS-001(项目内自动递增)"
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False, comment="场景名称")
    category: Mapped[str] = mapped_column(
        String(20), nullable=False, index=True,
        comment="原子场景类别: llm/agent/business"
    )
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    # 目标与压测参数(类别相关键 + 通用键):
    # 通用: concurrency(并发), duration_seconds(压测时长), total_requests(可选总量),
    #       ramp_seconds(爬坡), timeout_seconds(单请求超时)
    # llm:     base_url/model/api_key/prompt/max_tokens(缺省用平台 text_model 配置)
    # agent:   langgraph_url/graph_id/message/context(缺省打本平台 2026)
    # business: method/url/headers/body
    config: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False, comment="目标与压测参数")

    # 阈值判定(可空): p95_ms_max / error_rate_max / rps_min / ttft_ms_max / tokens_per_sec_min
    thresholds: Mapped[dict | None] = mapped_column(JSONB, nullable=True, comment="性能阈值")

    script_path: Mapped[str | None] = mapped_column(
        String(500), nullable=True, comment="压测脚本相对路径(workspace/perftest 下)"
    )
    folder_id: Mapped[PyUUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("folders.id", ondelete="CASCADE"), nullable=True, index=True
        , comment="归属文件夹"
    )
    sort_order: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="自定义排序(文件夹内执行顺序,越小越前)"
    )


class PerfRun(Base, UUIDMixin, TimestampMixin):
    """性能测试运行记录"""

    __tablename__ = "perf_runs"
    __table_args__ = {"comment": "性能测试运行记录表"}

    project_id: Mapped[PyUUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    scenario_id: Mapped[PyUUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("perf_scenarios.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    identifier: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="运行编号,如 PFR-001"
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False, comment="运行名称(场景名)")
    category: Mapped[str] = mapped_column(
        String(20), nullable=False, index=True,
        comment="原子运行: llm/agent/business；混合父运行: mixed(按选择快照归集看板)",
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending",
        comment="pending/running/completed/failed/cancelled/error",
    )
    worker_id: Mapped[PyUUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("infra_targets.id", ondelete="SET NULL"),
        nullable=True, index=True, comment="选定压测机；历史报告另存非敏感快照",
    )
    config: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False, comment="执行参数快照")
    metrics: Mapped[dict | None] = mapped_column(JSONB, nullable=True, comment="聚合指标")
    failure_reasons: Mapped[list | None] = mapped_column(JSONB, nullable=True, comment="阈值违反明细")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="实际持续毫秒；多日多档运行使用64位整数")
    report_path: Mapped[str | None] = mapped_column(
        String(500), nullable=True, comment="allure 单文件报告相对路径(workspace/perftest 下)"
    )
    started_at: Mapped["datetime | None"] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped["datetime | None"] = mapped_column(DateTime(timezone=True), nullable=True)
    group_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, index=True,
        comment="批量执行分组 ID:一次批量启动的多个场景共用,报告页按此合并为一条记录",
    )
