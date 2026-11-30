"""
项目成员模型

定义 project_members 表:一个 user 在一个 project 中的 owner/member 角色
"""


from sqlalchemy import CheckConstraint, ForeignKey, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from deeptutor.testlab_backend.models.base import Base, TimestampMixin, UUIDMixin


class ProjectMember(Base, UUIDMixin, TimestampMixin):
    """
    项目成员表

    三元组(project_id, user_id, role) 唯一;role ∈ {'owner','member'}
    """
    __tablename__ = "project_members"
    __table_args__ = (
        UniqueConstraint("project_id", "user_id", name="uq_project_members_project_user"),
        CheckConstraint("role IN ('owner', 'member')", name="chk_project_members_role"),
        {"comment": "项目成员表:v1 role 仅 owner/member,viewer 不做"},
    )

    project_id: Mapped[UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="项目 ID"
    )
    user_id: Mapped[UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="用户 ID"
    )
    role: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="member",
        server_default="member",
        comment="项目内角色: owner=全权(可管成员/可删项目) / member=可编辑不可删"
    )
    invited_by: Mapped[UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        comment="由哪个用户加入的本项目;owner 初始化时为 NULL"
    )

    # 关系
    project: Mapped["Project"] = relationship(
        "Project",
        foreign_keys=[project_id]
    )
    user: Mapped["User"] = relationship(
        "User",
        foreign_keys=[user_id]
    )
    inviter: Mapped["User | None"] = relationship(
        "User",
        foreign_keys=[invited_by]
    )

    def __repr__(self) -> str:
        return (
            f"<ProjectMember(project_id={self.project_id}, "
            f"user_id={self.user_id}, role={self.role})>"
        )
