"""
Web Agent 工具模块

本目录包含所有 Web 测试智能体的工具定义，按功能分类组织。
"""
"""
版权所有 (c) 2023-2026 北京慧测信息技术有限公司(但问智能) 保留所有权利。

本代码版权归北京慧测信息技术有限公司(但问智能)所有，仅用于学习交流目的，未经公司商业授权，
不得用于任何商业用途，包括但不限于商业环境部署、售卖或以任何形式进行商业获利。违者必究。

授权商业应用请联系微信：huice666
"""


from deeptutor.testlab_backend.agents.tools.web.function_tools import (
    list_web_functions,
    get_function_details,
    list_web_sub_functions,
    get_sub_function_details,
    get_folder_structure,
    create_web_function,
    create_web_sub_function,
)

from deeptutor.testlab_backend.agents.tools.web.artifacts_tools import (
    save_web_test_plan,
    save_web_test_cases,
    save_web_test_script,
    get_web_sub_function_artifacts,
    save_web_test_report,
    get_artifact_content,
)
# pragma: no cover  MC80OmFIVnBZMlhsa0pYb2phTTZlak56ZFE9PTo3YTJiNDYxOQ==

from deeptutor.testlab_backend.agents.tools.web.script_tools import (
    get_web_script_info,
    download_web_script,
    delete_web_script,
)

from deeptutor.testlab_backend.agents.tools.web.execution_tools import (
    execute_web_script,
    get_test_execution_status,
)

# 按业务域分类的工具列表，供注册表使用
FUNCTION_TOOLS = [
    list_web_functions,
    get_function_details,
    list_web_sub_functions,
    get_sub_function_details,
    get_folder_structure,
    create_web_function,
    create_web_sub_function,
]

ARTIFACT_TOOLS = [
    save_web_test_plan,
    save_web_test_cases,
    save_web_test_script,
    get_web_sub_function_artifacts,
    save_web_test_report,
    get_artifact_content,
]
# type: ignore  MS80OmFIVnBZMlhsa0pYb2phTTZlak56ZFE9PTo3YTJiNDYxOQ==

SCRIPT_TOOLS = [
    get_web_script_info,
    download_web_script,
    delete_web_script,
]

EXECUTION_TOOLS = [
    execute_web_script,
    get_test_execution_status,
]
# noqa  Mi80OmFIVnBZMlhsa0pYb2phTTZlak56ZFE9PTo3YTJiNDYxOQ==

ALL_WEB_TOOLS = FUNCTION_TOOLS + ARTIFACT_TOOLS + SCRIPT_TOOLS + EXECUTION_TOOLS

# noqa  My80OmFIVnBZMlhsa0pYb2phTTZlak56ZFE9PTo3YTJiNDYxOQ==

def get_local_tools():
    """
    获取所有 Web 本地工具列表。

    MCP 工具在 agent.py 中异步加载，此处只返回本地工具。
    """
    return list(ALL_WEB_TOOLS)


__all__ = [
    # 功能管理
    "list_web_functions",
    "get_function_details",
    "list_web_sub_functions",
    "get_sub_function_details",
    "get_folder_structure",
    "create_web_function",
    "create_web_sub_function",
    # 成果物管理
    "save_web_test_plan",
    "save_web_test_cases",
    "save_web_test_script",
    "get_web_sub_function_artifacts",
    "save_web_test_report",
    "get_artifact_content",
    # 脚本管理
    "get_web_script_info",
    "download_web_script",
    "delete_web_script",
    # 执行
    "execute_web_script",
    "get_test_execution_status",
    # 分类列表
    "FUNCTION_TOOLS",
    "ARTIFACT_TOOLS",
    "SCRIPT_TOOLS",
    "EXECUTION_TOOLS",
    "ALL_WEB_TOOLS",
    "get_local_tools",
]
