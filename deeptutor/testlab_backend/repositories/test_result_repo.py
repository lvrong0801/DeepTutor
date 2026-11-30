"""
测试结果仓储

提供测试结果数据访问层
参考: https://www.browserstack.com/docs/test-management/api-reference/test-results
"""
"""
版权所有 (c) 2023-2026 北京慧测信息技术有限公司(但问智能) 保留所有权利。

本代码版权归北京慧测信息技术有限公司(但问智能)所有，仅用于学习交流目的，未经公司商业授权，
不得用于任何商业用途，包括但不限于商业环境部署、售卖或以任何形式进行商业获利。违者必究。

授权商业应用请联系微信：huice666
"""

# pragma: no cover  MC80OmFIVnBZMlhsa0pYb2phTTZjMDFFVnc9PTpmZGZiNjJjYg==

from typing import Optional
from uuid import UUID

from sqlalchemy import select, func, and_, or_
from sqlalchemy.orm import selectinload, joinedload
from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.models.test_result import TestResult, TestStepResult
from deeptutor.testlab_backend.models.test_case import TestCase
from deeptutor.testlab_backend.schemas.enums import TestResultStatus


class TestResultRepository:
    """测试结果数据仓储"""
    
    def __init__(self, session: AsyncSession):
        self.session = session
    
    async def get_by_id(self, result_id: UUID) -> Optional[TestResult]:
        """根据 ID 获取测试结果"""
        stmt = (
            select(TestResult)
            .options(selectinload(TestResult.step_results))
            .where(TestResult.id == result_id)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()
    
    async def get_list(
        self,
        test_run_id: UUID,
        test_case_id: Optional[UUID] = None,
        status: Optional[TestResultStatus] = None,
        configuration_id: Optional[int] = None,
        offset: int = 0,
        limit: int = 30,
    ) -> tuple[list[TestResult], int]:
        """获取测试结果列表"""
        conditions = [TestResult.test_run_id == test_run_id]
# fmt: off  MS80OmFIVnBZMlhsa0pYb2phTTZjMDFFVnc9PTpmZGZiNjJjYg==
        
        if test_case_id:
            conditions.append(TestResult.test_case_id == test_case_id)
        if status:
            conditions.append(TestResult.status == status)
        if configuration_id is not None:
            conditions.append(TestResult.configuration_id == configuration_id)
        
        stmt = (
            select(TestResult)
            .options(joinedload(TestResult.test_case))
            .where(and_(*conditions))
            .order_by(TestResult.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        
        count_stmt = (
            select(func.count())
            .select_from(TestResult)
            .where(and_(*conditions))
        )
        
        result = await self.session.execute(stmt)
        count_result = await self.session.execute(count_stmt)
        
        return list(result.scalars().unique().all()), count_result.scalar() or 0
# fmt: off  Mi80OmFIVnBZMlhsa0pYb2phTTZjMDFFVnc9PTpmZGZiNjJjYg==
    
    async def get_history(
        self,
        test_run_id: UUID,
        test_case_id: UUID,
        configuration_id: Optional[int] = None,
        offset: int = 0,
        limit: int = 30,
    ) -> tuple[list[TestResult], int]:
        """获取测试用例在测试运行中的历史结果"""
        conditions = [
            TestResult.test_run_id == test_run_id,
            TestResult.test_case_id == test_case_id,
        ]
        if configuration_id is not None:
            conditions.append(TestResult.configuration_id == configuration_id)
        
        stmt = (
            select(TestResult)
            .where(and_(*conditions))
            .order_by(TestResult.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        
        count_stmt = (
            select(func.count())
            .select_from(TestResult)
            .where(and_(*conditions))
        )
        
        result = await self.session.execute(stmt)
        count_result = await self.session.execute(count_stmt)
        
        return list(result.scalars().all()), count_result.scalar() or 0
# pylint: disable  My80OmFIVnBZMlhsa0pYb2phTTZjMDFFVnc9PTpmZGZiNjJjYg==
    
    async def get_latest(
        self,
        test_run_id: UUID,
        test_case_id: UUID,
        configuration_id: Optional[int] = None,
    ) -> Optional[TestResult]:
        """获取最新的测试结果"""
        conditions = [
            TestResult.test_run_id == test_run_id,
            TestResult.test_case_id == test_case_id,
        ]
        if configuration_id is not None:
            conditions.append(TestResult.configuration_id == configuration_id)
        
        stmt = (
            select(TestResult)
            .options(selectinload(TestResult.step_results))
            .where(and_(*conditions))
            .order_by(TestResult.created_at.desc())
            .limit(1)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()
    
    async def create(self, test_result: TestResult) -> TestResult:
        """创建测试结果"""
        self.session.add(test_result)
        await self.session.flush()
        return test_result
    
    async def create_bulk(self, test_results: list[TestResult]) -> list[TestResult]:
        """批量创建测试结果"""
        for tr in test_results:
            self.session.add(tr)
        await self.session.flush()
        return test_results
    
    async def delete(self, test_result: TestResult) -> None:
        """删除测试结果"""
        await self.session.delete(test_result)
        await self.session.flush()

