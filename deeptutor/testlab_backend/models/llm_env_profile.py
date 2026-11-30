"""LLM 环境档案模型

base_url + model + api_key 绑定成一套命名凭证档案,llm 压测场景引用档案
而不是各自留存三件套——根治"场景空 key 回退到错误环境钥匙"类错误
(2026-10-31 PS-003 实案:空 key 落到 134.35:50200 的钥匙去打 135.249:50021)。
"""

from uuid import UUID as PyUUID

from sqlalchemy import ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, TimestampMixin, UUIDMixin


class LlmEnvProfile(Base, UUIDMixin, TimestampMixin):
    """LLM 环境凭证档案(项目级)"""

    __tablename__ = "llm_env_profiles"
    __table_args__ = {"comment": "LLM 环境凭证档案表(name + base_url + model + api_key)"}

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
        String(20), nullable=False, index=True, comment="档案编号,如 LE-001(项目内自动递增)"
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False, comment="档案名,如 B300-50021")
    base_url: Mapped[str] = mapped_column(String(500), nullable=False, comment="OpenAI 兼容服务地址(/v1 或完整 chat/completions)")
    model: Mapped[str] = mapped_column(String(200), nullable=False, comment="模型名")
    api_key: Mapped[str] = mapped_column(Text, nullable=False, comment="服务访问凭证")
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
