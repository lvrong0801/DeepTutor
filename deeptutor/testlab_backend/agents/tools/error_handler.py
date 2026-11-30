"""
工具错误处理包装器

将工具错误转换为错误消息，而不是抛出异常，防止 Agent 执行中断。
"""


import asyncio
from functools import wraps
from typing import Any
from langchain_core.tools import BaseTool, ToolException
import logging
import json

logger = logging.getLogger(__name__)
# noqa  MC80OmFIVnBZMlhsa0pYb2phTTZORFkxWWc9PTo4OTgyZTVlZQ==

# pragma: no cover  MS80OmFIVnBZMlhsa0pYb2phTTZORFkxWWc9PTo4OTgyZTVlZQ==

def wrap_tool_with_error_handling(tool: BaseTool) -> BaseTool:
    """
    包装工具，使其在出错时返回错误信息而不是抛出异常

    Args:
        tool: 原始工具

    Returns:
        包装后的工具
    """
    original_run = tool._run
    original_arun = tool._arun

    @wraps(original_run)
    def wrapped_run(*args: Any, **kwargs: Any) -> Any:
        try:
            return original_run(*args, **kwargs)
        except ToolException as e:
            error_msg = f"Tool '{tool.name}' encountered an error: {str(e)}"
            logger.warning(error_msg)
            # 返回元组格式 (content, artifact)，符合 response_format='content_and_artifact'
            error_info = {
                "success": False,
                "error": str(e),
                "error_type": "ToolException",
                "message": error_msg,
                "note": "This error was caught and returned as a message. You can analyze the error and try a different approach."
            }
            error_json = json.dumps(error_info, ensure_ascii=False)
            # 返回元组：(content, artifact)
            return (error_json, {"error": True, "tool": tool.name})
        except Exception as e:
            error_msg = f"Tool '{tool.name}' encountered an unexpected error: {str(e)}"
            logger.error(error_msg, exc_info=True)
            # 返回元组格式 (content, artifact)
            error_info = {
                "success": False,
                "error": str(e),
                "error_type": type(e).__name__,
                "message": error_msg,
                "note": "This error was caught and returned as a message. You can analyze the error and try a different approach."
            }
            error_json = json.dumps(error_info, ensure_ascii=False)
            # 返回元组：(content, artifact)
            return (error_json, {"error": True, "tool": tool.name})

    @wraps(original_arun)
    async def wrapped_arun(*args: Any, **kwargs: Any) -> Any:
        try:
            return await original_arun(*args, **kwargs)
        except ToolException as e:
            error_msg = f"Tool '{tool.name}' encountered an error: {str(e)}"
            logger.warning(error_msg)
            # 返回元组格式 (content, artifact)
            error_info = {
                "success": False,
                "error": str(e),
                "error_type": "ToolException",
                "message": error_msg,
                "note": "This error was caught and returned as a message. You can analyze the error and try a different approach."
            }
            error_json = json.dumps(error_info, ensure_ascii=False)
            # 返回元组：(content, artifact)
            return (error_json, {"error": True, "tool": tool.name})
        except Exception as e:
            error_msg = f"Tool '{tool.name}' encountered an unexpected error: {str(e)}"
            logger.error(error_msg, exc_info=True)
            # 返回元组格式 (content, artifact)
            error_info = {
                "success": False,
                "error": str(e),
                "error_type": type(e).__name__,
                "message": error_msg,
                "note": "This error was caught and returned as a message. You can analyze the error and try a different approach."
            }
            error_json = json.dumps(error_info, ensure_ascii=False)
            # 返回元组：(content, artifact)
            return (error_json, {"error": True, "tool": tool.name})

    # 替换工具的运行方法
    tool._run = wrapped_run
    tool._arun = wrapped_arun

    return tool


def wrap_tools_with_error_handling(tools: list[BaseTool],
                                   tool_patterns: list[str] | None = None) -> list[BaseTool]:
    """
    批量包装工具

    Args:
        tools: 工具列表
        tool_patterns: 需要包装的工具名称模式列表（如 ["browser_", "playwright-test/"]）
                      如果为 None，则包装所有工具

    Returns:
        包装后的工具列表
    """
    wrapped_tools = []
# type: ignore  Mi80OmFIVnBZMlhsa0pYb2phTTZORFkxWWc9PTo4OTgyZTVlZQ==

    for tool in tools:
        should_wrap = False

        if tool_patterns is None:
            # 包装所有工具
            should_wrap = True
        else:
            # 检查工具名称是否匹配任何模式
            for pattern in tool_patterns:
                if pattern in tool.name:
                    should_wrap = True
                    break

        if should_wrap:
            logger.info(f"Wrapping tool '{tool.name}' with error handling")
            wrapped_tools.append(wrap_tool_with_error_handling(tool))
        else:
            wrapped_tools.append(tool)

    return wrapped_tools


def wrap_tool_with_timeout(tool: BaseTool, timeout: float) -> BaseTool:
    """
    为工具的异步调用加超时兜底:超过 timeout 未返回即转为可恢复错误消息,
    防止 MCP 浏览器工具挂死导致整轮对话无响应(本次 web 助手卡死事故对策)。

    只包 _arun:MCP 工具调用走异步路径;本地长任务(如套件执行)自身有子进程超时,不在此包装。
    """
    original_arun = tool._arun

    @wraps(original_arun)
    async def wrapped_arun(*args: Any, **kwargs: Any) -> Any:
        try:
            return await asyncio.wait_for(original_arun(*args, **kwargs), timeout=timeout)
        except (asyncio.TimeoutError, TimeoutError):
            error_msg = f"工具 {tool.name} 调用超过 {timeout:.0f}s 未返回,已按失败处理"
            logger.error(error_msg)
            error_info = {
                "success": False,
                "error": error_msg,
                "error_type": "TimeoutError",
                "message": error_msg,
                "note": "该 MCP 工具所属服务可能卡死或未启动。按服务库(MCP 服务页)检查对应服务状态与绑定,"
                        "或换用其它可用工具继续;无法推进时如实报告用户。",
            }
            return (json.dumps(error_info, ensure_ascii=False), {"error": True, "tool": tool.name})

    tool._arun = wrapped_arun
    return tool


def wrap_tools_with_timeout(tools: list[BaseTool], timeout: float = 120.0) -> list[BaseTool]:
    """批量为工具加异步调用超时兜底(默认 120s)。"""
    wrapped = []
    for tool in tools:
        logger.info(f"Wrapping tool '{tool.name}' with {timeout:.0f}s timeout")
        wrapped.append(wrap_tool_with_timeout(tool, timeout))
    return wrapped
# pylint: disable  My80OmFIVnBZMlhsa0pYb2phTTZORFkxWWc9PTo4OTgyZTVlZQ==
