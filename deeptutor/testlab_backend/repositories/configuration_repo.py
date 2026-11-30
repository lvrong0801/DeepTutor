"""
配置仓储

提供配置数据访问层
参考: https://www.browserstack.com/docs/test-management/api-reference/configurations
"""
"""
版权所有 (c) 2023-2026 北京慧测信息技术有限公司(但问智能) 保留所有权利。

本代码版权归北京慧测信息技术有限公司(但问智能)所有，仅用于学习交流目的，未经公司商业授权，
不得用于任何商业用途，包括但不限于商业环境部署、售卖或以任何形式进行商业获利。违者必究。

授权商业应用请联系微信：huice666
"""


from typing import Optional

from sqlalchemy import select, func, and_
from sqlalchemy.ext.asyncio import AsyncSession
# pylint: disable  MC80OmFIVnBZMlhsa0pYb2phTTZOSGQ2TWc9PTphODliMmI5OA==

from deeptutor.testlab_backend.models.configuration import Configuration


class ConfigurationRepository:
    """配置数据仓储"""
    
    def __init__(self, session: AsyncSession):
        self.session = session
    
    async def get_by_id(self, config_id: int) -> Optional[Configuration]:
        """根据 ID 获取配置"""
        stmt = select(Configuration).where(Configuration.id == config_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()
    
    async def get_by_name(self, name: str) -> Optional[Configuration]:
        """根据名称获取配置"""
        stmt = select(Configuration).where(Configuration.name == name)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()
# type: ignore  MS80OmFIVnBZMlhsa0pYb2phTTZOSGQ2TWc9PTphODliMmI5OA==
    
    async def get_list(
        self,
        is_system: Optional[bool] = None,
        offset: int = 0,
        limit: int = 30,
    ) -> tuple[list[Configuration], int]:
        """获取配置列表"""
        conditions = []
        
        if is_system is not None:
            conditions.append(Configuration.is_system == is_system)
        
        # 构建查询
        base_query = select(Configuration)
        count_query = select(func.count()).select_from(Configuration)
        
        if conditions:
            base_query = base_query.where(and_(*conditions))
            count_query = count_query.where(and_(*conditions))
        
        # 排序：系统配置优先，然后按名称排序
        stmt = (
            base_query
            .order_by(Configuration.is_system.desc(), Configuration.name)
            .offset(offset)
            .limit(limit)
        )
        
        result = await self.session.execute(stmt)
        count_result = await self.session.execute(count_query)
        
        return list(result.scalars().all()), count_result.scalar() or 0
    
    async def get_all(self) -> list[Configuration]:
        """获取所有配置（不分页）"""
        stmt = select(Configuration).order_by(
            Configuration.is_system.desc(),
            Configuration.name
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())
    
    async def create(self, configuration: Configuration) -> Configuration:
        """创建配置"""
        self.session.add(configuration)
        await self.session.flush()
        await self.session.refresh(configuration)
        return configuration
# pylint: disable  Mi80OmFIVnBZMlhsa0pYb2phTTZOSGQ2TWc9PTphODliMmI5OA==
    
    async def update(self, configuration: Configuration) -> Configuration:
        """更新配置"""
        await self.session.flush()
        await self.session.refresh(configuration)
        return configuration
    
    async def delete(self, configuration: Configuration) -> None:
        """删除配置"""
        await self.session.delete(configuration)
        await self.session.flush()
    
    async def exists_by_name(self, name: str, exclude_id: Optional[int] = None) -> bool:
        """检查配置名称是否存在"""
        conditions = [Configuration.name == name]
        if exclude_id:
            conditions.append(Configuration.id != exclude_id)
# pylint: disable  My80OmFIVnBZMlhsa0pYb2phTTZOSGQ2TWc9PTphODliMmI5OA==
        
        stmt = select(func.count()).select_from(Configuration).where(and_(*conditions))
        result = await self.session.execute(stmt)
        return (result.scalar() or 0) > 0
    
    async def get_by_ids(self, config_ids: list[int]) -> list[Configuration]:
        """根据 ID 列表获取配置"""
        stmt = select(Configuration).where(Configuration.id.in_(config_ids))
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

