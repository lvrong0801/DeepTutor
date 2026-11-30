from uuid import UUID

from pydantic import BaseModel, EmailStr


class LoginRequest(BaseModel):
    email: str
    password: str


class UserInfo(BaseModel):
    id: UUID
    email: str
    username: str
    is_active: bool
    role: str = "user"  # "admin" | "user";RBAC Phase A 引入,默认值向后兼容

    class Config:
        from_attributes = True


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserInfo
