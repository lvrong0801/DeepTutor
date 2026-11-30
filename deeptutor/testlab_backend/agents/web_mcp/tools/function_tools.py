"""
Web 功能管理工具

提供 Web 功能和子功能的查询和管理功能
"""
"""
版权所有 (c) 2023-2026 北京慧测信息技术有限公司(但问智能) 保留所有权利。

本代码版权归北京慧测信息技术有限公司(但问智能)所有，仅用于学习交流目的，未经公司商业授权，
不得用于任何商业用途，包括但不限于商业环境部署、售卖或以任何形式进行商业获利。违者必究。

授权商业应用请联系微信：huice666
"""


from uuid import UUID
from typing import Optional
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from langchain_core.tools import tool

from deeptutor.testlab_backend.models.web_function import WebFunction, WebSubFunction
from deeptutor.testlab_backend.models.folder import Folder
from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.services.web_function_service import (
    DeletionRejected,
    delete_web_sub_function_definition,
)


@tool
async def list_web_functions(
    project_identifier: str,
    folder_id: Optional[str] = None
) -> dict:
    """
    列出项目中的 Web 功能

    Args:
        project_identifier: 项目标识符
        folder_id: 文件夹 ID（可选），如果提供则只返回该文件夹下的功能

    Returns:
        dict: 包含功能列表的字典
    """
    async with async_session_factory() as session:
        # 首先通过 identifier 获取项目 ID
        from deeptutor.testlab_backend.models.project import Project
        project_stmt = select(Project.id).where(Project.identifier == project_identifier)
        project_result = await session.execute(project_stmt)
        project_id = project_result.scalar_one_or_none()

        if not project_id:
            return {"error": f"Project {project_identifier} not found"}

        # 构建查询
        stmt = select(WebFunction).where(WebFunction.project_id == project_id)

        if folder_id:
            stmt = stmt.where(WebFunction.folder_id == UUID(folder_id))

        stmt = stmt.order_by(WebFunction.sort_order, WebFunction.created_at)

        # 执行查询
        result = await session.execute(stmt)
        functions = result.scalars().all()

        # 格式化返回
        functions_list = []
        for function in functions:
            functions_list.append({
                "id": str(function.id),
                "identifier": function.identifier,
                "display_name": function.display_name,
                "name": function.name,
                "description": function.description,
                "base_url": function.base_url,
                "business_module": function.business_module,
                "folder_id": str(function.folder_id) if function.folder_id else None,
                "total_sub_functions": function.total_sub_functions,
                "total_test_cases": function.total_test_cases,
                "total_test_runs": function.total_test_runs,
                "last_run_status": function.last_run_status,
                "sort_order": function.sort_order,
                "created_at": function.created_at.isoformat() if function.created_at else None,
            })

        return {
            "success": True,
            "functions": functions_list,
            "total": len(functions_list)
        }
# type: ignore  MC80OmFIVnBZMlhsa0pYb2phTTZNRVJGVEE9PToxODI1ZWQ2OA==


@tool
async def get_function_details(
    function_id: str
) -> dict:
    """
    获取功能详情

    Args:
        function_id: 功能 ID

    Returns:
        dict: 包含功能详细信息的字典
    """
    # 验证 function_id 是否为有效的 UUID
    try:
        function_uuid = UUID(function_id)
    except (ValueError, AttributeError):
        return {"error": f"Invalid function_id format: {function_id}. Must be a valid UUID."}

    async with async_session_factory() as session:
        # 查询功能
        stmt = select(WebFunction).where(WebFunction.id == function_uuid)
        result = await session.execute(stmt)
        function = result.scalar_one_or_none()

        if not function:
            return {"error": f"Function {function_id} not found"}

        return {
            "success": True,
            "id": str(function.id),
            "identifier": function.identifier,
            "display_name": function.display_name,
            "name": function.name,
            "description": function.description,
            "base_url": function.base_url,
            "business_module": function.business_module,
            "navigation": function.navigation,
            "pages": function.pages,
            "tags": function.tags,
            "custom_config": function.custom_config,
            "folder_id": str(function.folder_id) if function.folder_id else None,
            "total_sub_functions": function.total_sub_functions,
            "total_test_cases": function.total_test_cases,
            "total_test_runs": function.total_test_runs,
            "last_run_status": function.last_run_status,
            "sort_order": function.sort_order,
            "created_at": function.created_at.isoformat() if function.created_at else None,
            "updated_at": function.updated_at.isoformat() if function.updated_at else None,
        }


