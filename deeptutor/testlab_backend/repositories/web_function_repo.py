"""
Web 功能仓储

处理 Web 功能和子功能相关的数据库操作
"""
"""
版权所有 (c) 2023-2026 北京慧测信息技术有限公司(但问智能) 保留所有权利。

本代码版权归北京慧测信息技术有限公司(但问智能)所有，仅用于学习交流目的，未经公司商业授权，
不得用于任何商业用途，包括但不限于商业环境部署、售卖或以任何形式进行商业获利。违者必究。

授权商业应用请联系微信：huice666
"""


import re
from typing import Optional
from uuid import UUID

from sqlalchemy import Integer, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from deeptutor.testlab_backend.repositories.base import BaseRepository
from deeptutor.testlab_backend.models.web_function import WebFunction, WebSubFunction


class WebFunctionRepository(BaseRepository[WebFunction]):
    """Web 功能仓储类"""

    def __init__(self, session: AsyncSession):
        super().__init__(WebFunction, session)

    async def get_by_identifier(self, identifier: str) -> Optional[WebFunction]:
        """
        根据标识符获取 Web 功能

        Args:
            identifier: Web 功能标识符 (WF-xxx)

        Returns:
            Optional[WebFunction]: Web 功能实例或 None
        """
        result = await self.session.execute(
            select(WebFunction)
            .options(selectinload(WebFunction.sub_functions))
            .options(selectinload(WebFunction.web_tests))
            .where(WebFunction.identifier == identifier)
        )
        return result.scalar_one_or_none()

    async def get_by_id_with_relations(self, id: UUID) -> Optional[WebFunction]:
        """根据 ID 获取 Web 功能（包含关联数据）"""
        result = await self.session.execute(
            select(WebFunction)
            .options(selectinload(WebFunction.sub_functions))
            .options(selectinload(WebFunction.web_tests))
            .options(selectinload(WebFunction.project))
            .where(WebFunction.id == id)
        )
        return result.scalar_one_or_none()

    async def get_by_project(
        self,
        project_id: UUID,
        offset: int = 0,
        limit: int = 20,
        search: Optional[str] = None,
    ) -> tuple[list[WebFunction], int]:
        """
        获取项目下的 Web 功能列表

        Args:
            project_id: 项目 ID
            offset: 偏移量
            limit: 限制数量
            search: 搜索关键词

        Returns:
            tuple[list[WebFunction], int]: Web 功能列表和总数
        """
        query = select(WebFunction).where(WebFunction.project_id == project_id)

        # 搜索过滤
        if search:
            query = query.where(
                (WebFunction.name.ilike(f"%{search}%")) |
                (WebFunction.identifier.ilike(f"%{search}%")) |
                (WebFunction.display_name.ilike(f"%{search}%"))
            )

        # 获取总数
        count_result = await self.session.execute(
            select(func.count()).select_from(query.subquery())
        )
        total = count_result.scalar_one()
