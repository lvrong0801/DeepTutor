from typing import Optional
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.repositories.user_repo import UserRepository
from deeptutor.testlab_backend.schemas.user import UserCreate, UserUpdate
from deeptutor.testlab_backend.security.password import hash_password, verify_password


class UserService:
    def __init__(self, db: AsyncSession):
        self.repo = UserRepository(db)

    async def authenticate(self, email: str, password: str) -> Optional[User]:
        user = await self.repo.get_by_email(email)
        if not user or not user.is_active:
            return None
        if not verify_password(password, user.password_hash):
            return None
        return user

    async def get_by_id(self, user_id: UUID) -> Optional[User]:
        return await self.repo.get_by_id(user_id)

    async def list_users(self, offset: int, limit: int) -> tuple[list[User], int]:
        users = await self.repo.get_all(offset=offset, limit=limit)
        total = await self.repo.count()
        return users, total

    async def create_user(self, data: UserCreate) -> User:
        return await self.repo.create(
            email=data.email,
            username=data.username,
            password_hash=hash_password(data.password),
            is_active=data.is_active,
        )

    async def update_user(self, user: User, data: UserUpdate) -> User:
        update_data = data.model_dump(exclude_unset=True)
        if "password" in update_data:
            update_data["password_hash"] = hash_password(update_data.pop("password"))
        return await self.repo.update(user, **update_data)

    async def delete_user(self, user: User) -> None:
        await self.repo.delete(user)
