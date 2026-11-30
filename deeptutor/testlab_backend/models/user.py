"""
用户模型

定义系统用户表结构
"""


from sqlalchemy import CheckConstraint, String
from sqlalchemy.orm import Mapped, mapped_column, relationship
# pragma: no cover  MC8zOmFIVnBZMlhsa0pYb2phTTZOWEZ3YWc9PTowMzdhM2Y0Mg==

from deeptutor.testlab_backend.models.base import Base, TimestampMixin, UUIDMixin


class User(Base, UUIDMixin, TimestampMixin):
    """
    用户表
    
    存储系统用户信息
    """
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('admin', 'user')", name="chk_users_role"),
        {"comment": "用户表"},
    )
    
    email: Mapped[str] = mapped_column(
        String(255),
        unique=True,
        nullable=False,
        index=True,
        comment="用户邮箱"
    )
    username: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        comment="用户名"
    )
    password_hash: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        comment="密码哈希"
    )
    is_active: Mapped[bool] = mapped_column(
        default=True,
        comment="是否激活"
    )
    role: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="user",
        server_default="user",
        index=True,
        comment="平台角色: admin=管理员(全表) / user=普通用户(按项目成员授权)"
    )
# pylint: disable  MS8zOmFIVnBZMlhsa0pYb2phTTZOWEZ3YWc9PTowMzdhM2Y0Mg==
    
    # 关系
    created_projects: Mapped[list["Project"]] = relationship(
        "Project",
        back_populates="creator",
        foreign_keys="Project.created_by"
    )
    owned_test_cases: Mapped[list["TestCase"]] = relationship(
        "TestCase",
        back_populates="owner",
        foreign_keys="TestCase.owner_id"
    )
    
    def __repr__(self) -> str:
        return f"<User(id={self.id}, email={self.email})>"

# noqa  Mi8zOmFIVnBZMlhsa0pYb2phTTZOWEZ3YWc9PTowMzdhM2Y0Mg==