@tool
async def list_web_sub_functions(
    project_identifier: str,
    function_id: Optional[str] = None,
    folder_id: Optional[str] = None
) -> dict:
    """
    列出项目中的 Web 子功能

    Args:
        project_identifier: 项目标识符
        function_id: 功能 ID（可选），如果提供则只返回该功能下的子功能
        folder_id: 文件夹 ID（可选），如果提供则只返回该文件夹下的子功能

    Returns:
        dict: 包含子功能列表的字典
    """
    async with async_session_factory() as session:
        # 首先通过 identifier 获取项目 ID
        from deeptutor.testlab_backend.models.project import Project
        project_stmt = select(Project.id).where(Project.identifier == project_identifier)
        project_result = await session.execute(project_stmt)
        project_id = project_result.scalar_one_or_none()

        if not project_id:
            return {"error": f"Project {project_identifier} not found"}

        # 构建查询
        stmt = select(WebSubFunction).where(WebSubFunction.project_id == project_id)

        if function_id:
            stmt = stmt.where(WebSubFunction.function_id == UUID(function_id))
        if folder_id:
            stmt = stmt.where(WebSubFunction.folder_id == UUID(folder_id))

        stmt = stmt.order_by(WebSubFunction.sort_order, WebSubFunction.created_at)

        # 执行查询
        result = await session.execute(stmt)
        sub_functions = result.scalars().all()
# type: ignore  MS80OmFIVnBZMlhsa0pYb2phTTZNRVJGVEE9PToxODI1ZWQ2OA==

        # 格式化返回
        sub_functions_list = []
        for sub_function in sub_functions:
            sub_functions_list.append({
                "id": str(sub_function.id),
                "identifier": sub_function.identifier,
                "function_id": str(sub_function.function_id),
                "display_name": sub_function.display_name,
                "name": sub_function.name,
                "description": sub_function.description,
                "test_type": sub_function.test_type,
                "folder_id": str(sub_function.folder_id) if sub_function.folder_id else None,
                "total_test_cases": sub_function.total_test_cases,
                "total_test_runs": sub_function.total_test_runs,
                "last_run_status": sub_function.last_run_status,
                "priority": sub_function.priority,
                "sort_order": sub_function.sort_order,
                "created_at": sub_function.created_at.isoformat() if sub_function.created_at else None,
            })

        return {
            "success": True,
            "sub_functions": sub_functions_list,
            "total": len(sub_functions_list)
        }


@tool
async def get_sub_function_details(
    sub_function_id: str
) -> dict:
    """
    获取子功能详情

    Args:
        sub_function_id: 子功能 ID

    Returns:
        dict: 包含子功能详细信息的字典
    """
    # 验证 sub_function_id 是否为有效的 UUID
    try:
        sub_function_uuid = UUID(sub_function_id)
    except (ValueError, AttributeError):
        return {"error": f"Invalid sub_function_id format: {sub_function_id}. Must be a valid UUID."}

    async with async_session_factory() as session:
        # 查询子功能
        stmt = select(WebSubFunction).where(WebSubFunction.id == sub_function_uuid)
        result = await session.execute(stmt)
        sub_function = result.scalar_one_or_none()

        if not sub_function:
            return {"error": f"Sub-function {sub_function_id} not found"}

        return {
            "success": True,
            "id": str(sub_function.id),
            "identifier": sub_function.identifier,
            "function_id": str(sub_function.function_id),
            "display_name": sub_function.display_name,
            "name": sub_function.name,
            "description": sub_function.description,
            "test_type": sub_function.test_type,
            "target_pages": sub_function.target_pages,
            "test_scenario": sub_function.test_scenario,
            "test_data": sub_function.test_data,
            "expected_results": sub_function.expected_results,
            "priority": sub_function.priority,
            "tags": sub_function.tags,
            "custom_config": sub_function.custom_config,
            "folder_id": str(sub_function.folder_id) if sub_function.folder_id else None,
            "total_test_cases": sub_function.total_test_cases,
            "total_test_runs": sub_function.total_test_runs,
            "last_run_status": sub_function.last_run_status,
            "sort_order": sub_function.sort_order,
            "created_at": sub_function.created_at.isoformat() if sub_function.created_at else None,
            "updated_at": sub_function.updated_at.isoformat() if sub_function.updated_at else None,
        }


