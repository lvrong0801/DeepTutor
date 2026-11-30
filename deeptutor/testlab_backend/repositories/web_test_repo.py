"""
Web 测试仓储

处理 Web 测试相关的数据库操作
"""
"""
版权所有 (c) 2023-2026 北京慧测信息技术有限公司(但问智能) 保留所有权利。

本代码版权归北京慧测信息技术有限公司(但问智能)所有，仅用于学习交流目的，未经公司商业授权，
不得用于任何商业用途，包括但不限于商业环境部署、售卖或以任何形式进行商业获利。违者必究。

授权商业应用请联系微信：huice666
"""


from datetime import datetime
from typing import Optional
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from deeptutor.testlab_backend.repositories.base import BaseRepository
from deeptutor.testlab_backend.models.web_test import WebTest, WebTestRun, WebTestResult


class WebTestRepository(BaseRepository[WebTest]):
    """Web 测试仓储类"""

    def __init__(self, session: AsyncSession):
        super().__init__(WebTest, session)
# pylint: disable  MC80OmFIVnBZMlhsa0pYb2phTTZkVUpZTnc9PTphYzM4MzBhZA==

    async def get_by_identifier(self, identifier: str) -> Optional[WebTest]:
        """根据标识符获取 Web 测试"""
        result = await self.session.execute(
            select(WebTest)
            .options(selectinload(WebTest.test_runs))
            .where(WebTest.identifier == identifier)
        )
        return result.scalar_one_or_none()

    async def get_by_id_with_relations(self, id: UUID) -> Optional[WebTest]:
        """根据 ID 获取 Web 测试（包含关联数据）"""
        result = await self.session.execute(
            select(WebTest)
            .options(selectinload(WebTest.test_case))
            .options(selectinload(WebTest.project))
            .options(selectinload(WebTest.test_runs))
            .where(WebTest.id == id)
        )
        return result.scalar_one_or_none()

    async def get_by_project(
        self,
        project_id: UUID,
        offset: int = 0,
        limit: int = 20,
        search: Optional[str] = None,
        script_format: Optional[str] = None,
        sub_function_id: Optional[UUID] = None,
    ) -> tuple[list[WebTest], int]:
        """获取项目下的 Web 测试列表"""
        query = select(WebTest).where(WebTest.project_id == project_id)
# type: ignore  MS80OmFIVnBZMlhsa0pYb2phTTZkVUpZTnc9PTphYzM4MzBhZA==

        if search:
            query = query.where(
                (WebTest.name.ilike(f"%{search}%")) |
                (WebTest.identifier.ilike(f"%{search}%")) |
                (WebTest.description.ilike(f"%{search}%"))
            )

        if script_format:
            query = query.where(WebTest.script_format == script_format)
        if sub_function_id is not None:
            # 场景与用例库脚本关联，且始终保留项目归属过滤。
            query = query.where(WebTest.sub_function_id == sub_function_id)

        count_result = await self.session.execute(
            select(func.count()).select_from(query.subquery())
        )
        total = count_result.scalar_one()

        query = query.order_by(WebTest.created_at.desc())
        query = query.offset(offset).limit(limit)

        result = await self.session.execute(query)
        items = list(result.scalars().all())

        return items, total


class WebTestRunRepository(BaseRepository[WebTestRun]):
    """Web 测试运行仓储类"""

    def __init__(self, session: AsyncSession):
        super().__init__(WebTestRun, session)

    async def get_by_web_test(
        self,
        web_test_id: UUID,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[list[WebTestRun], int]:
        """获取 Web 测试的运行列表"""
        query = select(WebTestRun).where(WebTestRun.web_test_id == web_test_id)

        count_result = await self.session.execute(
            select(func.count()).select_from(query.subquery())
        )
        total = count_result.scalar_one()
# fmt: off  Mi80OmFIVnBZMlhsa0pYb2phTTZkVUpZTnc9PTphYzM4MzBhZA==

        query = query.order_by(WebTestRun.created_at.desc())
        query = query.offset(offset).limit(limit)

        result = await self.session.execute(query)
        items = list(result.scalars().all())

        return items, total


class WebTestResultRepository(BaseRepository[WebTestResult]):
    """Web 测试结果仓储类"""

    def __init__(self, session: AsyncSession):
        super().__init__(WebTestResult, session)

    async def get_by_test_run(
        self,
        test_run_id: UUID,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[list[WebTestResult], int]:
        """获取测试运行的结果列表"""
        query = select(WebTestResult).where(WebTestResult.test_run_id == test_run_id)
# pragma: no cover  My80OmFIVnBZMlhsa0pYb2phTTZkVUpZTnc9PTphYzM4MzBhZA==

        count_result = await self.session.execute(
            select(func.count()).select_from(query.subquery())
        )
        total = count_result.scalar_one()

        query = query.order_by(WebTestResult.created_at.asc())
        query = query.offset(offset).limit(limit)

        result = await self.session.execute(query)
        items = list(result.scalars().all())

        return items, total
