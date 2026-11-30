"""
admin 用户管理接口

路径: /api/v2/admin/users/*
全部要求 current_admin_user(role='admin'),否则 403
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select

from deeptutor.testlab_backend.api.deps import (
    CurrentUserDep,
    DbSessionDep,
    PaginationDep,
)
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.project_member import ProjectMember
from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.schemas.admin_user import (
    AdminResetPassword,
    AdminUserCreate,
    AdminUserOut,
    AdminUserUpdate,
    UserProjectMembershipOut,
    UserProjectMembershipUpdate,
)
from deeptutor.testlab_backend.schemas.pagination import (
    PaginatedResponse,
    PaginationInfo,
)
from deeptutor.testlab_backend.schemas.common import MessageResponse, SuccessResponse
from deeptutor.testlab_backend.security.password import hash_password
from deeptutor.testlab_backend.security.permissions import (
    PROJECT_ROLE_MEMBER,
    PROJECT_ROLE_OWNER,
    ROLE_ADMIN,
)
from deeptutor.testlab_backend.utils.exceptions import (
    BadRequestException,
    NotFoundException,
)

router = APIRouter(prefix="/admin/users", tags=["admin-users"])


async def get_current_admin_user(current_user: CurrentUserDep) -> User:
    """
    依赖:仅 role=='admin' 放行。

    Args:
        current_user: get_current_user 解出来的 user

    Returns:
        User: admin 用户

    Raises:
        HTTPException 403: 非 admin
    """
    if current_user.role != ROLE_ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="仅 admin 可访问",
        )
    return current_user


CurrentAdminDep = Annotated[User, Depends(get_current_admin_user)]


async def _count_admin(db) -> int:
    """
    当前 admin 总数(内部辅助)。

    Returns:
        int: admin 用户数
    """
    result = await db.execute(
        select(func.count()).select_from(User).where(User.role == ROLE_ADMIN)
    )
    return result.scalar_one()


@router.get(
    "",
    response_model=PaginatedResponse[AdminUserOut],
    summary="列出所有用户",
    description="仅 admin;分页 + 全字段",
)
async def list_users(
    admin: CurrentAdminDep,
    db: DbSessionDep,
    pagination: PaginationDep,
) -> PaginatedResponse[AdminUserOut]:
    """
    列出所有用户

    Args:
        admin: 当前 admin
        db: 数据库会话
        pagination: 分页参数

    Returns:
        PaginatedResponse[AdminUserOut]: 用户分页
    """
    offset = (pagination.p - 1) * pagination.page_size
    result = await db.execute(
        select(User).order_by(User.created_at.desc()).offset(offset).limit(pagination.page_size)
    )
    users = list(result.scalars().all())
    total_result = await db.execute(select(func.count()).select_from(User))
    total = total_result.scalar_one()

    return PaginatedResponse(
        success=True,
        data=[AdminUserOut.model_validate(u) for u in users],
        info=PaginationInfo(
            page=pagination.p,
            page_size=pagination.page_size,
            count=len(users),
            total=total,
        ),
    )


@router.post(
    "",
    response_model=SuccessResponse[AdminUserOut],
    status_code=status.HTTP_201_CREATED,
    summary="创建用户",
    description="仅 admin;邮箱唯一",
)
async def create_user(
    data: AdminUserCreate,
    admin: CurrentAdminDep,
    db: DbSessionDep,
) -> SuccessResponse[AdminUserOut]:
    """
    创建用户;若勾选项目( deeptutor/testlab 一体管理 ),则同事务
    把该用户以 member 角色写入对应 project_members。

    Args:
        data: 白名单入参
        admin: 当前 admin
        db: 数据库会话

    Returns:
        SuccessResponse[AdminUserOut]: 新用户

    Raises:
        HTTPException 409: 邮箱已存在
        HTTPException 400: project_ids 包含不存在的项目 id
    """
    existing = await db.execute(select(User).where(User.email == data.email))
    if existing.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"邮箱 {data.email} 已被使用",
        )

    # 把 identifier 解析成 Project 实体,若不存在直接 400
    projects_to_join: list[Project] = []
    if data.project_identifiers:
        result = await db.execute(
            select(Project).where(Project.identifier.in_(data.project_identifiers))
        )
        projects_to_join = list(result.scalars().all())
        found = {p.identifier for p in projects_to_join}
        missing = [i for i in data.project_identifiers if i not in found]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"项目不存在: {', '.join(missing)}",
            )

    user = User(
        email=data.email,
        username=data.username,
        password_hash=hash_password(data.initial_password),
        role=data.role,
        is_active=data.is_active,
    )
    db.add(user)
    await db.flush()  # 先拿到 user.id 给 project_members 用

    # 同事务写 project_members; invited_by 记录为创建者
    for p in projects_to_join:
        db.add(
            ProjectMember(
                project_id=p.id,
                user_id=user.id,
                role=PROJECT_ROLE_MEMBER,
                invited_by=admin.id,
            )
        )

    await db.commit()
    await db.refresh(user)
    return SuccessResponse(success=True, data=AdminUserOut.model_validate(user))


@router.get(
    "/{user_id}",
    response_model=SuccessResponse[AdminUserOut],
    summary="用户详情",
    description="仅 admin",
)
async def get_user(
    user_id: UUID,
    admin: CurrentAdminDep,
    db: DbSessionDep,
) -> SuccessResponse[AdminUserOut]:
    """
    按 ID 取用户详情

    Args:
        user_id: 目标用户 UUID
        admin: 当前 admin
        db: 数据库会话

    Returns:
        SuccessResponse[AdminUserOut]: 用户详情
    """
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    return SuccessResponse(success=True, data=AdminUserOut.model_validate(user))


@router.patch(
    "/{user_id}",
    response_model=SuccessResponse[AdminUserOut],
    summary="修改用户",
    description="仅 admin;不能改自己 role",
)
async def update_user(
    user_id: UUID,
    data: AdminUserUpdate,
    admin: CurrentAdminDep,
    db: DbSessionDep,
) -> SuccessResponse[AdminUserOut]:
    """
    PATCH 用户

    Args:
        user_id: 目标用户 ID
        data: 白名单入参(仅显式提供的字段被更新)
        admin: 当前 admin
        db: 数据库会话

    Returns:
        SuccessResponse[AdminUserOut]: 更新后的用户

    Raises:
        HTTPException 400: 改自己 role / 把最后一个 admin 降级
        HTTPException 404: 用户不存在
        HTTPException 409: 改到的邮箱已存在
    """
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")

    update_data = data.model_dump(exclude_unset=True)

    # 不能改自己 role
    if "role" in update_data and user_id == admin.id:
        raise HTTPException(status_code=400, detail="不能修改自己的 role")

    # 把最后一个 admin 降级为 user 会让系统失去管理入口
    if (
        "role" in update_data
        and user.role == ROLE_ADMIN
        and update_data["role"] != ROLE_ADMIN
    ):
        if (await _count_admin(db)) <= 1:
            raise HTTPException(status_code=400, detail="不能降级最后一个 admin")

    # 邮箱唯一
    if "email" in update_data and update_data["email"] != user.email:
        existing = await db.execute(
            select(User).where(User.email == update_data["email"])
        )
        if existing.scalar_one_or_none():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"邮箱 {update_data['email']} 已被使用",
            )

    for field, value in update_data.items():
        setattr(user, field, value)

    await db.commit()
    await db.refresh(user)
    return SuccessResponse(success=True, data=AdminUserOut.model_validate(user))


@router.delete(
    "/{user_id}",
    response_model=MessageResponse,
    summary="删除用户",
    description="仅 admin;不能删自己,不能删最后一个 admin",
)
async def delete_user(
    user_id: UUID,
    admin: CurrentAdminDep,
    db: DbSessionDep,
) -> MessageResponse:
    """
    删除用户

    Args:
        user_id: 目标用户 ID
        admin: 当前 admin
        db: 数据库会话

    Returns:
        MessageResponse: 删除结果
    """
    if user_id == admin.id:
        raise HTTPException(status_code=400, detail="不能删除自己的账号")

    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")

    if user.role == ROLE_ADMIN and (await _count_admin(db)) <= 1:
        raise HTTPException(status_code=400, detail="不能删除最后一个 admin")

    await db.delete(user)
    await db.commit()
    return MessageResponse(success=True, message=f"用户 {user_id} 已删除")


@router.post(
    "/{user_id}/reset-password",
    response_model=MessageResponse,
    summary="重置用户密码",
    description="仅 admin",
)
async def reset_password(
    user_id: UUID,
    data: AdminResetPassword,
    admin: CurrentAdminDep,
    db: DbSessionDep,
) -> MessageResponse:
    """
    重置用户密码

    Args:
        user_id: 目标用户 ID
        data: 白名单入参
        admin: 当前 admin
        db: 数据库会话

    Returns:
        MessageResponse: 重置结果
    """
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")

    user.password_hash = hash_password(data.new_password)
    await db.commit()
    return MessageResponse(success=True, message="密码已重置")


@router.get(
    "/by-username/{username}/project-memberships",
    response_model=SuccessResponse[list[UserProjectMembershipOut]],
    summary="按 username 逆向查用户的项目归属",
    description=(
        "仅 admin。基座 JSON 账号与 testlab PG 账号在一体化建账号流程里共享同一份 username,"
        "这里的 by-username 就是按 PG user.username 查,不依赖 email。"
        "返回 [{project_identifier, project_name, role}]"
    ),
)
async def list_user_project_memberships_by_username(
    username: str,
    admin: CurrentAdminDep,
    db: DbSessionDep,
) -> SuccessResponse[list[UserProjectMembershipOut]]:
    """
    逆向:某用户在哪些项目(以 username 匹配 testlab PG user)。

    Args:
        username: 目标用户名(基座账号 username 与 testlab PG user.username 共享)
        admin: 当前 admin
        db: 数据库会话

    Returns:
        SuccessResponse[list[UserProjectMembershipOut]]: 该用户在哪些项目及其项目角色
    """
    result = await db.execute(select(User).where(User.username == username))
    target_user = result.scalar_one_or_none()
    if target_user is None:
        raise HTTPException(status_code=404, detail=f"用户 {username} 在 testlab 不存在")

    rows = await db.execute(
        select(Project.identifier, Project.name, ProjectMember.role)
        .select_from(ProjectMember)
        .join(Project, ProjectMember.project_id == Project.id)
        .where(ProjectMember.user_id == target_user.id)
        .order_by(Project.created_at.asc())
    )
    items = [
        UserProjectMembershipOut(
            project_identifier=identifier,
            project_name=name,
            role=role,
        )
        for identifier, name, role in rows.all()
    ]
    return SuccessResponse(success=True, data=items)


@router.put(
    "/by-username/{username}/project-memberships",
    response_model=SuccessResponse[list[UserProjectMembershipOut]],
    summary="按 username 全量覆盖某用户的项目归属",
    description=(
        "仅 admin;传目标 identifier 列表,diff 出 add/remove。"
        "保护规则:不能移除项目 owner / 不能移除项目最后一个成员。"
    ),
)
async def replace_user_project_memberships_by_username(
    username: str,
    data: UserProjectMembershipUpdate,
    admin: CurrentAdminDep,
    db: DbSessionDep,
) -> SuccessResponse[list[UserProjectMembershipOut]]:
    """
    让目标 identifier 列表变成该用户最终所属的项目集合。

    Args:
        username: 目标用户名(基座账号 username 与 testlab PG user.username 共享)
        data: 目标 identifier 列表
        admin: 当前 admin
        db: 数据库会话

    Returns:
        SuccessResponse[list[UserProjectMembershipOut]]: 覆盖后的最新归属

    Raises:
        HTTPException 400: identifier 不存在 / 需要移除 owner / 需要移除项目最后一个成员
        HTTPException 404: 用户不存在
    """
    result = await db.execute(select(User).where(User.username == username))
    target_user = result.scalar_one_or_none()
    if target_user is None:
        raise HTTPException(
            status_code=404, detail=f"用户 {username} 在 testlab 不存在"
        )

    user_id = target_user.id

    # 目标 identifier 去重、解析成 Project,缺项一次性 400
    target_identifiers = set(data.project_identifiers)
    projects: list[Project] = []
    if target_identifiers:
        project_rows = await db.execute(
            select(Project).where(Project.identifier.in_(target_identifiers))
        )
        projects = list(project_rows.scalars().all())
        found = {p.identifier for p in projects}
        missing = sorted(target_identifiers - found)
        if missing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"项目不存在: {', '.join(missing)}",
            )

    # 现有成员行: {project_id: ProjectMember}
    existing_rows = await db.execute(
        select(ProjectMember).where(ProjectMember.user_id == user_id)
    )
    existing = {m.project_id: m for m in existing_rows.scalars().all()}

    target_project_ids = {p.id for p in projects}
    to_add = target_project_ids - set(existing.keys())
    to_remove = set(existing.keys()) - target_project_ids

    # 保护规则:不能移除 owner、不能移除项目最后一个成员(沿用 service 层语义)
    from deeptutor.testlab_backend.services.project_member_service import (
        ProjectMemberService,
    )

    service = ProjectMemberService(db)
    remove_errors: list[str] = []
    for project_id in to_remove:
        member = existing[project_id]
        if member.role == PROJECT_ROLE_OWNER:
            # owner 不能被覆盖移除(尤其 admin 自己建的账号常有 owner)
            proj_row = await db.execute(
                select(Project.identifier, Project.name).where(Project.id == project_id)
            )
            idf, pname = proj_row.one()
            remove_errors.append(f"项目 {idf}({pname}) 的 owner 不能从此处移除")
            continue
        try:
            # service.remove_member 内部已含"最后一个成员"校验
            await service.remove_member(project_id, user_id)
        except BadRequestException as e:
            proj_row = await db.execute(
                select(Project.identifier, Project.name).where(Project.id == project_id)
            )
            idf, pname = proj_row.one()
            remove_errors.append(f"项目 {idf}({pname}): {e.message}")
        except NotFoundException:
            # 并发/边界场景被当作已移除,不报错
            pass
    if remove_errors:
        # 整个 PUT 作废,回滚任何东西都不写,统一回 400 并告诉 admin 哪些失败
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="; ".join(remove_errors),
        )

    # 新增 membership: 默认 member,invited_by=admin
    added_projects = [p for p in projects if p.id in to_add]
    for p in added_projects:
        db.add(
            ProjectMember(
                project_id=p.id,
                user_id=user_id,
                role=PROJECT_ROLE_MEMBER,
                invited_by=admin.id,
            )
        )

    await db.commit()
    return await list_user_project_memberships_by_username(username, admin, db)
