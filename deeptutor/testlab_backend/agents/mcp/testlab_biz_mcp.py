"""Web agent 原工具注册表的 MCP 出口（保留 :8007 启动入口）。

工具清单、参数和异常包装来自 web_mcp.tool_registry，不再另维护 21 工具副本。
公共实现位于 testlab_agent_mcp，避免基础设施工具/数据集工具在 dsh 中丢失。
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

_DEFAULT_TMP = str(Path(__file__).resolve().parents[4] / "data" / "svc_tmp")
Path(_DEFAULT_TMP).mkdir(parents=True, exist_ok=True)
os.environ.setdefault("TMPDIR", _DEFAULT_TMP)
os.environ.setdefault("TMP", _DEFAULT_TMP)
os.environ.setdefault("TEMP", _DEFAULT_TMP)

from deeptutor.testlab_backend.agents.mcp.testlab_agent_mcp import (  # noqa: E402
    _register_langchain_tool,
    load_agent_tools,
    mcp,
)

mcp._name = "testlab_biz"
BIZ_MCP_INSTRUCTIONS = (
    "MCP source: mcp:testlab_biz. "
    "DeepTutor agent business tools via fastmcp. "
    "DeepTutor Web 测试原业务工具，包含基础设施和数据集能力。"
)
# FastMCP 的 initialize 握手读取底层 LowLevelServer.instructions；
# 外层 _instructions 不参与握手，必须同步，不能依赖私有外观提供证明。
mcp._instructions = BIZ_MCP_INSTRUCTIONS
mcp._mcp_server.instructions = BIZ_MCP_INSTRUCTIONS
BIZ_TOOLS = load_agent_tools("web")

for _name, _tool in BIZ_TOOLS.items():
    _register_langchain_tool(_tool, _name)


@mcp.tool
async def testlab_biz_health() -> dict:
    """返回原注册表的工具清单，供 dsh/服务管理探活。"""
    return {"success": True, "tool_count": len(BIZ_TOOLS), "tools": sorted(BIZ_TOOLS)}


def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    parser = argparse.ArgumentParser(description="DeepTutor web_agent 原工具 MCP")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8007)
    parser.add_argument("--transport", default="streamable-http",
                        choices=["stdio", "sse", "streamable-http"])
    args = parser.parse_args()
    logging.getLogger(__name__).info("testlab_biz: %d original tools", len(BIZ_TOOLS))
    mcp.run(transport=args.transport, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
