# -*- coding: utf-8 -*-
"""生成 app/api/v2/test_cases.py"""
import os

BASE = r"D:\A-lvrong\PythonProject\ai-automatic-test-platform\backend"

content = '''"""
测试用例管理 API

提供测试用例的创建、查询、更新接口
"""


from uuid import UUID

from fastapi import APIRouter, status

from app.api.deps import DbSessionDep, CurrentUserIdDep
from app.schemas.common import SuccessResponse
from app.schemas.test_case import TestCaseCreate, TestCaseUpdate, TestCaseInfo
from app.services.test_case_service import TestCaseService


router = APIRouter(prefix="/projects/{project_identifier}")


@router.post(
    "/folders/{folder_id}/test-cases",
    response_model=SuccessResponse[TestCaseInfo],
    status_code=status.HTTP_201_CREATED,
    summary="创建测试用例",
    description="在指定文件夹下创建测试用例（支持普通模板与 BDD 模板）",
)
async def create_test_case(
    project_identifier: str,
    folder_id: UUID,
    data: TestCaseCreate,
    db: DbSessionDep,
    current_user_id: CurrentUserIdDep,
) -> SuccessResponse[TestCaseInfo]:
    """创建测试用例"""
    service = TestCaseService(db)
    tc = await service.create_test_case(
        project_identifier=project_identifier,
        folder_id=folder_id,
        data=data,
        created_by=current_user_id,
    )
    await db.commit()
    return SuccessResponse(success=True, data=tc)


@router.get(
    "/test-cases/{test_case_identifier}",
    response_model=SuccessResponse[TestCaseInfo],
    summary="获取测试用例详情",
    description="根据标识符（TC-xxx）或 UUID 获取测试用例详情",
)
async def get_test_case(
    project_identifier: str,
    test_case_identifier: str,
    db: DbSessionDep,
) -> SuccessResponse[TestCaseInfo]:
    """获取测试用例详情"""
    service = TestCaseService(db)
    tc = await service.get_test_case(project_identifier, test_case_identifier)
    return SuccessResponse(success=True, data=tc)


@router.patch(
    "/test-cases/{test_case_identifier}",
    response_model=SuccessResponse[TestCaseInfo],
    summary="更新测试用例",
    description="更新指定测试用例的信息（部分字段更新）",
)
async def update_test_case(
    project_identifier: str,
    test_case_identifier: str,
    data: TestCaseUpdate,
    db: DbSessionDep,
    current_user_id: CurrentUserIdDep,
) -> SuccessResponse[TestCaseInfo]:
    """更新测试用例"""
    service = TestCaseService(db)
    tc = await service.update_test_case(
        project_identifier=project_identifier,
        test_case_identifier=test_case_identifier,
        data=data,
        updated_by=current_user_id,
    )
    await db.commit()
    return SuccessResponse(success=True, data=tc)
'''

path = os.path.join(BASE, "app", "api", "v2", "test_cases.py")
with open(path, "w", encoding="utf-8") as f:
    f.write(content)
print("written:", path, os.path.getsize(path), "bytes")