# pragma: no cover  MC80OmFIVnBZMlhsa0pYb2phTTZTbWcxU2c9PTowODhlNmJiNA==

        # 获取数据
        query = query.order_by(WebFunction.sort_order, WebFunction.created_at.desc())
        query = query.offset(offset).limit(limit)

        result = await self.session.execute(query)
        items = list(result.scalars().all())

        return items, total

    async def get_unfiled_by_project(
        self,
        project_id: UUID,
        offset: int = 0,
        limit: int = 20,
        search: Optional[str] = None,
    ) -> tuple[list[WebFunction], int]:
        """
        获取项目下未归档(根目录)的 Web 功能列表

        Args:
            project_id: 项目 ID
            offset: 偏移量
            limit: 限制数量
            search: 搜索关键词

        Returns:
            tuple[list[WebFunction], int]: Web 功能列表和总数
        """
        query = select(WebFunction).where(
            WebFunction.project_id == project_id,
            WebFunction.folder_id.is_(None),
        )

        # 搜索过滤
        if search:
            query = query.where(
                (WebFunction.name.ilike(f"%{search}%")) |
                (WebFunction.identifier.ilike(f"%{search}%")) |
                (WebFunction.display_name.ilike(f"%{search}%"))
            )

        # 获取总数
        count_result = await self.session.execute(
            select(func.count()).select_from(query.subquery())
        )
        total = count_result.scalar_one()

        # 获取数据
        query = query.order_by(WebFunction.sort_order, WebFunction.created_at.desc())
        query = query.offset(offset).limit(limit)

        result = await self.session.execute(query)
        items = list(result.scalars().all())

        return items, total

    async def get_by_folder(
        self,
        folder_id: UUID,
        offset: int = 0,
        limit: int = 20,
        search: Optional[str] = None,
    ) -> tuple[list[WebFunction], int]:
        """
        获取文件夹下的 Web 功能列表

        Args:
            folder_id: 文件夹 ID
            offset: 偏移量
            limit: 限制数量
            search: 搜索关键词

        Returns:
            tuple[list[WebFunction], int]: Web 功能列表和总数
        """
        query = select(WebFunction).where(WebFunction.folder_id == folder_id)

        # 搜索过滤
        if search:
            query = query.where(
                (WebFunction.name.ilike(f"%{search}%")) |
                (WebFunction.identifier.ilike(f"%{search}%")) |
                (WebFunction.display_name.ilike(f"%{search}%"))
            )

        # 获取总数
        count_result = await self.session.execute(
            select(func.count()).select_from(query.subquery())
        )
        total = count_result.scalar_one()

        # 获取数据
        query = query.order_by(WebFunction.sort_order, WebFunction.created_at.desc())
        query = query.offset(offset).limit(limit)

        result = await self.session.execute(query)
        items = list(result.scalars().all())

        return items, total

    async def get_next_identifier(self, project_id: UUID) -> str:
        """
        生成下一个 Web 功能标识符

        格式: WF-1001, WF-1002, ...

        identifier 是全局唯一字段；使用全局事务锁和全局序列，避免不同
        项目各自生成 WF-1001 而被数据库拒绝。提交/回滚时锁自动释放。

        Args:
            project_id: 项目 ID

        Returns:
            str: 下一个标识符
        """
        await self._acquire_xact_lock("wf_identifier:global")
# pragma: no cover  MS80OmFIVnBZMlhsa0pYb2phTTZTbWcxU2c9PTowODhlNmJiNA==

        if self.session.bind.dialect.name == "sqlite":
            rows = (await self.session.execute(select(WebFunction.identifier))).scalars().all()
            numbers = [int(value[3:]) for value in rows if re.fullmatch(r"WF-\d+", value or "")]
            return f"WF-{max(numbers, default=1000) + 1}"
        # 取数字后缀的最大值（按 INT 比较，避免字符串排序在跨位数时翻车）
        numeric_part = cast(
            func.regexp_replace(WebFunction.identifier, r"^\D+", ""),
            Integer,
        )
        result = await self.session.execute(
            select(func.max(numeric_part))
            .where(WebFunction.identifier.op("~")(r"^WF-\d+$"))
        )
        max_number = result.scalar_one_or_none()
        next_number = (max_number or 1000) + 1

        return f"WF-{next_number}"

    async def get_count_by_project(self, project_id: UUID) -> int:
        """获取项目下的 Web 功能总数"""
        result = await self.session.execute(
            select(func.count()).select_from(WebFunction).where(
                WebFunction.project_id == project_id
            )
        )
        return result.scalar_one()


