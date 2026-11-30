"""
admin 用户管理 Pydantic 白名单 schema

明确列字段,禁 mass assignment
"""

from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from deeptutor.testlab_backend.security.permissions import ROLE_ADMIN, ROLE_USER


# 允许的平台角色白名单
_VALID_ROLES = (ROLE_ADMIN, ROLE_USER)


class AdminUserCreate(BaseModel):
    """admin 创建用户入参"""
    email: str = Field(..., description="邮箱(唯一)")
    username: str = Field(..., min_length=2, max_length=100, description="用户名")
    initial_password: str = Field(..., min_length=6, max_length=128, description="初始密码")
    role: str = Field(default=ROLE_USER, description="admin 或 user")
    is_active: bool = Field(default=True, description="是否激活")
    # 勾选的项目( deepcutor/testlab 一体管理的新建用户流程):
    # 创建用户同事务写入 project_members,角色统一 member。
    # 契约跟其它项目接口一致用 identifier(如 "PR-0001"),后端再解析为 UUID;
    # 不让前端持有真正的 UUID。
    project_identifiers: list[str] = Field(
        default_factory=list,
        description="要加入的项目 identifier 列表,如 ['PR-0001']",
    )

    @field_validator("role")
    @classmethod
    def _role_whitelist(cls, v: str) -> str:
        if v not in _VALID_ROLES:
            raise ValueError(f"非法 role: {v}")
        return v


class AdminUserUpdate(BaseModel):
    """admin PATCH 用户入参;字段全部为可选,只更新显式提供的"""
    email: Optional[str] = None
    username: Optional[str] = Field(default=None, min_length=2, max_length=100)
    role: Optional[str] = None
    is_active: Optional[bool] = None

    @field_validator("role")
    @classmethod
    def _role_whitelist(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in _VALID_ROLES:
            raise ValueError(f"非法 role: {v}")
        return v


class AdminResetPassword(BaseModel):
    """重置密码入参"""
    new_password: str = Field(..., min_length=6, max_length=128, description="新密码")


class UserProjectMembershipOut(BaseModel):
    """
    admin 视角:用户的项目归属(单条)。

    只暴露 identifier + role,不暴露项目 UUID——前端跟其它项目接口一致用 identifier。
    """
    project_identifier: str = Field(..., description="如 'PR-0001'")
    project_name: str
    role: str = Field(..., description="owner 或 member")


class UserProjectMembershipUpdate(BaseModel):
    """
    admin 全量覆盖某用户的项目归属。

    语义 = "把这些 identifier 变成本用户最终所属的成员集合;不在列表里的项目会被移除"。
    入参是 identifier 列表,后端 diff:
      - 新出现的 identifier -> 按 member 角色 add_member
      - 消失的 identifier -> remove_member(沿用不能移除 owner / 不能移除最后一个成员的规则)
      - 保留的 identifier -> 不动
    """
    project_identifiers: list[str] = Field(
        default_factory=list,
        description="目标最终项目列表,如 ['PR-0001','PR-0002'];传空数组表示移除所有非 owner 项目",
    )


class AdminUserOut(BaseModel):
    """admin 视角的用户输出"""
    id: UUID
    email: str
    username: str
    role: str
    is_active: bool
    created_at: datetime
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True


# ────── project members ──────

from deeptutor.testlab_backend.security.permissions import (  # noqa: E402
    PROJECT_ROLE_MEMBER,
    PROJECT_ROLE_OWNER,
)

_VALID_PROJECT_ROLES = (PROJECT_ROLE_OWNER, PROJECT_ROLE_MEMBER)


class ProjectMemberAdd(BaseModel):
    """添加项目成员入参(白名单)"""
    user_id: UUID = Field(..., description="目标用户 ID")
    role: str = Field(default=PROJECT_ROLE_MEMBER, description="owner 或 member")

    @field_validator("role")
    @classmethod
    def _role_whitelist(cls, v: str) -> str:
        if v not in _VALID_PROJECT_ROLES:
            raise ValueError(f"非法 project role: {v}")
        return v


class ProjectMemberRoleUpdate(BaseModel):
    """修改项目成员角色入参"""
    role: str = Field(..., description="owner 或 member")

    @field_validator("role")
    @classmethod
    def _role_whitelist(cls, v: str) -> str:
        if v not in _VALID_PROJECT_ROLES:
            raise ValueError(f"非法 project role: {v}")
        return v


class ProjectMemberOut(BaseModel):
    """项目成员输出(join 完 user)"""
    id: UUID
    project_id: UUID
    user_id: UUID
    role: str
    invited_by: Optional[UUID] = None
    created_at: datetime
    updated_at: Optional[datetime] = None
    # join 出来的展示字段
    user_email: Optional[str] = None
    username: Optional[str] = None

    class Config:
        from_attributes = True
