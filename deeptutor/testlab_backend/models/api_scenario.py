"""
API 场景模型

「API 测试 → 场景设计」页的场景实体:与 api_cases.scenario 字符串一一对应,
承载文件夹归属(folder_id)与改名级联;用例仍通过 scenario 字符串关联。
"""

from sqlalchemy import ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, TimestampMixin, UUIDMixin


class APIScenario(Base, UUIDMixin, TimestampMixin):
    """API 场景(用例分组实体)"""

    __tablename__ = "api_scenarios"
    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_api_scenarios_project_name"),
        {"comment": "API 场景表"},
    )

    project_id: Mapped[str] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    folder_id: Mapped[str | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("folders.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
        comment="归属文件夹",
    )
    name: Mapped[str] = mapped_column(
        String(200), nullable=False, comment="场景名(与 api_cases.scenario 对应)"
    )
    sort_order: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="直属文件夹内的自定义顺序"
    )
