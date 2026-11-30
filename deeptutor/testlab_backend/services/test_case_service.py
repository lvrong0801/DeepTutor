"""
测试用例服务

处理测试用例相关的业务逻辑
"""


from typing import Any, Optional
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.models.test_case import TestCase
from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.repositories.test_case_repo import TestCaseRepository
from deeptutor.testlab_backend.repositories.project_repo import ProjectRepository
from deeptutor.testlab_backend.repositories.folder_repo import FolderRepository
from deeptutor.testlab_backend.schemas.test_case import (
    TestCaseCreate,
    TestCaseUpdate,
    TestCaseInfo,
    TestStepInfo,
)
from deeptutor.testlab_backend.schemas.enums import TestCaseTemplate
from deeptutor.testlab_backend.utils.exceptions import (
    NotFoundException, BadRequestException, ConflictException,
)
from deeptutor.testlab_backend.utils.identifier import generate_test_case_identifier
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
            tags=self._ordered_tags(tc),
        )

    @staticmethod
    def _ordered_tags(tc: TestCase, preferred: Optional[list[str]] = None) -> list[str]:
        present = {tag.name for tag in (tc.tags or [])}
        if preferred is None:
            return sorted(present)
        # Provider replacement inputs establish their one-shot snapshot order;
        # unrelated attributes are not silently dropped from shared updates.
        return list(dict.fromkeys(preferred)) + sorted(present.difference(preferred))

    async def create_test_case(
        self,
        project_identifier: str,
        folder_id: Optional[UUID],
        data: TestCaseCreate,
        created_by: UUID,
    ) -> TestCaseInfo:
        """创建测试用例"""
        project = await self._get_project_by_identifier(project_identifier)

        # The DSH Provider binds no folder in the model arguments. A missing
        # folder stays null; existing product routes still validate their own folder.
        if folder_id is not None:
            folder = await self.folder_repo.get_by_id(folder_id)
            if not folder or folder.project_id != project.id:
                raise NotFoundException(resource_type="文件夹", resource_id=str(folder_id))

        requested_tags = list(data.tags) if data.tags is not None else None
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
        result = self._to_info(tc)
        if requested_tags is not None:
            result.tags = self._ordered_tags(tc, requested_tags)
        return result

    async def update_test_case(
        self,
        project_identifier: str,
        test_case_identifier: str,
        data: TestCaseUpdate,
        updated_by: UUID,
        expected_version: Optional[int] = None,
    ) -> TestCaseInfo:
        """Update with an optional optimistic expectation for legacy callers.

        The Provider always passes expected_version. Lock the candidate parent
        rows before comparing versions or replacing any step/tag relations.
        """
        project = await self._get_project_by_identifier(project_identifier)
        tc = await self.repo.get_in_project(project.id, test_case_identifier, for_update=True)
        if tc is not None:
            tc = await self.repo.get_by_id_with_relations(tc.id)
        if not tc or tc.project_id != project.id:
            raise NotFoundException(resource_type="测试用例", resource_id=test_case_identifier)
        if expected_version is not None and tc.version != expected_version:
            raise ConflictException("测试用例版本冲突，请重新读取后再修改")
        original_template = tc.template

        # Explicit null is a replacement, not omission. folder_id remains immutable.
        aliases = {"status": "state", "case_type": "test_case_type"}
        replacements: dict[str, Any] = {}
        for key, value in data.model_dump(exclude_unset=True).items():
            target = aliases.get(key, key)
            if target in {
                "name", "description", "preconditions", "state", "test_case_type",
                "priority", "automation_status", "custom_fields", "issues",
                "feature", "scenario", "background",
            }:
                replacements[target] = value
        if any(key in replacements for key in ("feature", "scenario", "background")) and original_template != TestCaseTemplate.TEST_CASE_BDD:
            raise BadRequestException("BDD 字段仅可用于 BDD 测试用例")

        replacement_fields = data.model_fields_set
        if original_template == TestCaseTemplate.TEST_CASE:
            if "test_case_steps" in replacement_fields and not data.test_case_steps:
                raise BadRequestException("普通测试用例必须至少包含一个测试步骤")
        else:
            next_feature = data.feature if "feature" in replacement_fields else tc.feature
            next_scenario = data.scenario if "scenario" in replacement_fields else tc.scenario
            if not next_feature or not next_scenario:
                raise BadRequestException("BDD 测试用例必须提供 feature 和 scenario")
        if "template" in replacements:
            raise BadRequestException("模板不可修改")
        for key, value in replacements.items():
            setattr(tc, key, value)

        # 负责人
        if "owner" in replacement_fields:
            owner = await self._get_user_by_email(data.owner) if data.owner else None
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
        # Bulk association-table changes do not update the already-loaded
        # many-to-many collection. Expire both relations before eager reloading.
        self.session.expire(tc, ["steps", "tags"])
        tc = await self.repo.get_by_id_with_relations(tc.id)
        result = self._to_info(tc)
        if data.tags is not None:
            result.tags = self._ordered_tags(tc, data.tags)
        return result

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