@tool
async def get_folder_structure(
    project_identifier: str
) -> dict:
    """
    获取文件夹结构

    Args:
        project_identifier: 项目标识符

    Returns:
        dict: 包含文件夹结构的字典
    """
    async with async_session_factory() as session:
        # 查询所有 web_test 类型的文件夹
        from deeptutor.testlab_backend.models.folder_type import FolderType

        # 首先通过 identifier 获取项目 ID
        from deeptutor.testlab_backend.models.project import Project
        project_stmt = select(Project.id).where(Project.identifier == project_identifier)
        project_result = await session.execute(project_stmt)
        project_id = project_result.scalar_one_or_none()

        if not project_id:
            return {"error": f"Project {project_identifier} not found"}

        stmt = select(Folder).where(
            Folder.project_id == project_id,
            Folder.folder_type == FolderType.WEB_TEST
        )
        result = await session.execute(stmt)
        folders = result.scalars().all()

        # 构建树形结构
        def build_tree(parent_id=None):
            children = []
            for folder in folders:
                if folder.parent_id == parent_id:
                    children.append({
                        "id": str(folder.id),
                        "name": folder.name,
                        "description": folder.description,
                        "parent_id": str(folder.parent_id) if folder.parent_id else None,
                        "children": build_tree(folder.id)
                    })
            return children

        tree = build_tree()

        return {
            "success": True,
            "folders": tree,
            "total": len(folders)
        }


@tool
async def create_web_function(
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
    custom_config: Optional[dict] = None
) -> dict:
    """
    创建 Web 功能

    Args:
        project_identifier: 项目标识符
        display_name: 显示名称
        name: 功能名称（英文标识）
        folder_id: 所属文件夹 ID（可选）
        description: 功能描述（可选）
        base_url: 基础 URL（可选）
        business_module: 业务模块（可选）
        navigation: 导航配置（可选）
        pages: 页面列表（可选）
        tags: 标签列表（可选）
        custom_config: 自定义配置（可选）

    Returns:
        dict: 包含创建的功能信息的字典
    """
    async with async_session_factory() as session:
        from deeptutor.testlab_backend.models.project import Project
        from deeptutor.testlab_backend.repositories.web_function_repo import WebFunctionRepository
# pragma: no cover  Mi80OmFIVnBZMlhsa0pYb2phTTZNRVJGVEE9PToxODI1ZWQ2OA==

        # 获取项目
        project_stmt = select(Project).where(Project.identifier == project_identifier)
        project_result = await session.execute(project_stmt)
        project = project_result.scalar_one_or_none()

        if not project:
            return {"error": f"Project {project_identifier} not found"}

        # 使用仓库创建功能
        repo = WebFunctionRepository(session)

        # 生成下一个标识符
        identifier = await repo.get_next_identifier(project.id)

        # 创建功能
        function = await repo.create(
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
            sort_order=0
        )
        await session.commit()
        await session.refresh(function)

        return {
            "success": True,
            "id": str(function.id),
            "identifier": function.identifier,
            "display_name": function.display_name,
            "name": function.name,
            "message": f"Web 功能 '{display_name}' 创建成功"
        }


