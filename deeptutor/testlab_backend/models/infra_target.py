"""工具库:基础设施资源目标(数据库/服务器),项目级配置。

agent 通过 list_infra_targets / run_sql_query / run_ssh_command 按名调用;
kind: postgres/mysql/sqlite/ssh;allow_write 决定该目标是否放开写操作
(SQL DML 与任意 SSH 命令需要该开关,默认只读级)。
"""

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, TimestampMixin, UUIDMixin

INFRA_TARGET_KINDS = ("postgres", "mysql", "sqlite", "ssh")


class InfraTarget(Base, UUIDMixin, TimestampMixin):
    """项目级基础设施资源目标"""

    __tablename__ = "infra_targets"
    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_infra_targets_project_name"),
        {"comment": "基础设施资源目标表(agent 可调用)"},
    )

    project_id: Mapped[str] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    identifier: Mapped[str] = mapped_column(
        String(20), nullable=False, index=True, comment="目标编号,如 IT-001"
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False, comment="目标名,如 b300-ops-pg")
    kind: Mapped[str] = mapped_column(String(20), nullable=False, comment="postgres/mysql/sqlite/ssh")

    host: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="主机(sqlite 免填);若走 SSH 隧道则填内网地址")
    port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    database: Mapped[str | None] = mapped_column(
        String(120), nullable=True, comment="库名(sql 类);sqlite 为文件路径"
    )
    username: Mapped[str | None] = mapped_column(String(120), nullable=True)
    password: Mapped[str | None] = mapped_column(Text, nullable=True, comment="SQL/SSH 密码")
    ssh_key_path: Mapped[str | None] = mapped_column(
        String(500), nullable=True, comment="可选: ssh 私钥文件绝对路径(优先于密码)"
    )
    # SSH 隧道支持
    ssh_tunnel_host: Mapped[str | None] = mapped_column(
        String(255), nullable=True, comment="SSH 跳板机地址(用于隧道转发)"
    )
    ssh_tunnel_port: Mapped[int | None] = mapped_column(
        Integer, nullable=True, default=22, comment="SSH 跳板机端口"
    )
    ssh_tunnel_username: Mapped[str | None] = mapped_column(
        String(120), nullable=True, comment="SSH 跳板机用户名"
    )
    ssh_tunnel_password: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="SSH 跳板机密码(与 ssh_key_path 二选一)"
    )

    allow_write: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False,
        comment="写权限开关:开 → SQL DML 与任意 SSH 命令放行;关 → 只读(SELECT/EXPLAIN)",
    )
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)
