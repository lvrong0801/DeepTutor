"""
项目管理 API

提供项目的 CRUD 操作接口
参考: https://www.browserstack.com/docs/test-management/api-reference/projects
"""

# noqa  MC80OmFIVnBZMlhsa0pYb2phTTZhVVp3V2c9PTo5MjdkNTM4MA==

from uuid import UUID

from fastapi import APIRouter, status
from sqlalchemy import select as _sa_select
from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.api.deps import (
    ProjectServiceDep,
    PaginationDep,
    CurrentUserIdDep,
    CurrentUserDep,
    DbSessionDep,
)
from deeptutor.testlab_backend.schemas.project import ProjectCreate, ProjectUpdate, ProjectInfo
from deeptutor.testlab_backend.schemas.common import SuccessResponse, MessageResponse
from deeptutor.testlab_backend.schemas.pagination import PaginatedResponse, PaginationInfo
from deeptutor.testlab_backend.config.settings import settings
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.security.permissions import (
    PROJECT_ROLE_OWNER,
    ROLE_ADMIN,
    user_accessible_project_ids,
)
from deeptutor.testlab_backend.services.project_member_service import (
    ProjectMemberService,
)


router = APIRouter(prefix="/projects")


@router.get(
    "",
    response_model=PaginatedResponse[ProjectInfo],
    summary="获取项目列表",
    description="获取所有项目的列表，支持分页",
)
async def get_projects(
    service: ProjectServiceDep,
    pagination: PaginationDep,
    current_user: CurrentUserDep,
    db: DbSessionDep,
) -> PaginatedResponse[ProjectInfo]:
    """
    获取项目列表

    - **p**: 页码，从 1 开始
    - **page_size**: 每页数量，默认 30，最大 300

    RBAC: admin 全表;user 只能看到自己在 project_members 里的项目
    """
    offset = (pagination.page - 1) * pagination.page_size

    accessible_ids = None
    if current_user.role != ROLE_ADMIN:
        accessible_ids = await user_accessible_project_ids(db, current_user.id)

    projects, total = await service.get_projects(offset, pagination.page_size, accessible_ids)
    
    # 计算分页信息
    total_pages = (total + pagination.page_size - 1) // pagination.page_size
    base_url = f"{settings.api_prefix}/projects"
    
    prev_url = None
    if pagination.page > 1:
        prev_url = f"{base_url}?p={pagination.page - 1}&page_size={pagination.page_size}"
    
    next_url = None
    if pagination.page < total_pages:
        next_url = f"{base_url}?p={pagination.page + 1}&page_size={pagination.page_size}"
# type: ignore  MS80OmFIVnBZMlhsa0pYb2phTTZhVVp3V2c9PTo5MjdkNTM4MA==
    
    return PaginatedResponse(
        success=True,
        data=projects,
        info=PaginationInfo(
            page=pagination.page,
            page_size=pagination.page_size,
            count=len(projects),
            total=total,
            prev=prev_url,
            next=next_url,
        ),
    )

# pragma: no cover  Mi80OmFIVnBZMlhsa0pYb2phTTZhVVp3V2c9PTo5MjdkNTM4MA==

@router.get(
    "/{project_identifier}",
    response_model=SuccessResponse[ProjectInfo],
    summary="获取项目详情",
    description="根据项目标识符获取项目详细信息",
)
async def get_project(
    project_identifier: str,
    service: ProjectServiceDep,
) -> SuccessResponse[ProjectInfo]:
    """
    获取项目详情
    
    - **project_identifier**: 项目标识符，如 PR-1234
    """
    project = await service.get_project(project_identifier)
    return SuccessResponse(success=True, data=project)


@router.post(
    "",
    response_model=SuccessResponse[ProjectInfo],
    status_code=status.HTTP_201_CREATED,
    summary="创建项目",
    description="创建一个新项目",
)
async def create_project(
    data: ProjectCreate,
    service: ProjectServiceDep,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
) -> SuccessResponse[ProjectInfo]:
    """
    创建项目
    
    - **name**: 项目名称（必填）
    - **description**: 项目描述（可选）
    - **team_id**: 关联的团队 ID 列表（可选）
    """
    project = await service.create_project(data, current_user_id)

    # RBAC: 创建者自动成为该项目 owner(service.create_project 提交前 flush 出了 identifier,
    # 用 identifier 反查 project_id 最稳,不依赖 returned ProjectInfo 的 id 字段可能为空)
    _result = await db.execute(
        _sa_select(Project.id).where(Project.identifier == project.identifier)
    )
    _project_id = _result.scalar_one()
    member_service = ProjectMemberService(db)
    await member_service.add_member(
        project_id=_project_id,
        user_id=current_user_id,
        role=PROJECT_ROLE_OWNER,
        invited_by=None,
    )
    await db.commit()
    return SuccessResponse(success=True, data=project)


@router.patch(
    "/{project_identifier}",
    response_model=SuccessResponse[ProjectInfo],
    summary="更新项目",
    description="更新指定项目的信息",
)
async def update_project(
    project_identifier: str,
    data: ProjectUpdate,
    service: ProjectServiceDep,
    db: DbSessionDep,
) -> SuccessResponse[ProjectInfo]:
    """
    更新项目

    - **project_identifier**: 项目标识符，如 PR-1234
    - **name**: 项目名称（可选）
    - **description**: 项目描述（可选）

    只更新请求体中提供的字段
    """
    project = await service.update_project(project_identifier, data)
    await db.commit()
    return SuccessResponse(success=True, data=project)


@router.delete(
    "/{project_identifier}",
    response_model=MessageResponse,
    summary="删除项目",
    description="删除指定的项目及其所有关联数据",
)
async def delete_project(
    project_identifier: str,
    service: ProjectServiceDep,
    db: DbSessionDep,
) -> MessageResponse:
    """
    删除项目

    - **project_identifier**: 项目标识符，如 PR-1234

    注意: 删除项目将同时删除该项目下的所有文件夹和测试用例
    """
    message = await service.delete_project(project_identifier)
    await db.commit()
    return MessageResponse(success=True, message=message)

# fmt: off  My80OmFIVnBZMlhsa0pYb2phTTZhVVp3V2c9PTo5MjdkNTM4MA==
