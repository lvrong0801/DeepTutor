"""
RBAC 权限判定

设计:一个 user 对一个 project 的能力取决于 (role, project_member.role) 二元组:
- platform: admin / user
- project: owner / member / None(不是成员)

写死在代码,不出权限矩阵配置,不引入 ACL per-record
"""

from typing import Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.models.project_member import ProjectMember
from deeptutor.testlab_backend.models.user import User


# 平台角色
ROLE_ADMIN = "admin"
ROLE_USER = "user"

# 项目内角色(v1 只用 owner/member,不做 viewer)
PROJECT_ROLE_OWNER = "owner"
PROJECT_ROLE_MEMBER = "member"


async def user_accessible_project_ids(session: AsyncSession, user_id: UUID) -> set[UUID]:
    """
    一次 SQL 拿当前 user 能看到的 project_id 集合(自己作为 owner/member 的项目)。

    Args:
        session: 数据库会话
        user_id: 当前用户 ID

    Returns:
        set[UUID]: project_id 集合;空 set 表示一个项目都看不到
    """
    result = await session.execute(
        select(ProjectMember.project_id).where(ProjectMember.user_id == user_id)
    )
    return set(result.scalars().all())


async def user_project_role(
    session: AsyncSession,
    user_id: UUID,
    project_id: UUID,
) -> Optional[str]:
    """
    查询 user 在具体 project 中的角色。

    Args:
        session: 数据库会话
        user_id: 用户 ID
        project_id: 项目 ID

    Returns:
        Optional[str]: 'owner' / 'member';None = 不是项目成员
    """
    result = await session.execute(
        select(ProjectMember.role).where(
            ProjectMember.user_id == user_id,
            ProjectMember.project_id == project_id,
        )
    )
    return result.scalar_one_or_none()


async def can_view_project(session: AsyncSession, user: User, project_id: UUID) -> bool:
    """
    是否能看项目详情 / 列项目下的资源。

    Args:
        session: 数据库会话
        user: 当前登录用户
        project_id: 目标项目 ID

    Returns:
        bool: admin 或 (该项目任一成员) → True
    """
    if user.role == ROLE_ADMIN:
        return True
    return project_id in await user_accessible_project_ids(session, user.id)


async def can_edit_project(session: AsyncSession, user: User, project_id: UUID) -> bool:
    """
    是否能改项目下的资源(写接口)。

    Args:
        session: 数据库会话
        user: 当前登录用户
        project_id: 目标项目 ID

    Returns:
        bool: admin 或 (owner|member) → True
    """
    if user.role == ROLE_ADMIN:
        return True
    project_role = await user_project_role(session, user.id, project_id)
    return project_role in (PROJECT_ROLE_OWNER, PROJECT_ROLE_MEMBER)


async def can_delete_project(session: AsyncSession, user: User, project_id: UUID) -> bool:
    """
    是否能删项目本体(级联删一堆资源)。

    Args:
        session: 数据库会话
        user: 当前登录用户
        project_id: 目标项目 ID

    Returns:
        bool: admin 或 owner → True;member 不能删
    """
    if user.role == ROLE_ADMIN:
        return True
    return (await user_project_role(session, user.id, project_id)) == PROJECT_ROLE_OWNER


async def can_manage_project_members(
    session: AsyncSession, user: User, project_id: UUID
) -> bool:
    """
    是否能加/删/改 members。

    Args:
        session: 数据库会话
        user: 当前登录用户
        project_id: 目标项目 ID

    Returns:
        bool: admin 或 owner → True;member 无权管成员
    """
    if user.role == ROLE_ADMIN:
        return True
    return (await user_project_role(session, user.id, project_id)) == PROJECT_ROLE_OWNER
