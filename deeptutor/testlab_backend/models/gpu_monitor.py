"""GPU 监控数据模型

存储性能测试期间的 GPU 和模型推理监控快照。
"""

from sqlalchemy import JSON, Float, Integer, String, ForeignKey
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, TimestampMixin, UUIDMixin


class GPUMonitorSnapshot(Base, UUIDMixin, TimestampMixin):
    """GPU 监控快照表"""

    __tablename__ = "gpu_monitor_snapshots"
    __table_args__ = (
        {"comment": "GPU 监控快照数据表"},
    )

    # 关联性能测试运行
    perf_run_id: Mapped[str] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("perf_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    # 快照时间戳
    snapshot_time: Mapped[float] = mapped_column(
        Float, nullable=False, index=True, comment="Unix 时间戳"
    )

    # GPU 指标（JSON 数组）
    gpu_metrics: Mapped[dict] = mapped_column(
        JSON, nullable=False, comment="GPU 指标数组"
    )

    # 模型指标（JSON 数组）
    model_metrics: Mapped[dict] = mapped_column(
        JSON, nullable=False, comment="模型推理指标数组"
    )

    # 集群摘要
    cluster_summary: Mapped[dict] = mapped_column(
        JSON, nullable=True, comment="集群摘要信息"
    )


class GPUMonitorConfig(Base, UUIDMixin, TimestampMixin):
    """GPU 监控配置表（项目级）"""

    __tablename__ = "gpu_monitor_configs"
    __table_args__ = (
        {"comment": "GPU 监控配置表"},
    )

    project_id: Mapped[str] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    # 新性能域隔离；NULL 是迁移前的项目级配置，不擅自归类。
    category: Mapped[str | None] = mapped_column(
        String(20), nullable=True, index=True, comment="性能域: llm/business"
    )

    # GPUstack API 配置
    api_base_url: Mapped[str] = mapped_column(
        String(500), nullable=False, comment="GPUstack API 地址"
    )

    api_key: Mapped[str] = mapped_column(
        String(500), nullable=True, comment="API 密钥（可选）"
    )

    # 采集配置
    collection_interval: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5, comment="采集间隔（秒）"
    )

    # 是否启用
    enabled: Mapped[bool] = mapped_column(
        default=True, nullable=False, comment="是否启用监控"
    )

    # 配置名称（方便管理多个配置）
    name: Mapped[str] = mapped_column(
        String(100), nullable=True, comment="配置名称"
    )

    description: Mapped[str] = mapped_column(
        String(500), nullable=True, comment="配置说明"
    )
