"""
项目成员服务

project_members 表的 CRUD 与业务规则:
- 加成员不能重复
- 不能移除/降级 owner
- 不能移除项目最后一个成员
"""

from typing import Optional
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from deeptutor.testlab_backend.models.project_member import (
    ProjectMember,
)
from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.security.permissions import (
    PROJECT_ROLE_MEMBER,
    PROJECT_ROLE_OWNER,
)
from deeptutor.testlab_backend.utils.exceptions import (
    BadRequestException,
    ConflictException,
    NotFoundException,
)


class ProjectMemberService:
    """
    项目成员业务类

    只接受已校验的 UUID;权限校验应在 API 层先做(can_manage_project_members),
    service 不再重复做"操作者是谁"的判定,只做"目标操作是否合法"
    """

    def __init__(self, session: AsyncSession):
        self.session = session

    async def list_members(self, project_id: UUID) -> list[ProjectMember]:
        """
        列出项目全部成员(join user 表拿 email/username)。

        Args:
            project_id: 项目 ID

        Returns:
            list[ProjectMember]: 含 user 关系的成员列表(按加入时间升序)
        """
        result = await self.session.execute(
            select(ProjectMember)
            .options(selectinload(ProjectMember.user))
            .options(selectinload(ProjectMember.inviter))
            .where(ProjectMember.project_id == project_id)
            .order_by(ProjectMember.created_at.asc())
        )
        return list(result.scalars().all())

    async def get_member(
        self, project_id: UUID, user_id: UUID
    ) -> Optional[ProjectMember]:
        """
        精确取一条成员记录。

        Args:
            project_id: 项目 ID
            user_id: 用户 ID

        Returns:
            Optional[ProjectMember]: 不存在返回 None
        """
        result = await self.session.execute(
            select(ProjectMember).where(
                ProjectMember.project_id == project_id,
                ProjectMember.user_id == user_id,
            )
        )
        return result.scalar_one_or_none()

    async def add_member(
        self,
        project_id: UUID,
        user_id: UUID,
        role: str = PROJECT_ROLE_MEMBER,
        invited_by: Optional[UUID] = None,
    ) -> ProjectMember:
        """
        添加成员。

        Args:
            project_id: 项目 ID
            user_id: 目标用户 ID
            role: 'owner' 或 'member';默认 'member'
            invited_by: 操作人 user_id

        Returns:
            ProjectMember: 新插入的成员记录

        Raises:
            ConflictException: 同一 user 已是成员
            NotFoundException: user 不存在
            BadRequestException: role 不在白名单
        """
        if role not in (PROJECT_ROLE_OWNER, PROJECT_ROLE_MEMBER):
            raise BadRequestException(message=f"非法 role: {role},仅支持 owner|member")

        existing = await self.get_member(project_id, user_id)
        if existing:
            raise ConflictException(message=f"用户 {user_id} 已是项目成员")

        user_result = await self.session.execute(
            select(User).where(User.id == user_id)
        )
        if user_result.scalar_one_or_none() is None:
            raise NotFoundException(resource_type="用户", resource_id=str(user_id))

        member = ProjectMember(
            project_id=project_id,
            user_id=user_id,
            role=role,
            invited_by=invited_by,
        )
        self.session.add(member)
        await self.session.flush()
        return member

    async def remove_member(self, project_id: UUID, user_id: UUID) -> None:
        """
        移除成员。

        Args:
            project_id: 项目 ID
            user_id: 目标用户 ID

        Raises:
            NotFoundException: 成员不存在
            BadRequestException: 目标是 owner / 目标是项目最后一个成员
        """
        member = await self.get_member(project_id, user_id)
        if not member:
            raise NotFoundException(resource_type="项目成员", resource_id=str(user_id))

        if member.role == PROJECT_ROLE_OWNER:
            raise BadRequestException(message="不能移除项目 owner")

        member_count = await self._count_members(project_id)
        if member_count <= 1:
            raise BadRequestException(
                message="不能移除项目最后一个成员(否则项目只剩 admin 能管)"
            )

        await self.session.delete(member)
        await self.session.flush()

    async def update_member_role(
        self,
        project_id: UUID,
        user_id: UUID,
        new_role: str,
    ) -> ProjectMember:
        """
        修改成员角色。

        Args:
            project_id: 项目 ID
            user_id: 目标用户 ID
            new_role: 'owner' 或 'member'

        Returns:
            ProjectMember: 更新后的成员记录

        Raises:
            NotFoundException: 成员不存在
            BadRequestException: 目标是 owner / 想改成 owner(v1 不支持) / 角色非法
        """
        if new_role not in (PROJECT_ROLE_OWNER, PROJECT_ROLE_MEMBER):
            raise BadRequestException(
                message=f"非法 role: {new_role},仅支持 owner|member"
            )

        member = await self.get_member(project_id, user_id)
        if not member:
            raise NotFoundException(resource_type="项目成员", resource_id=str(user_id))

        # v1 简化:项目一个 owner,不能改 owner 角色,也不能把 member 升级到 owner
        if member.role == PROJECT_ROLE_OWNER:
            raise BadRequestException(message="不能修改 owner 的角色")
        if new_role == PROJECT_ROLE_OWNER:
            raise BadRequestException(
                message="v1 项目一个 owner 只能有一个,请先移除现有 owner"
            )

        member.role = new_role
        await self.session.flush()
        return member

    async def _count_members(self, project_id: UUID) -> int:
        """
        项目内成员总数(内部辅助)。

        Args:
            project_id: 项目 ID

        Returns:
            int: 总数
        """
        result = await self.session.execute(
            select(func.count())
            .select_from(ProjectMember)
            .where(ProjectMember.project_id == project_id)
        )
        return result.scalar_one()
