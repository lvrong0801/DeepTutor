"""
Web 功能服务

处理 Web 功能和子功能相关的业务逻辑
"""
"""
版权所有 (c) 2023-2026 北京慧测信息技术有限公司(但问智能) 保留所有权利。

本代码版权归北京慧测信息技术有限公司(但问智能)所有，仅用于学习交流目的，未经公司商业授权，
不得用于任何商业用途，包括但不限于商业环境部署、售卖或以任何形式进行商业获利。违者必究。

授权商业应用请联系微信：huice666
"""


from typing import Optional
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.models.web_function import WebFunction, WebSubFunction
from deeptutor.testlab_backend.repositories.web_function_repo import (
    WebFunctionRepository,
    WebSubFunctionRepository,
)
from deeptutor.testlab_backend.repositories.project_repo import ProjectRepository
from deeptutor.testlab_backend.repositories.folder_repo import FolderRepository
from deeptutor.testlab_backend.utils.exceptions import NotFoundException, ConflictException
from deeptutor.testlab_backend.services.web_test_case_stats import (
    sync_sub_function_case_counts,
)
# noqa  MC80OmFIVnBZMlhsa0pYb2phTTZkWGwxV1E9PTo2NjJjOTc1Yw==

_UNSET = object()


class WebFunctionService:
    """Web 功能服务类"""

    def __init__(self, session: AsyncSession):
        self.session = session
        self.web_function_repo = WebFunctionRepository(session)
        self.web_sub_function_repo = WebSubFunctionRepository(session)
        self.project_repo = ProjectRepository(session)
        self.folder_repo = FolderRepository(session)

    async def _get_project_by_identifier(self, identifier: str):
        """获取项目，不存在则抛出异常"""
        project = await self.project_repo.get_by_identifier(identifier)
        if not project:
            raise NotFoundException(resource_type="项目", resource_id=identifier)
        return project

    # ==================== Web 功能管理 ====================

    async def create_web_function(
        self,
        project_identifier: str,
        display_name: str,
        name: str,
        folder_id: Optional[str] = None,
        description: Optional[str] = None,
        base_url: Optional[str] = None,
        business_module: Optional[str] = None,
        navigation: Optional[dict] = None,
        pages: Optional[list] = None,
        tags: Optional[list] = None,
        custom_config: Optional[dict] = None,
        sort_order: int = 0,
    ) -> dict:
        """
        创建 Web 功能

        Args:
            project_identifier: 项目标识符
            display_name: 功能显示名称
            name: 功能名称（英文）
            folder_id: 所属文件夹 ID
            description: 功能描述
            base_url: 功能基础 URL
            business_module: 业务模块标识
            navigation: 导航配置
            pages: 包含的页面列表
            tags: 功能标签
            custom_config: 自定义配置
            sort_order: 排序顺序

        Returns:
            dict: 创建的 Web 功能信息
        """
        project = await self._get_project_by_identifier(project_identifier)
        identifier = await self.web_function_repo.get_next_identifier(project.id)

        web_function = await self.web_function_repo.create(
            project_id=project.id,
            identifier=identifier,
            display_name=display_name,
            name=name,
            folder_id=UUID(folder_id) if folder_id else None,
            description=description,
            base_url=base_url,
            business_module=business_module,
            navigation=navigation,
            pages=pages,
            tags=tags,
            custom_config=custom_config,
            sort_order=sort_order,
        )

        return {
            "id": str(web_function.id),
            "identifier": web_function.identifier,
            "display_name": web_function.display_name,
            "name": web_function.name,
            "description": web_function.description,
            "base_url": web_function.base_url,
            "business_module": web_function.business_module,
            "folder_id": str(web_function.folder_id) if web_function.folder_id else None,
            "total_sub_functions": web_function.total_sub_functions,
            "total_test_cases": web_function.total_test_cases,
            "total_test_runs": web_function.total_test_runs,
            "sort_order": web_function.sort_order,
            "created_at": web_function.created_at.isoformat(),
        }

    async def get_web_function(
        self,
        function_id: str,
    ) -> dict:
        """
        获取 Web 功能详情

        Args:
            function_id: Web 功能 ID

        Returns:
            dict: Web 功能详情
        """
        web_function = await self.web_function_repo.get_by_id_with_relations(
            UUID(function_id)
        )

        if not web_function:
            raise NotFoundException(resource_type="Web 功能", resource_id=function_id)

        verified_counts = await sync_sub_function_case_counts(
            self.session, web_function.sub_functions
        )
        # 任一场景无法核验时保留最后已知父级值；全部成功才提交新的汇总。
        if all(count is not None for count in verified_counts.values()):
            web_function.total_test_cases = sum(
                verified_counts[item.id] or 0
                for item in web_function.sub_functions
            )

        return {
            "id": str(web_function.id),
            "identifier": web_function.identifier,
            "display_name": web_function.display_name,
            "name": web_function.name,
            "description": web_function.description,
            "base_url": web_function.base_url,
            "business_module": web_function.business_module,
            "navigation": web_function.navigation,
            "pages": web_function.pages,
            "tags": web_function.tags,
            "custom_config": web_function.custom_config,
            "folder_id": str(web_function.folder_id) if web_function.folder_id else None,
            "total_sub_functions": web_function.total_sub_functions,
            "total_test_cases": web_function.total_test_cases,
            "total_test_runs": web_function.total_test_runs,
            "last_run_status": web_function.last_run_status,
            "sort_order": web_function.sort_order,
            "created_at": web_function.created_at.isoformat(),
            "updated_at": web_function.updated_at.isoformat() if web_function.updated_at else None,
        }

    async def list_web_functions(
        self,
        project_identifier: str,
        folder_id: Optional[str] = None,
        offset: int = 0,
        limit: int = 20,
        search: Optional[str] = None,
        unfiled: bool = False,
    ) -> dict:
        """
        获取 Web 功能列表

        Args:
            project_identifier: 项目标识符
            folder_id: 文件夹 ID（可选）
            offset: 偏移量
            limit: 限制数量
            search: 搜索关键词
            unfiled: 只返回未归档(根目录)的功能

        Returns:
            dict: Web 功能列表和总数
        """
        from sqlalchemy import select

        project = await self._get_project_by_identifier(project_identifier)

        if folder_id:
            items, total = await self.web_function_repo.get_by_folder(
                UUID(folder_id),
                offset=offset,
                limit=limit,
                search=search,
            )
        elif unfiled:
            items, total = await self.web_function_repo.get_unfiled_by_project(
                project.id,
                offset=offset,
                limit=limit,
                search=search,
            )
        else:
            items, total = await self.web_function_repo.get_by_project(
                project.id,
                offset=offset,
                limit=limit,
                search=search,
            )

        # 同一请求内批量核对附件数，再把真实场景数量汇总到父级功能。
        function_ids = [item.id for item in items]
        sub_functions = []
        if function_ids:
            sub_functions = list((
                await self.session.execute(
                    select(WebSubFunction).where(
                        WebSubFunction.function_id.in_(function_ids)
                    )
                )
            ).scalars().all())
            verified_counts = await sync_sub_function_case_counts(
                self.session, sub_functions
            )
        else:
            verified_counts = {}
        scenes_by_function = {}
        for sub_function in sub_functions:
            scenes_by_function.setdefault(sub_function.function_id, []).append(sub_function)

        # 实时计算每个功能的子功能数和测试用例数
        for item in items:
            function_scenes = scenes_by_function.get(item.id, [])
            item.total_sub_functions = len(function_scenes)
            if all(
                verified_counts.get(scene.id) is not None
                for scene in function_scenes
            ):
                item.total_test_cases = sum(
                    verified_counts[scene.id] or 0 for scene in function_scenes
                )
            # 有附件无法核验时保留父级最后已知值，不写入 None 或残缺小计。

        return {
            "items": [
                {
                    "id": str(item.id),
                    "identifier": item.identifier,
                    "display_name": item.display_name,
                    "name": item.name,
                    "description": item.description,
                    "base_url": item.base_url,
                    "business_module": item.business_module,
                    "folder_id": str(item.folder_id) if item.folder_id else None,
                    "total_sub_functions": item.total_sub_functions,
                    "total_test_cases": item.total_test_cases,
                    "total_test_runs": item.total_test_runs,
                    "last_run_status": item.last_run_status,
                    "sort_order": item.sort_order,
                    "created_at": item.created_at.isoformat(),
                }
                for item in items
            ],
            "total": total,
            "offset": offset,
            "limit": limit,
        }

    async def update_web_function(
        self,
        function_id: str,
        display_name: Optional[str] = None,
        name: Optional[str] = None,
        description: Optional[str] = None,
        base_url: Optional[str] = None,
        business_module: Optional[str] = None,
        navigation: Optional[dict] = None,
        pages: Optional[list] = None,
        tags: Optional[list] = None,
        custom_config: Optional[dict] = None,
        sort_order: Optional[int] = None,
        folder_id: object = _UNSET,
    ) -> dict:
        """
        更新 Web 功能

        Args:
            function_id: Web 功能 ID
            display_name: 功能显示名称
            name: 功能名称
            description: 功能描述
            base_url: 功能基础 URL
            business_module: 业务模块标识
            navigation: 导航配置
            pages: 包含的页面列表
            tags: 功能标签
            custom_config: 自定义配置
            sort_order: 排序顺序
            folder_id: 归属文件夹 ID;未传(缺省)不变;显式 null 移出文件夹

        Returns:
            dict: 更新后的 Web 功能信息
        """
        web_function = await self.web_function_repo.get_by_id(UUID(function_id))

        if not web_function:
            raise NotFoundException(resource_type="Web 功能", resource_id=function_id)

        update_data = {}
        if display_name is not None:
            update_data["display_name"] = display_name
        if name is not None:
            update_data["name"] = name
        # BaseRepository.update 会跳过 None,移出文件夹只能直接 setattr 再随 update 一起 flush
        if folder_id is not _UNSET:
            if folder_id is None:
                web_function.folder_id = None
            else:
                folder = await self.folder_repo.get_by_id(UUID(str(folder_id)))
                if not folder or str(folder.project_id) != str(web_function.project_id):
                    raise NotFoundException(resource_type="文件夹", resource_id=str(folder_id))
                update_data["folder_id"] = folder.id
        if description is not None:
            update_data["description"] = description
        if base_url is not None:
            update_data["base_url"] = base_url
        if business_module is not None:
            update_data["business_module"] = business_module
        if navigation is not None:
            update_data["navigation"] = navigation
        if pages is not None:
            update_data["pages"] = pages
        if tags is not None:
            update_data["tags"] = tags
        if custom_config is not None:
            update_data["custom_config"] = custom_config
        if sort_order is not None:
            update_data["sort_order"] = sort_order

        updated_function = await self.web_function_repo.update(
            web_function, **update_data
        )

        return {
            "id": str(updated_function.id),
            "identifier": updated_function.identifier,
            "display_name": updated_function.display_name,
            "name": updated_function.name,
            "description": updated_function.description,
            "base_url": updated_function.base_url,
            "business_module": updated_function.business_module,
            "folder_id": str(updated_function.folder_id) if updated_function.folder_id else None,
            "total_sub_functions": updated_function.total_sub_functions,
            "total_test_cases": updated_function.total_test_cases,
            "total_test_runs": updated_function.total_test_runs,
            "sort_order": updated_function.sort_order,
            "updated_at": updated_function.updated_at.isoformat() if updated_function.updated_at else None,
        }