@tool
async def create_web_sub_function(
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
    custom_config: Optional[dict] = None
) -> dict:
    """
    创建 Web 子功能

    Args:
        project_identifier: 项目标识符
        function_id: 所属功能 ID
        display_name: 显示名称
        name: 子功能名称（英文标识）
        folder_id: 所属文件夹 ID（可选）
        description: 子功能描述（可选）
        test_type: 测试类型（默认为 functional）
        target_pages: 目标页面列表（可选）
        test_scenario: 测试场景描述（可选）
        test_data: 测试数据（可选）
        expected_results: 预期结果列表（可选）
        priority: 优先级（默认为 medium）
        tags: 标签列表（可选）
        custom_config: 自定义配置（可选）

    Returns:
        dict: 包含创建的子功能信息的字典
    """
    async with async_session_factory() as session:
        from deeptutor.testlab_backend.models.project import Project
        from deeptutor.testlab_backend.repositories.web_function_repo import WebSubFunctionRepository

        # 获取项目
        project_stmt = select(Project).where(Project.identifier == project_identifier)
        project_result = await session.execute(project_stmt)
        project = project_result.scalar_one_or_none()

        if not project:
            return {"error": f"Project {project_identifier} not found"}

        # 使用仓库创建子功能
        repo = WebSubFunctionRepository(session)

        # 生成下一个标识符
        identifier = await repo.get_next_identifier(project.id)

        # 创建子功能
        sub_function = await repo.create(
            project_id=project.id,
            identifier=identifier,
            function_id=UUID(function_id),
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
            sort_order=0
        )
        await session.commit()
        await session.refresh(sub_function)
# pragma: no cover  My80OmFIVnBZMlhsa0pYb2phTTZNRVJGVEE9PToxODI1ZWQ2OA==

        return {
            "success": True,
            "id": str(sub_function.id),
            "identifier": sub_function.identifier,
            "display_name": sub_function.display_name,
            "name": sub_function.name,
            "message": f"Web 子功能 '{display_name}' 创建成功"
        }


@tool
async def delete_web_sub_function(
    sub_function_id: str,
    expected_identifier: str,
    confirm: bool = False,
) -> dict:
    """预览或删除一个空场景定义，不级联删除测试成果。

    预览返回真实场景编号后停止，等待用户在下一条消息明确确认该编号。仅传
    confirm=true 不等于人工确认；执行还需要服务端针对当前会话签发的一次性授权。
    有套件或场景附件时拒绝定义删除，应先独立预览并清理成果。绝不使用浏览器。
    """
    import os
    from langchain_core.runnables import ensure_config
    from deeptutor.testlab_backend.services.destructive_confirmation import operation_allowed

    if not isinstance(confirm, bool):
        return {"success": False, "code": "confirmation_required",
                "error": "confirm 必须是布尔值，不能把字符串当作删除确认"}
    project_identifier = os.environ.get("TESTLAB_PROJECT_IDENTIFIER", "").strip()
    if not project_identifier:
        return {"success": False, "code": "project_context_required",
                "error": "无法核验当前项目，请从项目内的 Web 测试助手重新预览"}
    if confirm:
        allowed, code = operation_allowed(
            ensure_config(), action="delete_web_sub_function",
            project_identifier=project_identifier,
            sub_function_id=sub_function_id, expected_identifier=expected_identifier,
        )
        if not allowed:
            return {"success": False, "code": code,
                    "error": f"请先预览，再在下一条用户消息明确写出“确认删除场景 {expected_identifier}”；不能仅凭工具参数删除"}
    async with async_session_factory() as session:
        try:
            return await delete_web_sub_function_definition(
                session, project_identifier, sub_function_id,
                expected_identifier=expected_identifier, confirm=confirm,
            )
        except DeletionRejected as error:
            await session.rollback()
            return error.result
