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


from .function_tools import (
    list_web_functions,
    get_function_details,
    list_web_sub_functions,
    get_sub_function_details,
    get_folder_structure,
    create_web_function,
    create_web_sub_function,
)
# type: ignore  MC8zOmFIVnBZMlhsa0pYb2phTTZPRFZUV1E9PTplYjRjMzc4NA==

from .test_artifacts_tools import (
    save_web_test_plan,
    save_web_test_cases,
    save_web_test_script,
    get_web_sub_function_artifacts,
    save_web_test_report,
    get_artifact_content,
)

from .script_tools import (
    get_web_script_info,
    download_web_script,
    delete_web_script,
)
# noqa  MS8zOmFIVnBZMlhsa0pYb2phTTZPRFZUV1E9PTplYjRjMzc4NA==

from .execution_tools import (
    execute_web_script,
    get_test_execution_status,
)
# pragma: no cover  Mi8zOmFIVnBZMlhsa0pYb2phTTZPRFZUV1E9PTplYjRjMzc4NA==

__all__ = [
    # 功能管理工具
    "list_web_functions",
    "get_function_details",
    "list_web_sub_functions",
    "get_sub_function_details",
    "get_folder_structure",
    "create_web_function",
    "create_web_sub_function",

    # 测试成果物管理工具
    "save_web_test_plan",
    "save_web_test_cases",
    "save_web_test_script",
    "get_web_sub_function_artifacts",
    "save_web_test_report",
    "get_artifact_content",

    # 脚本管理工具
    "get_web_script_info",
    "download_web_script",
    "delete_web_script",

    # 脚本执行工具
    "execute_web_script",
    "get_test_execution_status",
]
