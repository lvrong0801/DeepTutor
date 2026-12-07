# -*- coding: utf-8 -*-
"""生成 app/services/test_case_service.py"""
import os

BASE = r"D:\A-lvrong\PythonProject\ai-automatic-test-platform\backend"

content = '''"""
测试用例服务

处理测试用例相关的业务逻辑
"""


from typing import Optional
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.test_case import TestCase
from app.models.user import User
from app.repositories.test_case_repo import TestCaseRepository
from app.repositories.project_repo import ProjectRepository
from app.repositories.folder_repo import FolderRepository
from app.schemas.test_case import (
    TestCaseCreate,
    TestCaseUpdate,
    TestCaseInfo,
    TestStepInfo,
)
from app.schemas.enums import TestCaseTemplate
from app.utils.exceptions import NotFoundException, BadRequestException
from app.utils.identifier import generate_test_case_identifier
from sqlalchemy import select


class TestCaseService:
    """
    测试用例服务类

    处理测试用例相关的业务逻辑
    """

    def __init__(self, session: AsyncSession):
        self.session = session
        self.repo = TestCaseRepository(session)
        self.project_repo = ProjectRepository(session)
        self.folder_repo = FolderRepository(session)

    async def _get_project_by_identifier(self, identifier: str):
        """获取项目，不存在则抛出异常"""
        project = await self.project_repo.get_by_identifier(identifier)
        if not project:
            raise NotFoundException(resource_type="项目", resource_id=identifier)
        return project

    async def _get_user_by_email(self, email: str) -> Optional[User]:
        """根据邮箱获取用户"""
        result = await self.session.execute(
            select(User).where(User.email == email)
        )
        return result.scalar_one_or_none()

    def _to_info(self, tc: TestCase) -> TestCaseInfo:
        """将模型转换为响应模型"""
        return TestCaseInfo(
            id=tc.id,
            identifier=tc.identifier,
            project_id=tc.project_id,
            folder_id=tc.folder_id,
            name=tc.name,
            description=tc.description,
            preconditions=tc.preconditions,
            priority=tc.priority,
            state=tc.state,
            test_case_type=tc.test_case_type,
            template=tc.template,
            feature=tc.feature,
            scenario=tc.scenario,
            background=tc.background,
            automation_status=tc.automation_status,
            custom_fields=tc.custom_fields,
            issues=tc.issues,
            owner_id=tc.owner_id,
            created_by=tc.created_by,
            last_updated_by=tc.last_updated_by,
            version=tc.version,
            created_at=tc.created_at,
            updated_at=tc.updated_at,
            steps=[
                TestStepInfo(
                    id=s.id,
                    step_number=s.step_number,
                    action=s.action,
                    expected_result=s.expected_result,
                )
                for s in (tc.steps or [])
            ],
            tags=[t.name for t in (tc.tags or [])],
        )

    async def create_test_case(
        self,
        project_identifier: str,
        folder_id: UUID,
        data: TestCaseCreate,
        created_by: UUID,
    ) -> TestCaseInfo:
        """创建测试用例"""
        project = await self._get_project_by_identifier(project_identifier)

        # 校验文件夹归属
        folder = await self.folder_repo.get_by_id(folder_id)
        if not folder or folder.project_id != project.id:
            raise NotFoundException(resource_type="文件夹", resource_id=str(folder_id))

        # BDD 模板校验
        if data.template == TestCaseTemplate.TEST_CASE_BDD:
            if not data.feature or not data.scenario:
                raise BadRequestException("BDD 测试用例必须提供 feature 和 scenario")

        # 解析负责人
        owner_id: Optional[UUID] = None
        if data.owner:
            owner = await self._get_user_by_email(data.owner)
            if owner:
                owner_id = owner.id

        # 生成唯一标识符
        identifier = generate_test_case_identifier()
        while await self.repo.identifier_exists(identifier):
            identifier = generate_test_case_identifier()

        # 创建用例
        tc = TestCase(
            project_id=project.id,
            folder_id=folder_id,
            identifier=identifier,
            name=data.name,
            description=data.description,
            preconditions=data.preconditions,
            priority=data.priority,
            state=data.status,
            test_case_type=data.case_type,
            template=data.template,
            feature=data.feature,
            scenario=data.scenario,
            background=data.background,
            automation_status=data.automation_status,
            custom_fields=data.custom_fields,
            issues=data.issues,
            owner_id=owner_id,
            created_by=created_by,
            last_updated_by=created_by,
        )
        self.session.add(tc)
        await self.session.flush()

        # 普通模板：写入测试步骤
        if data.template == TestCaseTemplate.TEST_CASE and data.test_case_steps:
            for idx, step in enumerate(data.test_case_steps, start=1):
                await self.repo.add_step(
                    test_case_id=tc.id,
                    step_number=idx,
                    action=step.step,
                    expected_result=step.result,
                )

        # 标签
        if data.tags:
            for tag_name in data.tags:
                tag = await self.repo.get_or_create_tag(project.id, tag_name)
                await self.repo.add_tag_to_test_case(tc.id, tag)

        await self.session.flush()
        await self.session.refresh(tc)
        # 重新加载关联
        tc = await self.repo.get_by_id_with_relations(tc.id)
        return self._to_info(tc)

    async def update_test_case(
        self,
        project_identifier: str,
        test_case_identifier: str,
        data: TestCaseUpdate,
        updated_by: UUID,
    ) -> TestCaseInfo:
        """更新测试用例"""
        project = await self._get_project_by_identifier(project_identifier)

        tc = await self.repo.get_by_identifier(test_case_identifier)
        if not tc or tc.project_id != project.id:
            raise NotFoundException(resource_type="测试用例", resource_id=test_case_identifier)

        # 更新标量字段
        if data.name is not None:
            tc.name = data.name
        if data.description is not None:
            tc.description = data.description
        if data.preconditions is not None:
            tc.preconditions = data.preconditions
        if data.priority is not None:
            tc.priority = data.priority
        if data.status is not None:
            tc.state = data.status
        if data.case_type is not None:
            tc.test_case_type = data.case_type
        if data.folder_id is not None:
            folder = await self.folder_repo.get_by_id(data.folder_id)
            if not folder or folder.project_id != project.id:
                raise NotFoundException(resource_type="文件夹", resource_id=str(data.folder_id))
            tc.folder_id = data.folder_id
        if data.automation_status is not None:
            tc.automation_status = data.automation_status
        if data.custom_fields is not None:
            tc.custom_fields = data.custom_fields
        if data.issues is not None:
            tc.issues = data.issues
        if data.feature is not None:
            tc.feature = data.feature
        if data.scenario is not None:
            tc.scenario = data.scenario
        if data.background is not None:
            tc.background = data.background

        # 负责人
        if data.owner is not None:
            owner = await self._get_user_by_email(data.owner)
            tc.owner_id = owner.id if owner else None

        # 测试步骤：整体替换
        if data.test_case_steps is not None:
            # 删除旧步骤
            for step in list(tc.steps or []):
                await self.session.delete(step)
            await self.session.flush()
            # 写入新步骤
            for idx, step in enumerate(data.test_case_steps, start=1):
                await self.repo.add_step(
                    test_case_id=tc.id,
                    step_number=idx,
                    action=step.step,
                    expected_result=step.result,
                )

        # 标签：整体替换
        if data.tags is not None:
            await self.repo.clear_test_case_tags(tc.id)
            for tag_name in data.tags:
                tag = await self.repo.get_or_create_tag(project.id, tag_name)
                await self.repo.add_tag_to_test_case(tc.id, tag)

        tc.last_updated_by = updated_by
        tc.version = (tc.version or 1) + 1

        await self.session.flush()
        tc = await self.repo.get_by_id_with_relations(tc.id)
        return self._to_info(tc)

    async def get_test_case(
        self,
        project_identifier: str,
        test_case_identifier: str,
    ) -> TestCaseInfo:
        """获取测试用例详情"""
        project = await self._get_project_by_identifier(project_identifier)

        tc = await self.repo.get_by_identifier(test_case_identifier)
        if not tc or tc.project_id != project.id:
            raise NotFoundException(resource_type="测试用例", resource_id=test_case_identifier)

        return self._to_info(tc)
'''

path = os.path.join(BASE, "app", "services", "test_case_service.py")
with open(path, "w", encoding="utf-8") as f:
    f.write(content)
print("written:", path, os.path.getsize(path), "bytes")
