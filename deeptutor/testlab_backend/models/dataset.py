"""
数据集模型

「API 测试 / Web 测试 / 性能测试」各模块场景设计之前的数据集:
- 手工新建:JSON / 纯文本
- 上传 Excel / CSV:解析为 JSON 行数组(kind=table)
- 各模块 agent 通过 list_datasets / read_dataset 工具读取本模块数据
"""

from sqlalchemy import ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, TimestampMixin, UUIDMixin

DATASET_MODULES = ("api", "web", "perf", "perf_llm", "perf_business", "android")
DATASET_KINDS = ("json", "text", "table")


class Dataset(Base, UUIDMixin, TimestampMixin):
    """按项目 + 模块隔离的数据集"""

    __tablename__ = "datasets"
    __table_args__ = (
        UniqueConstraint("project_id", "module", "name", name="uq_datasets_project_module_name"),
        {"comment": "测试数据集表"},
    )

    project_id: Mapped[str] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    module: Mapped[str] = mapped_column(
        String(20), nullable=False, index=True, comment="所属模块: api/web/perf"
    )
    name: Mapped[str] = mapped_column(
        String(200), nullable=False, comment="数据集名称"
    )
    kind: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="内容形态: json/text/table"
    )
    content: Mapped[str] = mapped_column(
        Text, nullable=False, comment="数据集内容(文本原文或 JSON 串)"
    )
    row_count: Mapped[int | None] = mapped_column(
        nullable=True, comment="表格类数据集的行数(json/text 为 None)"
    )
    source_filename: Mapped[str | None] = mapped_column(
        String(255), nullable=True, comment="上传来源文件名(手工新建为 None)"
    )
    description: Mapped[str | None] = mapped_column(
        String(500), nullable=True, comment="备注说明"
    )
