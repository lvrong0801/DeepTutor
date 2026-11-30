"""
项目成员管理接口

路径: /api/v2/projects/{project_identifier}/members/*
读: 需 can_view_project(查不到按 404,不透露存在)
写: 需 can_manage_project_members

注意:与项目其它资源接口一致,路径段用 identifier(如 "PR-0001"),
内部再解析成 UUID 给 permissions / service 层使用——避免前端在
ProjectInfo(只暴露 identifier) 与 members 接口之间做额外 mapping。
"""

from uuid import UUID

from fastapi import APIRouter, HTTPException, status

from deeptutor.testlab_backend.api.deps import (
    CurrentUserDep,
    DbSessionDep,
)
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.project_member import ProjectMember
from deeptutor.testlab_backend.schemas.admin_user import (
    ProjectMemberAdd,
    ProjectMemberOut,
    ProjectMemberRoleUpdate,
)
from deeptutor.testlab_backend.schemas.common import MessageResponse, SuccessResponse
from deeptutor.testlab_backend.security.permissions import (
    can_manage_project_members,
    can_view_project,
)
from deeptutor.testlab_backend.services.project_member_service import (
    ProjectMemberService,
)

router = APIRouter(
    prefix="/projects/{project_identifier}/members",
    tags=["project-members"],
)


async def _resolve_project(db, project_identifier: str) -> Project:
    """
    把 URL 上的 project_identifier 解析成 Project ORM;不存在 404。

    Args:
        db: 数据库会话
        project_identifier: 项目标识符(如 "PR-0001")

    Returns:
        Project: 存在的项目

    Raises:
        HTTPException 404: 项目不存在
    """
    from sqlalchemy import select

    result = await db.execute(
        select(Project).where(Project.identifier == project_identifier)
    )
    project = result.scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    return project


def _to_out(m: ProjectMember) -> ProjectMemberOut:
    """
    ORM → 出参 schema(合并 join 出的 user 信息)。

    Args:
        m: ProjectMember ORM(需先 load user relationship)

    Returns:
        ProjectMemberOut
    """
    return ProjectMemberOut(
        id=m.id,
        project_id=m.project_id,
        user_id=m.user_id,
        role=m.role,
        invited_by=m.invited_by,
        created_at=m.created_at,
        updated_at=m.updated_at,
        user_email=m.user.email if m.user else None,
        username=m.user.username if m.user else None,
    )


@router.get(
    "",
    response_model=SuccessResponse[list[ProjectMemberOut]],
    summary="列出项目成员",
    description="必须 can_view",
)
async def list_members(
    project_identifier: str,
    current_user: CurrentUserDep,
    db: DbSessionDep,
) -> SuccessResponse[list[ProjectMemberOut]]:
    """
    列项目成员

    Args:
        project_identifier: 项目标识符(如 "PR-0001")
        current_user: 当前登录用户
        db: 数据库会话

    Returns:
        SuccessResponse[list[ProjectMemberOut]]: 成员列表
    """
    project = await _resolve_project(db, project_identifier)
    if not await can_view_project(db, current_user, project.id):
        raise HTTPException(status_code=404, detail="项目不存在")

    service = ProjectMemberService(db)
    members = await service.list_members(project.id)
    return SuccessResponse(success=True, data=[_to_out(m) for m in members])


@router.post(
    "",
    response_model=SuccessResponse[ProjectMemberOut],
    status_code=status.HTTP_201_CREATED,
    summary="添加项目成员",
    description="必须 can_manage(owner 或 admin)",
)
async def add_member(
    project_identifier: str,
    data: ProjectMemberAdd,
    current_user: CurrentUserDep,
    db: DbSessionDep,
) -> SuccessResponse[ProjectMemberOut]:
    """
    添加成员

    Args:
        project_identifier: 项目标识符
        data: 白名单入参
        current_user: 当前登录用户
        db: 数据库会话

    Returns:
        SuccessResponse[ProjectMemberOut]: 新成员
    """
    project = await _resolve_project(db, project_identifier)
    if not await can_manage_project_members(db, current_user, project.id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="无权管理项目成员",
        )

    service = ProjectMemberService(db)
    member = await service.add_member(
        project_id=project.id,
        user_id=data.user_id,
        role=data.role,
        invited_by=current_user.id,
    )
    await db.commit()

    # join user 后再返回,避免 lazy load 触发 MissingGreenlet
    members = await service.list_members(project.id)
    result = next((m for m in members if m.id == member.id), None)
    return SuccessResponse(
        success=True,
        data=_to_out(result) if result else _to_out(member),
    )


@router.delete(
    "/{user_id}",
    response_model=MessageResponse,
    summary="移除项目成员",
    description="必须 can_manage;不能移除 owner;不能移除最后一个成员",
)
async def remove_member(
    project_identifier: str,
    user_id: UUID,
    current_user: CurrentUserDep,
    db: DbSessionDep,
) -> MessageResponse:
    """
    移除项目成员

    Args:
        project_identifier: 项目标识符
        user_id: 目标用户 UUID
        current_user: 当前登录用户
        db: 数据库会话

    Returns:
        MessageResponse: 删除结果
    """
    project = await _resolve_project(db, project_identifier)
    if not await can_manage_project_members(db, current_user, project.id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="无权管理项目成员",
        )

    service = ProjectMemberService(db)
    await service.remove_member(project.id, user_id)
    await db.commit()
    return MessageResponse(success=True, message=f"已移除成员 {user_id}")


@router.patch(
    "/{user_id}",
    response_model=SuccessResponse[ProjectMemberOut],
    summary="修改成员角色",
    description="必须 can_manage;不能改/不能改成 owner",
)
async def update_member_role(
    project_identifier: str,
    user_id: UUID,
    data: ProjectMemberRoleUpdate,
    current_user: CurrentUserDep,
    db: DbSessionDep,
) -> SuccessResponse[ProjectMemberOut]:
    """
    PATCH 成员角色

    Args:
        project_identifier: 项目标识符
        user_id: 目标用户 UUID
        data: 白名单入参
        current_user: 当前登录用户
        db: 数据库会话

    Returns:
        SuccessResponse[ProjectMemberOut]: 更新后的成员
    """
    project = await _resolve_project(db, project_identifier)
    if not await can_manage_project_members(db, current_user, project.id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="无权管理项目成员",
        )

    service = ProjectMemberService(db)
    member = await service.update_member_role(project.id, user_id, data.role)
    await db.commit()

    members = await service.list_members(project.id)
    result = next((m for m in members if m.id == member.id), None)
    return SuccessResponse(
        success=True,
        data=_to_out(result) if result else _to_out(member),
    )
