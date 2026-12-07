"""
Web Agent 工具注册表

工具分类：
1. 功能管理工具：Web功能和子功能定义和管理（数据库操作）
2. 成果物工具：测试计划、用例、脚本的存储管理（MinIO 操作）
3. 脚本工具：脚本下载和管理（从 MinIO 下载到 MCP 测试目录）
4. 执行工具：测试运行和结果解析（在 MCP 测试目录中执行）

注意：浏览器探索工具(playwright MCP, browser_* 系列)不再走代码直连,
由 MCP 服务库(slug=playwright)按 web_agent 绑定经 DSH runtime 装配,
加载/探测/降级逻辑统一在 app/agents/tools/mcp_plugins.py。
"""
"""
版权所有 (c) 2023-2026 北京慧测信息技术有限公司(但问智能) 保留所有权利。

本代码版权归北京慧测信息技术有限公司(但问智能)所有，仅用于学习交流目的，未经公司商业授权，
不得用于任何商业用途，包括但不限于商业环境部署、售卖或以任何形式进行商业获利。违者必究。

授权商业应用请联系微信：huice666
"""

# noqa  MC80OmFIVnBZMlhsa0pYb2phTTZlbVp5UVE9PTplNzQ4MjQ2Nw==

import logging
from typing import List

from langchain_core.tools import BaseTool

from deeptutor.testlab_backend.agents.base.dataset_tools import make_dataset_tools

logger = logging.getLogger(__name__)


# =============================================================================
# 功能管理工具
# =============================================================================

from deeptutor.testlab_backend.agents.web_mcp.tools.function_tools import (
    list_web_functions,
    get_function_details,
    list_web_sub_functions,
    get_sub_function_details,
    get_folder_structure,
    create_web_function,
    create_web_sub_function,
    delete_web_sub_function,
)

# pylint: disable  MS80OmFIVnBZMlhsa0pYb2phTTZlbVp5UVE9PTplNzQ4MjQ2Nw==

# =============================================================================
# 测试成果物管理工具
# =============================================================================

from deeptutor.testlab_backend.agents.web_mcp.tools.test_artifacts_tools import (
    save_web_test_plan,
    save_web_test_cases,
    save_web_test_script,
    get_web_sub_function_artifacts,
    save_web_test_report,
    get_artifact_content
)
from deeptutor.testlab_backend.services.web_artifact_cleanup import (
    clear_web_sub_function_artifacts,
)


# =============================================================================
# 脚本工具（从 MinIO 下载到 MCP 测试目录）
# =============================================================================

from deeptutor.testlab_backend.agents.web_mcp.tools.script_tools import (
    get_web_script_info,
    download_web_script,
    delete_web_script
)


# =============================================================================
# 执行工具（在 MCP 测试目录中执行脚本）
# =============================================================================

from deeptutor.testlab_backend.agents.web_mcp.tools.execution_tools import (
    execute_web_script,
    get_test_execution_status,
    run_webtest_suite,
    check_web_test_env,
    midscene_web_drive,
    find_web_test,
    list_webtest_suite_cases,
)
# pylint: disable  Mi80OmFIVnBZMlhsa0pYb2phTTZlbVp5UVE9PTplNzQ4MjQ2Nw==


# =============================================================================
# 工具集合
# =============================================================================

from deeptutor.testlab_backend.agents.base.infra_tools import get_infra_tools


def get_local_tools() -> List[BaseTool]:
    """
    获取所有本地工具列表。

    MCP 工具在 agent.py 中异步加载，此处只返回本地工具。
    """
    return get_infra_tools() + [
        # 功能管理
        list_web_functions,
        get_function_details,
        list_web_sub_functions,
        get_sub_function_details,
        get_folder_structure,
        create_web_function,
        create_web_sub_function,
        delete_web_sub_function,

        # 测试成果物管理
        save_web_test_plan,
        save_web_test_cases,
        save_web_test_script,
        get_web_sub_function_artifacts,
        save_web_test_report,
        get_artifact_content,
        clear_web_sub_function_artifacts,

        # 脚本工具
        get_web_script_info,
        download_web_script,
        delete_web_script,

        # 执行工具
        execute_web_script,
        get_test_execution_status,
        run_webtest_suite,
        check_web_test_env,
        midscene_web_drive,
        find_web_test,
        list_webtest_suite_cases,

        # 数据集(本模块)
        *make_dataset_tools("web"),
    ]

# noqa  My80OmFIVnBZMlhsa0pYb2phTTZlbVp5UVE9PTplNzQ4MjQ2Nw==

# =============================================================================
# 工具分类导出（供其他模块使用）
# =============================================================================

FUNCTION_TOOLS = [
    list_web_functions,
    get_function_details,
    list_web_sub_functions,
    get_sub_function_details,
    get_folder_structure,
    create_web_function,
    create_web_sub_function,
    delete_web_sub_function,
]

ARTIFACT_TOOLS = [
    save_web_test_plan,
    save_web_test_cases,
    save_web_test_script,
    get_web_sub_function_artifacts,
    save_web_test_report,
    get_artifact_content,
    clear_web_sub_function_artifacts,
]

SCRIPT_TOOLS = [
    get_web_script_info,
    download_web_script,
    delete_web_script,
]

EXECUTION_TOOLS = [
    execute_web_script,
    get_test_execution_status,
    run_webtest_suite,
    check_web_test_env,
    midscene_web_drive,
    find_web_test,
    list_webtest_suite_cases,
]