# type: ignore  MS80OmFIVnBZMlhsa0pYb2phTTZkWGwxV1E9PTo2NjJjOTc1Yw==

    async def delete_web_function(
        self,
        function_id: str,
    ) -> dict:
        """
        删除 Web 功能

        Args:
            function_id: Web 功能 ID

        Returns:
            dict: 删除结果
        """
        web_function = await self.web_function_repo.get_by_id(UUID(function_id))

        if not web_function:
            raise NotFoundException(resource_type="Web 功能", resource_id=function_id)

        await self.web_function_repo.delete(web_function)

        # 显式提交事务，确保删除操作生效
        await self.session.commit()

        return {"success": True, "message": "Web 功能已删除"}

    # ==================== Web 子功能管理 ====================

    async def create_web_sub_function(
        self,
        project_identifier: str,
        function_id: str,
        display_name: str,
        name: str,
        folder_id: Optional[str] = None,
        description: Optional[str] = None,
        test_type: str = "functional",
        target_pages: Optional[list] = None,
        test_scenario: Optional[str] = None,
        test_data: Optional[dict] = None,
        expected_results: Optional[list] = None,
        priority: str = "medium",
        tags: Optional[list] = None,
        custom_config: Optional[dict] = None,
        sort_order: int = 0,
    ) -> dict:
        """
        创建 Web 子功能

        Args:
            project_identifier: 项目标识符
            function_id: 所属功能 ID
            display_name: 子功能显示名称
            name: 子功能名称（英文）
            folder_id: 所属文件夹 ID
            description: 子功能描述
            test_type: 测试类型
            target_pages: 目标页面列表
            test_scenario: 测试场景描述
            test_data: 测试数据模板
            expected_results: 预期结果列表
            priority: 优先级
            tags: 标签
            custom_config: 自定义配置
            sort_order: 排序顺序

        Returns:
            dict: 创建的 Web 子功能信息
        """
        project = await self._get_project_by_identifier(project_identifier)
        identifier = await self.web_sub_function_repo.get_next_identifier(project.id)

        # 验证功能存在
        web_function = await self.web_function_repo.get_by_id(UUID(function_id))
        if not web_function:
            raise NotFoundException(resource_type="Web 功能", resource_id=function_id)

        web_sub_function = await self.web_sub_function_repo.create(
            project_id=project.id,
            function_id=UUID(function_id),
            identifier=identifier,
            display_name=display_name,
            name=name,
            folder_id=UUID(folder_id) if folder_id else None,
            description=description,
            test_type=test_type,
            target_pages=target_pages,
            test_scenario=test_scenario,
            test_data=test_data,
            expected_results=expected_results,
            priority=priority,
            tags=tags,
            custom_config=custom_config,
            sort_order=sort_order,
        )

        # 更新父功能的子功能计数
        web_function.total_sub_functions += 1
        await self.session.commit()

        return {
            "id": str(web_sub_function.id),
            "identifier": web_sub_function.identifier,
            "function_id": str(web_sub_function.function_id),
            "display_name": web_sub_function.display_name,
            "name": web_sub_function.name,
            "description": web_sub_function.description,
            "test_type": web_sub_function.test_type,
            "folder_id": str(web_sub_function.folder_id) if web_sub_function.folder_id else None,
            "total_test_cases": web_sub_function.total_test_cases,
            "total_test_runs": web_sub_function.total_test_runs,
            "last_run_status": web_sub_function.last_run_status,
            "priority": web_sub_function.priority,
            "sort_order": web_sub_function.sort_order,
            "created_at": web_sub_function.created_at.isoformat(),
        }

    async def get_web_sub_function(
        self,
        sub_function_id: str,
    ) -> dict:
        """
        获取 Web 子功能详情

        Args:
            sub_function_id: Web 子功能 ID

        Returns:
            dict: Web 子功能详情
        """
        web_sub_function = await self.web_sub_function_repo.get_by_id_with_relations(
            UUID(sub_function_id)
        )

        if not web_sub_function:
            raise NotFoundException(resource_type="Web 子功能", resource_id=sub_function_id)

        await sync_sub_function_case_counts(self.session, [web_sub_function])

        return {
            "id": str(web_sub_function.id),
            "identifier": web_sub_function.identifier,
            "function_id": str(web_sub_function.function_id),
            "display_name": web_sub_function.display_name,
            "name": web_sub_function.name,
            "description": web_sub_function.description,
            "test_type": web_sub_function.test_type,
            "target_pages": web_sub_function.target_pages,
            "test_scenario": web_sub_function.test_scenario,
            "test_data": web_sub_function.test_data,
            "expected_results": web_sub_function.expected_results,
            "priority": web_sub_function.priority,
            "tags": web_sub_function.tags,
            "custom_config": web_sub_function.custom_config,
            "folder_id": str(web_sub_function.folder_id) if web_sub_function.folder_id else None,
            "total_test_cases": web_sub_function.total_test_cases,
            "total_test_runs": web_sub_function.total_test_runs,
            "last_run_status": web_sub_function.last_run_status,
            "sort_order": web_sub_function.sort_order,
            "created_at": web_sub_function.created_at.isoformat(),
            "updated_at": web_sub_function.updated_at.isoformat() if web_sub_function.updated_at else None,
        }

    async def list_web_sub_functions(
        self,
        project_identifier: str,
        function_id: Optional[str] = None,
        folder_id: Optional[str] = None,
        offset: int = 0,
        limit: int = 20,
        search: Optional[str] = None,
        unfiled: bool = False,
    ) -> dict:
        """
        获取 Web 子功能列表

        Args:
            project_identifier: 项目标识符
            function_id: 功能 ID（可选）
            folder_id: 文件夹 ID（可选）
            offset: 偏移量
            limit: 限制数量
            search: 搜索关键词
            unfiled: 只返回未归档(根目录)的子功能

        Returns:
            dict: Web 子功能列表和总数
        """
        project = await self._get_project_by_identifier(project_identifier)

        if function_id:
            items, total = await self.web_sub_function_repo.get_by_function(
                UUID(function_id),
                offset=offset,
                limit=limit,
                search=search,
            )
        elif folder_id:
            items, total = await self.web_sub_function_repo.get_by_folder(
                UUID(folder_id),
                offset=offset,
                limit=limit,
                search=search,
            )
        elif unfiled:
            items, total = await self.web_sub_function_repo.get_unfiled_by_project(
                project.id,
                offset=offset,
                limit=limit,
                search=search,
            )
        else:
            items, total = await self.web_sub_function_repo.get_by_project(
                project.id,
                offset=offset,
                limit=limit,
                search=search,
            )

        await sync_sub_function_case_counts(self.session, items)

        return {
            "items": [
                {
                    "id": str(item.id),
                    "identifier": item.identifier,
                    "function_id": str(item.function_id),
                    "display_name": item.display_name,
                    "name": item.name,
                    "description": item.description,
                    "test_type": item.test_type,
                    "folder_id": str(item.folder_id) if item.folder_id else None,
                    "total_test_cases": item.total_test_cases,
                    "total_test_runs": item.total_test_runs,
                    "last_run_status": item.last_run_status,
                    "priority": item.priority,
                    "sort_order": item.sort_order,
                    "created_at": item.created_at.isoformat(),
                }
                for item in items
            ],
            "total": total,
            "offset": offset,
            "limit": limit,
        }

    async def update_web_sub_function(
        self,
        sub_function_id: str,
        display_name: Optional[str] = None,
        name: Optional[str] = None,
        description: Optional[str] = None,
        test_type: Optional[str] = None,
        target_pages: Optional[list] = None,
        test_scenario: Optional[str] = None,
        test_data: Optional[dict] = None,
        expected_results: Optional[list] = None,
        priority: Optional[str] = None,
        tags: Optional[list] = None,
        custom_config: Optional[dict] = None,
        sort_order: Optional[int] = None,
        folder_id: object = _UNSET,
    ) -> dict:
        """
        更新 Web 子功能

        Args:
            sub_function_id: Web 子功能 ID
            display_name: 子功能显示名称
            name: 子功能名称
            description: 子功能描述
            test_type: 测试类型
            target_pages: 目标页面列表
            test_scenario: 测试场景描述
            test_data: 测试数据模板
            expected_results: 预期结果列表
            priority: 优先级
            tags: 标签
            custom_config: 自定义配置
            sort_order: 排序顺序
            folder_id: 归属文件夹 ID;未传(缺省)不变;显式 null 移出文件夹

        Returns:
            dict: 更新后的 Web 子功能信息
        """
        web_sub_function = await self.web_sub_function_repo.get_by_id(UUID(sub_function_id))
