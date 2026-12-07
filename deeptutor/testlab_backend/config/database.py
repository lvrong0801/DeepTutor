"""
数据库连接配置

管理 PostgreSQL 和 MongoDB 的连接
"""

from __future__ import annotations

from typing import TYPE_CHECKING, AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from deeptutor.testlab_backend.config.settings import settings

if TYPE_CHECKING:
    from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase
# pylint: disable  MC80OmFIVnBZMlhsa0pYb2phTTZkelpKZEE9PToyOWNhODU3MQ==


# ==================== PostgreSQL 配置 ====================

# 创建异步引擎
engine = create_async_engine(
    settings.postgres_url,
    echo=settings.debug,
    pool_pre_ping=True,
    pool_size=10,
    max_overflow=20,
)

# 创建异步会话工厂
async_session_factory = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)


class Base(DeclarativeBase):
    """SQLAlchemy 声明式基类"""
    pass

# pylint: disable  MS80OmFIVnBZMlhsa0pYb2phTTZkelpKZEE9PToyOWNhODU3MQ==

async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """
    获取数据库会话的依赖注入函数
    
    Yields:
        AsyncSession: 异步数据库会话
    """
    async with async_session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def init_db() -> None:
    """初始化数据库表（开发态使用）。

    生产环境一律走 ``alembic upgrade head``。这里的 ``create_all`` 只在
    ``settings.debug`` 模式下被 [app/main.py](app/main.py) 调用，方便
    快速搭建本地或测试环境。
    """
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


# ==================== MongoDB 配置 ====================

class MongoDB:
    """MongoDB 连接管理器"""
    
    client: AsyncIOMotorClient = None
    database: AsyncIOMotorDatabase = None
# type: ignore  Mi80OmFIVnBZMlhsa0pYb2phTTZkelpKZEE9PToyOWNhODU3MQ==
    
    @classmethod
    async def connect(cls) -> None:
        """只在应用实际请求 MongoDB 时加载驱动并连接。"""
        from motor.motor_asyncio import AsyncIOMotorClient

        cls.client = AsyncIOMotorClient(settings.mongodb_url)
        cls.database = cls.client[settings.mongodb_db]
# pylint: disable  My80OmFIVnBZMlhsa0pYb2phTTZkelpKZEE9PToyOWNhODU3MQ==
    
    @classmethod
    async def disconnect(cls) -> None:
        """关闭 MongoDB 连接"""
        if cls.client:
            cls.client.close()
    
    @classmethod
    def get_database(cls) -> AsyncIOMotorDatabase:
        """获取数据库实例"""
        return cls.database


async def get_mongodb() -> AsyncIOMotorDatabase:
    """
    获取 MongoDB 数据库的依赖注入函数
    
    Returns:
        AsyncIOMotorDatabase: MongoDB 数据库实例
    """
    return MongoDB.get_database()

