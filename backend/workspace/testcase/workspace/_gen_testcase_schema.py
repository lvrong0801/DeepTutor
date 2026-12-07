# -*- coding: utf-8 -*-
"""生成 app/schemas/test_case.py"""
import os

BASE = r"D:\A-lvrong\PythonProject\ai-automatic-test-platform\backend"

content = '''"""
测试用例 Schemas

定义测试用例创建、更新、响应的数据模型
"""


from datetime import datetime
from typing import Optional, Any
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.enums import (
    Priority,
    TestCaseState,
    TestCaseType,
    TestCaseTemplate,
    AutomationStatus,
)


class TestStepInput(BaseModel):
    """测试步骤输入"""
    step: str = Field(..., description="操作步骤描述")
    result: Optional[str] = Field(None, description="预期结果")


class TestStepInfo(BaseModel):
    """测试步骤响应"""
    id: UUID
    step_number: int
    action: str
    expected_result: Optional[str] = None

    class Config:
        from_attributes = True


class TestCaseCreate(BaseModel):
    """创建测试用例请求"""
    name: str = Field(..., min_length=1, max_length=500, description="测试用例名称")
    description: Optional[str] = Field(None, description="测试用例描述")
    preconditions: Optional[str] = Field(None, description="前置条件")
    priority: Priority = Field(default=Priority.MEDIUM, description="优先级")
    status: TestCaseState = Field(default=TestCaseState.NEW, description="状态")
    case_type: TestCaseType = Field(default=TestCaseType.FUNCTIONAL, description="测试类型")
    owner: Optional[str] = Field(None, description="负责人邮箱")
    tags: Optional[list[str]] = Field(None, description="标签列表")
    issues: Optional[list[Any]] = Field(None, description="关联的 Jira issues")
    automation_status: AutomationStatus = Field(
        default=AutomationStatus.NOT_AUTOMATED, description="自动化状态"
    )
    custom_fields: Optional[dict[str, Any]] = Field(None, description="自定义字段")
    template: TestCaseTemplate = Field(default=TestCaseTemplate.TEST_CASE, description="模板类型")
    test_case_steps: Optional[list[TestStepInput]] = Field(None, description="测试步骤列表")
    feature: Optional[str] = Field(None, description="BDD Feature 描述")
    scenario: Optional[str] = Field(None, description="BDD Scenario 描述")
    background: Optional[str] = Field(None, description="BDD Background 描述")


class TestCaseUpdate(BaseModel):
    """更新测试用例请求（所有字段可选）"""
    name: Optional[str] = Field(None, min_length=1, max_length=500)
    description: Optional[str] = None
    preconditions: Optional[str] = None
    priority: Optional[Priority] = None
    status: Optional[TestCaseState] = None
    case_type: Optional[TestCaseType] = None
    folder_id: Optional[UUID] = None
    owner: Optional[str] = None
    tags: Optional[list[str]] = None
    issues: Optional[list[Any]] = None
    automation_status: Optional[AutomationStatus] = None
    custom_fields: Optional[dict[str, Any]] = None
    test_case_steps: Optional[list[TestStepInput]] = None
    feature: Optional[str] = None
    scenario: Optional[str] = None
    background: Optional[str] = None


class TestCaseInfo(BaseModel):
    """测试用例响应"""
    id: UUID
    identifier: str
    project_id: UUID
    folder_id: Optional[UUID] = None
    name: str
    description: Optional[str] = None
    preconditions: Optional[str] = None
    priority: Priority
    state: TestCaseState
    test_case_type: TestCaseType
    template: TestCaseTemplate
    feature: Optional[str] = None
    scenario: Optional[str] = None
    background: Optional[str] = None
    automation_status: AutomationStatus
    custom_fields: Optional[dict[str, Any]] = None
    issues: Optional[list[Any]] = None
    owner_id: Optional[UUID] = None
    created_by: UUID
    last_updated_by: Optional[UUID] = None
    version: int
    created_at: datetime
    updated_at: datetime
    steps: list[TestStepInfo] = []
    tags: list[str] = []

    class Config:
        from_attributes = True
'''

path = os.path.join(BASE, "app", "schemas", "test_case.py")
with open(path, "w", encoding="utf-8") as f:
    f.write(content)
print("written:", path, os.path.getsize(path), "bytes")