# pylint: disable  Mi80OmFIVnBZMlhsa0pYb2phTTZkWGwxV1E9PTo2NjJjOTc1Yw==

        if not web_sub_function:
            raise NotFoundException(resource_type="Web 子功能", resource_id=sub_function_id)

        update_data = {}
        if display_name is not None:
            update_data["display_name"] = display_name
        if name is not None:
            update_data["name"] = name
        # BaseRepository.update 会跳过 None,移出文件夹只能直接 setattr 再随 update 一起 flush
        if folder_id is not _UNSET:
            if folder_id is None:
                web_sub_function.folder_id = None
            else:
                folder = await self.folder_repo.get_by_id(UUID(str(folder_id)))
                if not folder or str(folder.project_id) != str(web_sub_function.project_id):
                    raise NotFoundException(resource_type="文件夹", resource_id=str(folder_id))
                update_data["folder_id"] = folder.id
        if description is not None:
            update_data["description"] = description
        if test_type is not None:
            update_data["test_type"] = test_type
        if target_pages is not None:
            update_data["target_pages"] = target_pages
        if test_scenario is not None:
            update_data["test_scenario"] = test_scenario
        if test_data is not None:
            update_data["test_data"] = test_data
        if expected_results is not None:
            update_data["expected_results"] = expected_results
        if priority is not None:
            update_data["priority"] = priority
        if tags is not None:
            update_data["tags"] = tags
        if custom_config is not None:
            update_data["custom_config"] = custom_config
        if sort_order is not None:
            update_data["sort_order"] = sort_order

        updated_sub_function = await self.web_sub_function_repo.update(
            web_sub_function, **update_data
        )

        # 单场景的功能卡名跟随场景改名(1 功能 : N 场景时不联动,避免多场景抢名)
        if display_name is not None:
            from sqlalchemy import func, select

            sibling_count_stmt = select(func.count(WebSubFunction.id)).where(
                WebSubFunction.function_id == updated_sub_function.function_id
            )
            sibling_count = (await self.session.execute(sibling_count_stmt)).scalar_one()
            if sibling_count == 1:
                parent_function = await self.web_function_repo.get_by_id(
                    UUID(str(updated_sub_function.function_id))
                )
                if parent_function and parent_function.display_name != display_name:
                    await self.web_function_repo.update(
                        parent_function, display_name=display_name
                    )

        # 单场景功能:归档/移出动作联动父功能 folder_id(1 功能 : N 场景时不联动)
        # folder_id 三态:未传(_UNSET)不动;None 移出到根;UUID 移入——父功能跟随
        if folder_id is not _UNSET:
            from sqlalchemy import func, select

            sibling_count_stmt = select(func.count(WebSubFunction.id)).where(
                WebSubFunction.function_id == updated_sub_function.function_id
            )
            sibling_count = (await self.session.execute(sibling_count_stmt)).scalar_one()
            if sibling_count == 1:
                parent_function = await self.web_function_repo.get_by_id(
                    UUID(str(updated_sub_function.function_id))
                )
                if parent_function:
                    parent_function.folder_id = (
                        UUID(str(folder_id)) if folder_id is not None else None
                    )
                    await self.session.commit()

        return {
            "id": str(updated_sub_function.id),
            "identifier": updated_sub_function.identifier,
            "function_id": str(updated_sub_function.function_id),
            "folder_id": str(updated_sub_function.folder_id) if updated_sub_function.folder_id else None,
            "display_name": updated_sub_function.display_name,
            "name": updated_sub_function.name,
            "description": updated_sub_function.description,
            "test_type": updated_sub_function.test_type,
            "priority": updated_sub_function.priority,
            "total_test_cases": updated_sub_function.total_test_cases,
            "total_test_runs": updated_sub_function.total_test_runs,
            "updated_at": updated_sub_function.updated_at.isoformat() if updated_sub_function.updated_at else None,
        }

    async def delete_web_sub_function(
        self,
        sub_function_id: str,
    ) -> dict:
        """
        删除 Web 子功能

        Args:
            sub_function_id: Web 子功能 ID

        Returns:
            dict: 删除结果
        """
        web_sub_function = await self.web_sub_function_repo.get_by_id(UUID(sub_function_id))

        if not web_sub_function:
            raise NotFoundException(resource_type="Web 子功能", resource_id=sub_function_id)

        # 非空保护:sub_functions→web_tests→runs 是 DB CASCADE 链(2026-10-26 事故同源),
        # 删非空场景会静默吞掉套件与运行史——与文件夹删除同风格给 409 明细
        from sqlalchemy import func, select

        from deeptutor.testlab_backend.models.web_test import WebTest, WebTestRun

        tests_count = (
            await self.session.execute(
                select(func.count(WebTest.id)).where(
                    WebTest.sub_function_id == web_sub_function.id
                )
            )
        ).scalar_one()
        if tests_count:
            runs_count = (
                await self.session.execute(
                    select(func.count(WebTestRun.id))
                    .select_from(WebTestRun)
                    .join(WebTest, WebTestRun.web_test_id == WebTest.id)
                    .where(WebTest.sub_function_id == web_sub_function.id)
                )
            ).scalar_one()
            raise ConflictException(
                f"场景「{web_sub_function.display_name}」不为空(测试套件 {tests_count} 个、运行记录 {runs_count} 条),"
                "请先删除或移出其中的套件再删除场景"
            )

        # 获取父功能，用于更新计数
        function_id = web_sub_function.function_id

        await self.web_sub_function_repo.delete(web_sub_function)

        # 更新父功能的子功能计数
        if function_id:
            web_function = await self.web_function_repo.get_by_id(function_id)
            if web_function and web_function.total_sub_functions > 0:
                web_function.total_sub_functions -= 1
                await self.session.commit()

        return {"success": True, "message": "Web 子功能已删除"}

    async def get_sub_function_artifacts(
        self,
        sub_function_id: str,
    ) -> dict:
        """
        获取 Web 子功能的测试成果物

        Args:
            sub_function_id: Web 子功能 ID

        Returns:
            dict: 测试成果物列表
        """
        from sqlalchemy import select
        from deeptutor.testlab_backend.models.attachment import Attachment
        from deeptutor.testlab_backend.models.attachment import AttachmentEntityType

        # 验证子功能存在
        web_sub_function = await self.web_sub_function_repo.get_by_id(UUID(sub_function_id))
        if not web_sub_function:
            raise NotFoundException(resource_type="Web 子功能", resource_id=sub_function_id)

        # 查询所有相关的附件
        stmt = select(Attachment).where(
            Attachment.entity_id == UUID(sub_function_id)
        ).order_by(Attachment.created_at.desc())

        result = await self.session.execute(stmt)
        attachments = result.scalars().all()
# fmt: off  My80OmFIVnBZMlhsa0pYb2phTTZkWGwxV1E9PTo2NjJjOTc1Yw==

        # 转换为前端期望的格式
        artifacts = []
        for attachment in attachments:
            artifacts.append({
                "id": str(attachment.id),
                "type": attachment.entity_type.value,
                "file_name": attachment.file_name,
                "description": attachment.description or "",
                "file_size": attachment.file_size,
                "content_type": attachment.content_type,
                "object_name": attachment.object_name,
                "created_at": attachment.created_at.isoformat() if attachment.created_at else None,
            })

        return {
            "artifacts": artifacts,
            "total": len(artifacts),
        }
