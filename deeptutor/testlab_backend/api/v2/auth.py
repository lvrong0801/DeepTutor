from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import JSONResponse

from deeptutor.testlab_backend.api.deps import CurrentUserDep, UserServiceDep, get_optional_current_user
from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.schemas.auth import LoginRequest, TokenResponse, UserInfo
from deeptutor.testlab_backend.security.jwt import create_access_token

router = APIRouter(prefix="/auth", tags=["认证管理"])


@router.post("/login", response_model=TokenResponse)
async def login(data: LoginRequest, response: Response, user_service: UserServiceDep):
    user = await user_service.authenticate(data.email, data.password)
    if not user:
        raise HTTPException(status_code=401, detail="邮箱或密码错误")

    token = create_access_token(user.id, user.email)

    response.set_cookie(
        key="access_token",
        value=token,
        httponly=True,
        secure=False,
        samesite="lax",
        path="/",
        max_age=60 * 60 * 24 * 7,  # 与 JWT 一致：7 天
    )

    return TokenResponse(
        access_token=token,
        user=UserInfo(
            id=user.id,
            email=user.email,
            username=user.username,
            is_active=user.is_active,
            role=user.role,
        ),
    )


@router.post("/logout")
async def logout(response: Response):
    response.delete_cookie(key="access_token", path="/")
    return {"message": "已退出登录"}


@router.get("/me")
async def get_me(current_user: Optional[User] = Depends(get_optional_current_user)):
    if not current_user:
        return {"authenticated": False}
    return {
        "authenticated": True,
        "id": current_user.id,
        "email": current_user.email,
        "username": current_user.username,
        "is_active": current_user.is_active,
        "role": current_user.role,  # RBAC Phase A: 前端据此决定显示 admin 入口
        "is_admin": current_user.role == "admin",  # 冗余布尔方便前端 if
    }


@router.post("/refresh")
async def refresh_token(response: Response, current_user: CurrentUserDep):
    """续期 token，重置 cookie 和 JWT 过期时间"""
    token = create_access_token(current_user.id, current_user.email)
    response.set_cookie(
        key="access_token",
        value=token,
        httponly=True,
        secure=False,
        samesite="lax",
        path="/",
        max_age=60 * 60 * 24 * 7,
    )
    return {"access_token": token}


@router.get("/token")
async def get_token(current_user: CurrentUserDep):
    """返回当前用户的 JWT token，供 LangGraph SDK 使用"""
    token = create_access_token(current_user.id, current_user.email)
    return {"access_token": token}
