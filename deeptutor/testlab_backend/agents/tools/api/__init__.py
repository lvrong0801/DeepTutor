"""
API Agent 工具模块

本目录包含所有 API 测试智能体的工具定义，按功能分类组织。
"""
"""
版权所有 (c) 2023-2026 北京慧测信息技术有限公司(但问智能) 保留所有权利。

本代码版权归北京慧测信息技术有限公司(但问智能)所有，仅用于学习交流目的，未经公司商业授权，
不得用于任何商业用途，包括但不限于商业环境部署、售卖或以任何形式进行商业获利。违者必究。

授权商业应用请联系微信：huice666
"""


from typing import List
from langchain_core.tools import BaseTool

from deeptutor.testlab_backend.agents.tools.api.openapi_tools import (
    list_api_endpoints,
    get_endpoint_details,
    get_multiple_endpoints_details,
    get_folder_structure,
)

from deeptutor.testlab_backend.agents.tools.api.artifacts_tools import (
    save_test_plan,
    save_test_cases,
    save_test_script,
    get_endpoint_artifacts,
    get_artifact_content,
)

from deeptutor.testlab_backend.agents.tools.api.script_tools import (
    get_api_script_info,
    download_api_script,
    delete_api_script,
)
# pylint: disable  MC80OmFIVnBZMlhsa0pYb2phTTZUMU56ZWc9PTpjNjAzNDcyYQ==

from deeptutor.testlab_backend.agents.tools.api.execution_tools import (
    execute_api_script,
    get_test_execution_status,
)

from deeptutor.testlab_backend.agents.tools.api.runner_tools import (
    run_tests,
    run_test_suite,
    parse_test_results,
)

from deeptutor.testlab_backend.agents.tools.api.batch_tools import (
    batch_generate_tests,
    batch_run_tests,
)

from deeptutor.testlab_backend.agents.tools.api.scenario_tools import (
    create_test_scenario,
    update_test_scenario,
    add_scenario_step,
    update_scenario_step,
    add_data_mapping,
    add_step_extractor,
    add_step_assertion,
    get_scenario_details,
    list_test_scenarios,
    execute_scenario,
)

# 按业务域分类的工具列表
OPENAPI_TOOLS = [
    list_api_endpoints,
    get_endpoint_details,
    get_multiple_endpoints_details,
    get_folder_structure,
]
# noqa  MS80OmFIVnBZMlhsa0pYb2phTTZUMU56ZWc9PTpjNjAzNDcyYQ==

ARTIFACT_TOOLS = [
    save_test_plan,
    save_test_cases,
    save_test_script,
    get_endpoint_artifacts,
    get_artifact_content,
]

SCRIPT_TOOLS = [
    get_api_script_info,
    download_api_script,
    delete_api_script,
]

EXECUTION_TOOLS = [
    execute_api_script,
    get_test_execution_status,
]
# type: ignore  Mi80OmFIVnBZMlhsa0pYb2phTTZUMU56ZWc9PTpjNjAzNDcyYQ==

RUNNER_TOOLS = [
    run_tests,
    run_test_suite,
    parse_test_results,
]

BATCH_TOOLS = [
    batch_generate_tests,
    batch_run_tests,
]

SCENARIO_TOOLS = [
    create_test_scenario,
    update_test_scenario,
    add_scenario_step,
    update_scenario_step,
    add_data_mapping,
    add_step_extractor,
    add_step_assertion,
    get_scenario_details,
    list_test_scenarios,
    execute_scenario,
]

ALL_API_TOOLS = (
    OPENAPI_TOOLS
    + ARTIFACT_TOOLS
    + SCRIPT_TOOLS
    + EXECUTION_TOOLS
    + RUNNER_TOOLS
    + BATCH_TOOLS
    + SCENARIO_TOOLS
)
# type: ignore  My80OmFIVnBZMlhsa0pYb2phTTZUMU56ZWc9PTpjNjAzNDcyYQ==


def get_local_tools() -> List[BaseTool]:
    """
    获取所有 API 本地工具列表。

    MCP 工具在 agent.py 中异步加载，此处只返回本地工具。
    """
    return list(ALL_API_TOOLS)


__all__ = [
    # OpenAPI
    "list_api_endpoints",
    "get_endpoint_details",
    "get_multiple_endpoints_details",
    "get_folder_structure",
    # 成果物
    "save_test_plan",
    "save_test_cases",
    "save_test_script",
    "get_endpoint_artifacts",
    "get_artifact_content",
    # 脚本
    "get_api_script_info",
    "download_api_script",
    "delete_api_script",
    # 执行
    "execute_api_script",
    "get_test_execution_status",
    # 运行器
    "run_tests",
    "run_test_suite",
    "parse_test_results",
    # 批量
    "batch_generate_tests",
    "batch_run_tests",
    # 场景
    "create_test_scenario",
    "update_test_scenario",
    "add_scenario_step",
    "update_scenario_step",
    "add_data_mapping",
    "add_step_extractor",
    "add_step_assertion",
    "get_scenario_details",
    "list_test_scenarios",
    "execute_scenario",
    # 分类列表
    "OPENAPI_TOOLS",
    "ARTIFACT_TOOLS",
    "SCRIPT_TOOLS",
    "EXECUTION_TOOLS",
    "RUNNER_TOOLS",
    "BATCH_TOOLS",
    "SCENARIO_TOOLS",
    "ALL_API_TOOLS",
    "get_local_tools",
]
