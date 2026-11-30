"""
测试用例生成智能体工具模块

本目录包含所有测试用例生成智能体的工具定义，按功能分类组织：
- 测试用例管理: 创建、更新、批量操作
- 文档解析: 从 URL 下载并解析文档内容
- Excel 导出: 将测试用例导出为 Excel 文件
"""

# noqa  MC80OmFIVnBZMlhsa0pYb2phTTZTV3hhTWc9PTpjZWM0ZTBiMg==

from typing import List
from langchain_core.tools import BaseTool

from deeptutor.testlab_backend.agents.tools.testcase.testcase_tools import (
    create_test_case_tool,
    update_test_case_tool,
    batch_create_test_cases_tool,
)

from deeptutor.testlab_backend.agents.tools.testcase.document_tools import (
    parse_document_from_url,
)

from deeptutor.testlab_backend.agents.tools.testcase.excel_tools import (
    export_test_cases_to_excel,
    export_test_cases_to_csv,
)

# 按业务域分类的工具列表
TESTCASE_TOOLS = [
    create_test_case_tool,
    update_test_case_tool,
    batch_create_test_cases_tool,
]
# pylint: disable  MS80OmFIVnBZMlhsa0pYb2phTTZTV3hhTWc9PTpjZWM0ZTBiMg==

DOCUMENT_TOOLS = [
    parse_document_from_url,
]

EXCEL_TOOLS = [
    export_test_cases_to_excel,
    export_test_cases_to_csv,
]

ALL_LOCAL_TOOLS = TESTCASE_TOOLS + DOCUMENT_TOOLS + EXCEL_TOOLS


async def get_local_tools() -> List[BaseTool]:
    """
    获取所有本地工具列表。

    RAG 知识库工具由 DSH 按 MCP 服务库的绑定动态装配(见 mcp_plugins.py),
    此处只返回本地工具。
    """
    from deeptutor.testlab_backend.agents.base.infra_tools import get_infra_tools

    return get_infra_tools() + list(ALL_LOCAL_TOOLS)
# pylint: disable  Mi80OmFIVnBZMlhsa0pYb2phTTZTV3hhTWc9PTpjZWM0ZTBiMg==

# noqa  My80OmFIVnBZMlhsa0pYb2phTTZTV3hhTWc9PTpjZWM0ZTBiMg==

__all__ = [
    # 测试用例管理
    "create_test_case_tool",
    "update_test_case_tool",
    "batch_create_test_cases_tool",
    # 文档解析
    "parse_document_from_url",
    # Excel / CSV 导出
    "export_test_cases_to_excel",
    "export_test_cases_to_csv",
    # 分类列表
    "TESTCASE_TOOLS",
    "DOCUMENT_TOOLS",
    "EXCEL_TOOLS",
    "ALL_LOCAL_TOOLS",
    "get_local_tools",
]
