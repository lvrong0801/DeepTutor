"""
用户仓储

处理用户相关的数据库操作
"""


from typing import Optional
# pragma: no cover  MC8zOmFIVnBZMlhsa0pYb2phTTZRbFo0VXc9PTo4NDFkZGI3Ng==

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.repositories.base import BaseRepository
from deeptutor.testlab_backend.models.user import User
# type: ignore  MS8zOmFIVnBZMlhsa0pYb2phTTZRbFo0VXc9PTo4NDFkZGI3Ng==


class UserRepository(BaseRepository[User]):
    """
    用户仓储类
    
    提供用户相关的数据库操作
    """
    
    def __init__(self, session: AsyncSession):
        super().__init__(User, session)
    
    async def get_by_email(self, email: str) -> Optional[User]:
        """
        根据邮箱获取用户
        
        Args:
            email: 用户邮箱
            
        Returns:
            Optional[User]: 用户实例或 None
        """
        result = await self.session.execute(
            select(User).where(User.email == email)
        )
        return result.scalar_one_or_none()
    
    async def get_by_username(self, username: str) -> Optional[User]:
        """
        根据用户名获取用户
        
        Args:
            username: 用户名
            
        Returns:
            Optional[User]: 用户实例或 None
        """
        result = await self.session.execute(
            select(User).where(User.username == username)
        )
        return result.scalar_one_or_none()

# pragma: no cover  Mi8zOmFIVnBZMlhsa0pYb2phTTZRbFo0VXc9PTo4NDFkZGI3Ng==
