"""
API 依赖注入

提供 API 路由所需的依赖项(测试用例 + API/Web 自动化测试功能域)
"""

from typing import Annotated, Optional
from uuid import UUID

from fastapi import Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.config.database import get_db, get_mongodb
from deeptutor.testlab_backend.config.settings import settings
from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.services.project_service import ProjectService
from deeptutor.testlab_backend.services.folder_service import FolderService
from deeptutor.testlab_backend.services.user_service import UserService
from deeptutor.testlab_backend.services.test_run_service import TestRunService
from deeptutor.testlab_backend.services.test_result_service import TestResultService
from deeptutor.testlab_backend.services.test_plan_service import TestPlanService
from deeptutor.testlab_backend.services.api_test_service import APITestService
from deeptutor.testlab_backend.services.pentest_service import PentestService
from deeptutor.testlab_backend.services.android_test_service import AndroidTestService
from deeptutor.testlab_backend.services.web_function_service import WebFunctionService
from deeptutor.testlab_backend.security.jwt import decode_access_token, get_token_from_request

from deeptutor.testlab_backend.schemas.pagination import PaginationParams


async def get_project_service(
    db: AsyncSession = Depends(get_db),
) -> ProjectService:
    """获取项目服务实例"""
    return ProjectService(db)


async def get_folder_service(
    db: AsyncSession = Depends(get_db),
) -> FolderService:
    """获取文件夹服务实例"""
    return FolderService(db)


async def get_test_run_service(
    db: AsyncSession = Depends(get_db),
    mongodb=Depends(get_mongodb),
) -> TestRunService:
    """获取测试运行服务实例"""
    return TestRunService(db, mongodb)


async def get_test_result_service(
    db: AsyncSession = Depends(get_db),
) -> TestResultService:
    """获取测试结果服务实例"""
    return TestResultService(db)


async def get_test_plan_service(
    db: AsyncSession = Depends(get_db),
) -> TestPlanService:
    """获取测试计划服务实例"""
    return TestPlanService(db)


async def get_api_test_service(
    db: AsyncSession = Depends(get_db),
    mongodb=Depends(get_mongodb),
) -> APITestService:
    """获取 API 测试服务实例"""
    return APITestService(db, mongodb)


async def get_pentest_service(
    db: AsyncSession = Depends(get_db),
    mongodb=Depends(get_mongodb),
) -> PentestService:
    """获取渗透测试服务实例"""
    return PentestService(db, mongodb)


async def get_android_test_service(
    db: AsyncSession = Depends(get_db),
) -> AndroidTestService:
    """获取 Android 测试服务实例"""
    return AndroidTestService(db)


async def get_web_function_service(
    db: AsyncSession = Depends(get_db),
) -> WebFunctionService:
    """获取 Web 功能服务实例"""
    return WebFunctionService(db)


async def get_user_service(
    db: AsyncSession = Depends(get_db),
) -> UserService:
    return UserService(db)


def get_pagination_params(
    p: int = Query(
        default=1,
        ge=1,
        description="页码,从 1 开始",
    ),
    page_size: int = Query(
        default=settings.pagination_default_size,
        ge=1,
        le=settings.pagination_max_size,
        description=f"每页数量,默认 {settings.pagination_default_size},最大 {settings.pagination_max_size}",
    ),
) -> PaginationParams:
    """获取分页参数"""
    return PaginationParams(
        p=p,
        page_size=page_size,
    )


# 类型别名,用于依赖注入
ProjectServiceDep = Annotated[ProjectService, Depends(get_project_service)]
FolderServiceDep = Annotated[FolderService, Depends(get_folder_service)]
UserServiceDep = Annotated[UserService, Depends(get_user_service)]
TestRunServiceDep = Annotated[TestRunService, Depends(get_test_run_service)]
TestResultServiceDep = Annotated[TestResultService, Depends(get_test_result_service)]
TestPlanServiceDep = Annotated[TestPlanService, Depends(get_test_plan_service)]
APITestServiceDep = Annotated[APITestService, Depends(get_api_test_service)]
PentestServiceDep = Annotated[PentestService, Depends(get_pentest_service)]
AndroidTestServiceDep = Annotated[AndroidTestService, Depends(get_android_test_service)]
WebFunctionServiceDep = Annotated[WebFunctionService, Depends(get_web_function_service)]
PaginationDep = Annotated[PaginationParams, Depends(get_pagination_params)]
DbSessionDep = Annotated[AsyncSession, Depends(get_db)]


async def get_current_user(request: Request, db: AsyncSession = Depends(get_db)) -> User:
    repo = UserService(db)
    if settings.auth_disabled:  # 本机免登:直接映射默认管理员
        user = await repo.get_by_id(UUID(settings.default_user_id))
        if user and user.is_active:
            return user
        raise HTTPException(status_code=401, detail="默认管理员不存在或已禁用")

    token = get_token_from_request(request)
    payload = decode_access_token(token)
    user_id = UUID(payload["sub"])

    user = await repo.get_by_id(user_id)
    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="用户不存在或已禁用")
    return user


async def get_optional_current_user(request: Request, db: AsyncSession = Depends(get_db)) -> Optional[User]:
    if settings.auth_disabled:  # 本机免登
        try:
            return await UserService(db).get_by_id(UUID(settings.default_user_id))
        except Exception:
            return None
    try:
        token = get_token_from_request(request)
        payload = decode_access_token(token)
        user_id = UUID(payload["sub"])
        repo = UserService(db)
        user = await repo.get_by_id(user_id)
        return user if user and user.is_active else None
    except Exception:
        return None


async def get_current_user_id(request: Request) -> UUID:
    if settings.auth_disabled:  # 本机免登
        return UUID(settings.default_user_id)

    # Agent 内部工具调用通道:携带匹配的 X-Internal-Token 时映射为默认系统用户
    internal_token = request.headers.get("X-Internal-Token")
    if (
        internal_token
        and settings.internal_api_token
        and internal_token == settings.internal_api_token
    ):
        return UUID(settings.default_user_id)

    token = get_token_from_request(request)
    payload = decode_access_token(token)
    return UUID(payload["sub"])


CurrentUserIdDep = Annotated[UUID, Depends(get_current_user_id)]
CurrentUserDep = Annotated[User, Depends(get_current_user)]
