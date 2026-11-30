"""技能库与 MCP 服务库模型

skill_packages:        已安装(下载/上传)的技能包,实体文件存 backend/workspace/skill-store/<slug>/。
skill_agent_bindings:  技能与 agent 的绑定关系;绑定后由 skill_store 服务同步到
                       该 agent 的 skills 目录(.claude/skills/<组>/<slug>/),新会话生效。
内置技能(.claude/skills 六组)不入 skill_packages,接口层扫描合并后以 slug "<组>/<名>" 标识。
mcp_servers:           外部 MCP 服务配置(env 值可能含密钥,接口返回时须脱敏)。
mcp_agent_bindings:    MCP 服务与 agent 绑定;DSH runtime 按绑定注入工具,热生效。
"""

from uuid import UUID as PyUUID

from sqlalchemy import JSON, Boolean, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, TimestampMixin, UUIDMixin


class SkillPackage(Base, UUIDMixin, TimestampMixin):
    """外部来源安装的技能包"""

    __tablename__ = "skill_packages"
    __table_args__ = {"comment": "技能库:外部安装的技能包"}

    slug: Mapped[str] = mapped_column(
        String(100), unique=True, index=True, comment="技能标识(=SKILL.md frontmatter name,目录同名)"
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False, comment="展示名(默认同 slug)")
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_type: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="store-git / store-upload"
    )
    source_url: Mapped[str | None] = mapped_column(String(500), nullable=True, comment="git 仓库地址")
    source_ref: Mapped[str | None] = mapped_column(String(500), nullable=True, comment="仓库内子目录")
    license: Mapped[str | None] = mapped_column(String(100), nullable=True)
    compatibility: Mapped[str | None] = mapped_column(String(500), nullable=True)


class SkillAgentBinding(Base, UUIDMixin, TimestampMixin):
    """技能 → agent 绑定(skill_ref 为 store slug 或内置 slug "<组>/<名>")"""

    __tablename__ = "skill_agent_bindings"
    __table_args__ = (
        UniqueConstraint("skill_ref", "agent", name="uq_skill_agent_binding"),
        {"comment": "技能库:技能与 agent 绑定"},
    )

    skill_ref: Mapped[str] = mapped_column(String(220), nullable=False, index=True)
    agent: Mapped[str] = mapped_column(String(60), nullable=False, index=True, comment="langgraph graph 名")


class MCPServer(Base, UUIDMixin, TimestampMixin):
    """外部 MCP 服务配置(env 值可能含密钥,接口返回时须脱敏)"""

    __tablename__ = "mcp_servers"
    __table_args__ = {"comment": "MCP 服务库:外部 MCP 服务配置"}

    slug: Mapped[str] = mapped_column(String(60), unique=True, index=True, comment="服务标识,工具名前缀")
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    transport: Mapped[str] = mapped_column(String(20), nullable=False, comment="stdio/sse/streamable_http")
    command: Mapped[str | None] = mapped_column(String(300), nullable=True, comment="stdio: 可执行命令")
    args: Mapped[list | None] = mapped_column(JSON, nullable=True, comment="stdio: 命令参数数组")
    env: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="stdio: 环境变量(可能含密钥)")
    url: Mapped[str | None] = mapped_column(String(500), nullable=True, comment="sse/streamable_http 地址")
    headers: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="http 请求头(可能含密钥)")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    tool_timeout_seconds: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="单次工具调用超时秒数,NULL=不限(如浏览器探索配 120)"
    )
    last_test_ok: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    last_test_tools: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="上次测试工具数")
    last_test_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class MCPAgentBinding(Base, UUIDMixin, TimestampMixin):
    """MCP 服务 → agent 绑定"""

    __tablename__ = "mcp_agent_bindings"
    __table_args__ = (
        UniqueConstraint("server_id", "agent", name="uq_mcp_agent_binding"),
        {"comment": "MCP 服务库:服务与 agent 绑定"},
    )

    server_id: Mapped[PyUUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("mcp_servers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    agent: Mapped[str] = mapped_column(String(60), nullable=False, index=True, comment="langgraph graph 名")
