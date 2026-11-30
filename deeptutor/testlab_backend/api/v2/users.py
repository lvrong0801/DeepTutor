from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from deeptutor.testlab_backend.api.deps import CurrentUserDep, PaginationDep, UserServiceDep
from deeptutor.testlab_backend.schemas.pagination import PaginatedResponse, PaginationInfo
from deeptutor.testlab_backend.schemas.user import UserCreate, UserResponse, UserUpdate

router = APIRouter(prefix="/users", tags=["用户管理"])


@router.get("", response_model=PaginatedResponse[UserResponse])
async def list_users(
    user_service: UserServiceDep,
    pagination: PaginationDep,
):
    users, total = await user_service.list_users(
        offset=(pagination.p - 1) * pagination.page_size,
        limit=pagination.page_size,
    )
    return PaginatedResponse(
        success=True,
        data=[UserResponse.model_validate(u) for u in users],
        info=PaginationInfo(
            page=pagination.p,
            page_size=pagination.page_size,
            count=len(users),
            total=total,
        ),
    )


@router.post("", response_model=UserResponse)
async def create_user(
    data: UserCreate,
    user_service: UserServiceDep,
):
    existing = await user_service.repo.get_by_email(data.email)
    if existing:
        raise HTTPException(status_code=400, detail="邮箱已被使用")
    user = await user_service.create_user(data)
    return UserResponse.model_validate(user)


@router.get("/{user_id}", response_model=UserResponse)
async def get_user(
    user_id: UUID,
    user_service: UserServiceDep,
):
    user = await user_service.get_by_id(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    return UserResponse.model_validate(user)


@router.put("/{user_id}", response_model=UserResponse)
async def update_user(
    user_id: UUID,
    data: UserUpdate,
    user_service: UserServiceDep,
    current_user: CurrentUserDep,
):
    user = await user_service.get_by_id(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")

    if data.email and data.email != user.email:
        existing = await user_service.repo.get_by_email(data.email)
        if existing:
            raise HTTPException(status_code=400, detail="邮箱已被使用")

    user = await user_service.update_user(user, data)
    return UserResponse.model_validate(user)


@router.delete("/{user_id}")
async def delete_user(
    user_id: UUID,
    user_service: UserServiceDep,
    current_user: CurrentUserDep,
):
    if user_id == current_user.id:
        raise HTTPException(status_code=400, detail="不能删除自己的账号")

    user = await user_service.get_by_id(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")

    await user_service.delete_user(user)
    return {"message": "用户已删除"}