class WebSubFunctionRepository(BaseRepository[WebSubFunction]):
    """Web 子功能仓储类"""

    def __init__(self, session: AsyncSession):
        super().__init__(WebSubFunction, session)

    async def get_by_identifier(self, identifier: str) -> Optional[WebSubFunction]:
        """
        根据标识符获取 Web 子功能

        Args:
            identifier: Web 子功能标识符 (WSF-xxx)

        Returns:
            Optional[WebSubFunction]: Web 子功能实例或 None
        """
        result = await self.session.execute(
            select(WebSubFunction)
            .options(selectinload(WebSubFunction.function))
            .options(selectinload(WebSubFunction.web_tests))
            .where(WebSubFunction.identifier == identifier)
        )
        return result.scalar_one_or_none()

    async def get_by_id_with_relations(self, id: UUID) -> Optional[WebSubFunction]:
        """根据 ID 获取 Web 子功能（包含关联数据）"""
        result = await self.session.execute(
            select(WebSubFunction)
            .options(selectinload(WebSubFunction.function))
            .options(selectinload(WebSubFunction.web_tests))
            .options(selectinload(WebSubFunction.project))
            .where(WebSubFunction.id == id)
        )
        return result.scalar_one_or_none()
# type: ignore  Mi80OmFIVnBZMlhsa0pYb2phTTZTbWcxU2c9PTowODhlNmJiNA==

    async def get_by_function(
        self,
        function_id: UUID,
        offset: int = 0,
        limit: int = 20,
        search: Optional[str] = None,
    ) -> tuple[list[WebSubFunction], int]:
        """
        获取功能下的子功能列表

        Args:
            function_id: 功能 ID
            offset: 偏移量
            limit: 限制数量
            search: 搜索关键词

        Returns:
            tuple[list[WebSubFunction], int]: 子功能列表和总数
        """
        query = select(WebSubFunction).where(WebSubFunction.function_id == function_id)

        # 搜索过滤
        if search:
            query = query.where(
                (WebSubFunction.name.ilike(f"%{search}%")) |
                (WebSubFunction.identifier.ilike(f"%{search}%")) |
                (WebSubFunction.display_name.ilike(f"%{search}%"))
            )

        # 获取总数
        count_result = await self.session.execute(
            select(func.count()).select_from(query.subquery())
        )
        total = count_result.scalar_one()

        # 获取数据
        query = query.order_by(
            WebSubFunction.sort_order,
            WebSubFunction.created_at,
            WebSubFunction.id,
        )
        query = query.offset(offset).limit(limit)

        result = await self.session.execute(query)
        items = list(result.scalars().all())

        return items, total

    async def get_by_project(
        self,
        project_id: UUID,
        offset: int = 0,
        limit: int = 20,
        search: Optional[str] = None,
    ) -> tuple[list[WebSubFunction], int]:
        """
        获取项目下的子功能列表

        Args:
            project_id: 项目 ID
            offset: 偏移量
            limit: 限制数量
            search: 搜索关键词

        Returns:
            tuple[list[WebSubFunction], int]: 子功能列表和总数
        """
        query = select(WebSubFunction).where(WebSubFunction.project_id == project_id)

        # 搜索过滤
        if search:
            query = query.where(
                (WebSubFunction.name.ilike(f"%{search}%")) |
                (WebSubFunction.identifier.ilike(f"%{search}%")) |
                (WebSubFunction.display_name.ilike(f"%{search}%"))
            )

        # 获取总数
        count_result = await self.session.execute(
            select(func.count()).select_from(query.subquery())
        )
        total = count_result.scalar_one()

        # 获取数据
        query = query.order_by(
            WebSubFunction.sort_order,
            WebSubFunction.created_at,
            WebSubFunction.id,
        )
        query = query.offset(offset).limit(limit)

        result = await self.session.execute(query)
        items = list(result.scalars().all())

        return items, total

    async def get_unfiled_by_project(
        self,
        project_id: UUID,
        offset: int = 0,
        limit: int = 20,
        search: Optional[str] = None,
    ) -> tuple[list[WebSubFunction], int]:
        """
        获取项目下未归档(根目录)的子功能列表

        Args:
            project_id: 项目 ID
            offset: 偏移量
            limit: 限制数量
            search: 搜索关键词

        Returns:
            tuple[list[WebSubFunction], int]: 子功能列表和总数
        """
        query = select(WebSubFunction).where(
            WebSubFunction.project_id == project_id,
            WebSubFunction.folder_id.is_(None),
        )

        # 搜索过滤
        if search:
            query = query.where(
                (WebSubFunction.name.ilike(f"%{search}%")) |
                (WebSubFunction.identifier.ilike(f"%{search}%")) |
                (WebSubFunction.display_name.ilike(f"%{search}%"))
            )

        # 获取总数
        count_result = await self.session.execute(
            select(func.count()).select_from(query.subquery())
        )
        total = count_result.scalar_one()

        # 获取数据
        query = query.order_by(
            WebSubFunction.sort_order,
            WebSubFunction.created_at,
            WebSubFunction.id,
        )
        query = query.offset(offset).limit(limit)

        result = await self.session.execute(query)
        items = list(result.scalars().all())

        return items, total

    async def get_by_folder(
        self,
        folder_id: UUID,
        offset: int = 0,
        limit: int = 20,
        search: Optional[str] = None,
    ) -> tuple[list[WebSubFunction], int]:
        """
        获取文件夹下的子功能列表

        Args:
            folder_id: 文件夹 ID
            offset: 偏移量
            limit: 限制数量
            search: 搜索关键词

        Returns:
            tuple[list[WebSubFunction], int]: 子功能列表和总数
        """
        query = select(WebSubFunction).where(WebSubFunction.folder_id == folder_id)

        # 搜索过滤
        if search:
            query = query.where(
                (WebSubFunction.name.ilike(f"%{search}%")) |
                (WebSubFunction.identifier.ilike(f"%{search}%")) |
                (WebSubFunction.display_name.ilike(f"%{search}%"))
            )

        # 获取总数
        count_result = await self.session.execute(
            select(func.count()).select_from(query.subquery())
        )
        total = count_result.scalar_one()

        # 获取数据
        query = query.order_by(
            WebSubFunction.sort_order,
            WebSubFunction.created_at,
            WebSubFunction.id,
        )
        query = query.offset(offset).limit(limit)

        result = await self.session.execute(query)
        items = list(result.scalars().all())

        return items, total

    async def get_next_identifier(self, project_id: UUID) -> str:
        """
        生成下一个 Web 子功能标识符

        格式: WSF-1001, WSF-1002, ...

        identifier 是全局唯一字段；使用全局事务锁和全局序列，避免不同
        项目各自生成 WF-1001 而被数据库拒绝。提交/回滚时锁自动释放。

        Args:
            project_id: 项目 ID

        Returns:
            str: 下一个标识符
        """
        await self._acquire_xact_lock("wsf_identifier:global")
# noqa  My80OmFIVnBZMlhsa0pYb2phTTZTbWcxU2c9PTowODhlNmJiNA==

        if self.session.bind.dialect.name == "sqlite":
            rows = (await self.session.execute(select(WebSubFunction.identifier))).scalars().all()
            numbers = [int(value[4:]) for value in rows if re.fullmatch(r"WSF-\d+", value or "")]
            return f"WSF-{max(numbers, default=1000) + 1}"
        numeric_part = cast(
            func.regexp_replace(WebSubFunction.identifier, r"^\D+", ""),
            Integer,
        )
        result = await self.session.execute(
            select(func.max(numeric_part))
            .where(WebSubFunction.identifier.op("~")(r"^WSF-\d+$"))
        )
        max_number = result.scalar_one_or_none()
        next_number = (max_number or 1000) + 1

        return f"WSF-{next_number}"

    async def get_count_by_project(self, project_id: UUID) -> int:
        """获取项目下的子功能总数"""
        result = await self.session.execute(
            select(func.count()).select_from(WebSubFunction).where(
                WebSubFunction.project_id == project_id
            )
        )
        return result.scalar_one()
