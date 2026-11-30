"""
Agent 工具包

当前包含测试用例(Testcase)相关本地工具与通用错误处理。
"""

from deeptutor.testlab_backend.agents.tools.error_handler import (
    wrap_tool_with_error_handling,
    wrap_tools_with_error_handling,
)
_TESTCASE_EXPORTS = {
    "TESTCASE_TOOLS",
    "DOCUMENT_TOOLS",
    "EXCEL_TOOLS",
    "ALL_TESTCASE_LOCAL_TOOLS",
    "get_testcase_local_tools",
}


def __getattr__(name: str):
    """Keep legacy exports without loading Excel/NumPy for unrelated MCP tools."""
    if name not in _TESTCASE_EXPORTS:
        raise AttributeError(name)
    from deeptutor.testlab_backend.agents.tools import testcase

    value = testcase.ALL_LOCAL_TOOLS if name == "ALL_TESTCASE_LOCAL_TOOLS" else getattr(
        testcase,
        "get_local_tools" if name == "get_testcase_local_tools" else name,
    )
    globals()[name] = value
    return value

__all__ = [
    # Testcase
    "get_testcase_local_tools",
    "TESTCASE_TOOLS",
    "DOCUMENT_TOOLS",
    "EXCEL_TOOLS",
    "ALL_TESTCASE_LOCAL_TOOLS",
    # 通用
    "wrap_tool_with_error_handling",
    "wrap_tools_with_error_handling",
]
