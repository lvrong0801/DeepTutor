"""
项目仓储

处理项目相关的数据库操作
"""

# pragma: no cover  MC80OmFIVnBZMlhsa0pYb2phTTZlV00wUlE9PTpkYzE0YjExMg==

from typing import Optional
from uuid import UUID

from sqlalchemy import func, select, delete
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
# UUID 在下面 typing 也用到,BaseRepository 已经需要;无需重复

from deeptutor.testlab_backend.repositories.base import BaseRepository
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.folder import Folder
from deeptutor.testlab_backend.models.test_case import TestCase
from deeptutor.testlab_backend.models.attachment import Attachment


class ProjectRepository(BaseRepository[Project]):
    """
    项目仓储类
    
    提供项目相关的数据库操作
    """
    
    def __init__(self, session: AsyncSession):
        super().__init__(Project, session)
    
    async def get_by_identifier(self, identifier: str) -> Optional[Project]:
        """
        根据标识符获取项目
        
        Args:
            identifier: 项目标识符，如 PR-1234
            
        Returns:
            Optional[Project]: 项目实例或 None
        """
        result = await self.session.execute(
            select(Project)
            .options(selectinload(Project.teams))
            .where(Project.identifier == identifier)
        )
        return result.scalar_one_or_none()
    
    async def get_by_id_with_relations(self, id: UUID) -> Optional[Project]:
        """
        根据 ID 获取项目（包含关联数据）
        
        Args:
            id: 项目 ID
            
        Returns:
            Optional[Project]: 项目实例或 None
        """
        result = await self.session.execute(
            select(Project)
            .options(selectinload(Project.teams))
            .options(selectinload(Project.creator))
            .where(Project.id == id)
        )
        return result.scalar_one_or_none()
    
    async def get_all_with_counts(
        self,
        offset: int = 0,
        limit: int = 30,
        accessible_ids: Optional[set[UUID]] = None,
    ) -> list[dict]:
        """
        获取所有项目及其统计信息

        Args:
            offset: 偏移量
            limit: 限制数量
            accessible_ids: 非 None 时按 id 集合过滤(RBAC 用)

        Returns:
            list[dict]: 项目列表及统计信息
        """
        stmt = (
            select(Project)
            .options(selectinload(Project.teams))
            .options(selectinload(Project.creator))
        )
        if accessible_ids is not None:
            stmt = stmt.where(Project.id.in_(accessible_ids))
        stmt = stmt.offset(offset).limit(limit).order_by(Project.created_at.desc())
        result = await self.session.execute(stmt)
        projects = result.scalars().all()
# fmt: off  MS80OmFIVnBZMlhsa0pYb2phTTZlV00wUlE9PTpkYzE0YjExMg==
        
        project_data = []
        for project in projects:
            # 获取测试用例数量
            tc_count = await self.session.execute(
                select(func.count()).select_from(TestCase)
                .where(TestCase.project_id == project.id)
            )
            # 获取文件夹数量
            folder_count = await self.session.execute(
                select(func.count()).select_from(Folder)
                .where(Folder.project_id == project.id)
            )
            
            project_data.append({
                "project": project,
                "test_cases_count": tc_count.scalar_one(),
                "folders_count": folder_count.scalar_one(),
            })
        
        return project_data
    
    async def get_next_sequence(self) -> int:
        """
        获取下一个项目序号
        
        Returns:
            int: 下一个序号
        """
        result = await self.session.execute(
            select(func.count()).select_from(Project)
        )
        count = result.scalar_one()
        return count + 1
# noqa  Mi80OmFIVnBZMlhsa0pYb2phTTZlV00wUlE9PTpkYzE0YjExMg==
    
    async def identifier_exists(self, identifier: str) -> bool:
        """
        检查标识符是否已存在

        Args:
            identifier: 项目标识符

        Returns:
            bool: 是否存在
        """
        result = await self.session.execute(
            select(func.count()).select_from(Project)
            .where(Project.identifier == identifier)
        )
        return result.scalar_one() > 0
# noqa  My80OmFIVnBZMlhsa0pYb2phTTZlV00wUlE9PTpkYzE0YjExMg==

    async def delete(self, instance: Project) -> None:
        """
        删除项目及相关数据

        Args:
            instance: 要删除的项目
        """
        project_id = instance.id

        # 先删除与项目相关的所有附件
        # 这比依赖数据库级联更安全，因为 attachments 通过 entity_id 关联到不同实体
        await self.session.execute(
            delete(Attachment).where(Attachment.project_id == project_id)
        )

        # 删除项目（数据库级联会自动删除 folders, test_cases 等其他关联）
        await self.session.delete(instance)
        await self.session.flush()

