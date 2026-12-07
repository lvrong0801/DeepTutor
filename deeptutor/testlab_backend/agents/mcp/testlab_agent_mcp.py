"""testlab_agent_mcp — 通用 agent 业务工具 MCP server(替代 testlab_biz_mcp 的泛化版本).

每个 testlab agent(api/perf/security/android/testcase/scheduler/infra/web_mcp)有自己的
`tool_registry.get_local_tools()`,返回 List[langchain_core.tools.BaseTool].
本进程按 `--agent <slug>` view 动态 import 对应 registry,把所有 tools 经 fastmcp
streamable-http 暴露在给定端口,供 dsh CLI headless 调用.

设计原则:
  - 复用 web_agent 已验证的 BaseTool -> fastmcp bridge(exec 动态生成具体签名)
  - 不薄包装每个函数,统一读 args_schema (pydantic) -> 生成 fastmcp tool
  - 每个 agent 独立端口(web=8007, api=8011, perf=8012, security=8013, android=8014, testcase=8015, scheduler=8016, infra=8017)
  - 保留旧的 testlab_biz_mcp.py(web_agent 专用 :8007)不动,避免影响现有 dshruntime
  - chat_agent 无 tool_registry(纯对话+RAG),不走本服务

启动:
  cd D:/A-lvrong/PythonProject/DeepTutor
  .venv/Scripts/python.exe deeptutor/testlab_backend/agents/mcp/testlab_agent_mcp.py \
      --agent api --port 8011

dsh cordis.patch.yml 挂载示例(api):
  - insert:
    - id: mcp-testlab-api
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: testlab_api
        transport: streamable-http
        url: http://127.0.0.1:8011/mcp
        toolCallTimeoutMs: 60000
        failOnStartupError: true

版权所有 (c) 2023-2026 北京慧测信息技术有限公司(但问智能) 保留所有权利。
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import inspect
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Dict

# ===================================================================== TMPDIR 兜底
_DEFAULT_TMP = Path(__file__).resolve().parents[4] / "data" / "svc_tmp"
try:
    import tempfile

    tempfile.gettempdir()
except FileNotFoundError:
    _DEFAULT_TMP.mkdir(parents=True, exist_ok=True)
    os.environ["TMPDIR"] = str(_DEFAULT_TMP)
    os.environ["TMP"] = str(_DEFAULT_TMP)
    os.environ["TEMP"] = str(_DEFAULT_TMP)

from fastmcp import FastMCP  # noqa: E402

logger = logging.getLogger(__name__)


# ===================================================================== 支持的 agent slug -> module path
# web_mcp 已有自己的 testlab_biz_mcp.py 占 :8007,不在此处重复
# security/testcase 没有 agent 子目录下的 tool_registry,从 agents.tools.<slug> import
# scheduler/infra 标准结构,与 api 同模式
# chat 无 tool_registry(纯对话+RAG),不在本服务注册
SUPPORTED_AGENTS: dict[str, str] = {
    "web":      "deeptutor.testlab_backend.agents.web_mcp.tool_registry",
    "api":       "deeptutor.testlab_backend.agents.api.tool_registry",
    "perf":      "deeptutor.testlab_backend.agents.perf.tool_registry",
    "perf_llm":  "deeptutor.testlab_backend.agents.perf_llm.tool_registry",
    "perf_business": "deeptutor.testlab_backend.agents.perf_business.tool_registry",
    "android":   "deeptutor.testlab_backend.agents.android.tool_registry",
    "scheduler": "deeptutor.testlab_backend.agents.scheduler.tool_registry",
    "infra":     "deeptutor.testlab_backend.agents.infra.tool_registry",
    "security":  "deeptutor.testlab_backend.agents.tools.security",
    "testcase":  "deeptutor.testlab_backend.agents.tools.testcase",
}


def load_agent_tools(agent_slug: str) -> dict[str, Any]:
    """按 slug 动态 import 对应工具模块,返回 {tool_name: BaseTool} 映射.

    get_local_tools 可能是 sync(list) 或 async(coro) — async 的在调用方
    spawn loop 里 await;这里统一用 asyncio.run 取一次,因为 fastmcp server 主
    循环还没起.
    """
    if agent_slug not in SUPPORTED_AGENTS:
        raise ValueError(
            f"unsupported agent slug: {agent_slug!r}; "
            f"supported: {sorted(SUPPORTED_AGENTS.keys())}"
        )
    module_path = SUPPORTED_AGENTS[agent_slug]
    mod = importlib.import_module(module_path)
    get_local_tools = getattr(mod, "get_local_tools", None)
    if get_local_tools is None or not callable(get_local_tools):
        raise RuntimeError(f"{module_path}.get_local_tools not found/callable")
    from deeptutor.testlab_backend.agents.tools.error_handler import (
        wrap_tools_with_error_handling,
    )

    coro_or_tools = get_local_tools()
    # 兼容 async 函数(testcase) — spawn 时尚在 main thread,先解协程再 wrap
    if inspect.iscoroutine(coro_or_tools):
        tools = asyncio.run(_await_coro(coro_or_tools))
    else:
        tools = coro_or_tools
    tools = wrap_tools_with_error_handling(tools)
    return {t.name: t for t in tools}


async def _await_coro(coro):
    return await coro


# ===================================================================== fastmcp bridge

mcp = FastMCP(
    name="testlab_agent",  # 会被 --agent-slug 覆盖显示名
    instructions="DeepTutor agent business tools via fastmcp.",
)


TOOL_TIMEOUT_S: dict[str, float] = {
    "run_webtest_suite": 2040.0,
    "execute_web_script": 600.0,
    "midscene_web_drive": 600.0,
    "check_web_test_env": 120.0,
}
# pytest 结束后仍需 collect、Allure（最长 180s）和提交结果；这些时间不能占用
# pytest 自己的 timeout，也不能被 MCP 的默认总时限截断。
WEB_SUITE_COMPLETION_ALLOWANCE_S = 240.0


def _tool_timeout_s(tool_name: str, arguments: dict[str, Any] | None = None) -> float:
    override = os.environ.get(f"BIZ_TOOL_TIMEOUT_{tool_name.upper()}_S")
    try:
        configured = float(override) if override else TOOL_TIMEOUT_S.get(tool_name, 60.0)
        if tool_name == "run_webtest_suite" and (arguments or {}).get("timeout") is not None:
            configured = max(60, min(1800, int(arguments["timeout"]))) + WEB_SUITE_COMPLETION_ALLOWANCE_S
        if not (0 < configured <= MCP_TOOL_TIMEOUT_LIMIT_S):
            raise ValueError("tool timeout outside the supported range")
        return configured
    except (TypeError, ValueError):
        logger.warning("invalid timeout for %s: %r", tool_name, override or (arguments or {}).get("timeout"))
        return 60.0


# MCP 协议/执行器的总时限也必须能覆盖报告生成与持久化，而不只是 pytest。
MCP_TOOL_TIMEOUT_LIMIT_S = 2200.0


def _tool_runnable_config() -> dict[str, dict[str, Any]]:
    """把 dsh 的每次运行上下文还给原 LangChain 工具，不依赖进程可变全局变量。"""
    context: dict[str, Any] = {
        key: os.environ.get(f"TESTLAB_{key.upper()}", "")
        for key in (
            "project_id", "project_identifier", "folder_id", "user_id", "thread_id",
            "web_execution_mode", "browser_auth_dataset", "browser_auth_row",
        )
    }
    from deeptutor.testlab_backend.services.destructive_confirmation import AUTHORIZATION_KEY
    approval = os.environ.get("TESTLAB_DESTRUCTIVE_CONFIRMATION", "")
    if approval:
        try:
            value = json.loads(approval)
        except json.JSONDecodeError:
            # Production child env must be JSON; never guess or coerce a token.
            value = {"invalid": True}
        # authorized_config() returns the private scope itself. Restore that
        # exact shape in both LangChain views; malformed or extra outer data
        # never becomes an approval on its own.
        scope = value.get(AUTHORIZATION_KEY) if isinstance(value, dict) else None
        if isinstance(scope, dict):
            context[AUTHORIZATION_KEY] = scope
    return {"configurable": dict(context), "metadata": dict(context)}


def _register_langchain_tool(lc_tool, tool_name: str) -> None:
    """完整保留原 BaseTool 的类型/默认参数，不让数组和布尔量退化为字符串。"""
    parameters = []
    annotations: dict[str, Any] = {}
    for name, field in lc_tool.args_schema.model_fields.items():
        annotations[name] = field.annotation
        default = inspect.Parameter.empty if field.is_required() else field.get_default(
            call_default_factory=True, validated_data={}
        )
        parameters.append(inspect.Parameter(
            name, inspect.Parameter.KEYWORD_ONLY,
            default=default, annotation=field.annotation,
        ))
    async def _bridge(**kwargs: Any) -> Dict[str, Any]:
        from langchain_core.runnables.config import var_child_runnable_config

        arguments = {key: value for key, value in kwargs.items() if value is not None}
        # 只恢复原运行时的 get_config() / Runtime 配置可见性，保留各 agent
        # 原有参数契约；project_identifier 等是否作为工具参数字段由各自提示词
        # 和工具 schema 决定，不在公共 MCP 桥里替它们自动改写。
        token = var_child_runnable_config.set(_tool_runnable_config())
        try:
            result = await asyncio.wait_for(
                lc_tool.ainvoke(arguments, config=_tool_runnable_config()),
                timeout=_tool_timeout_s(tool_name, arguments),
            )
            return {"success": True, "result": result}
        except asyncio.TimeoutError:
            return {"success": False, "error": (
                f"tool_timeout: {_tool_timeout_s(tool_name, arguments):.0f}s exceeded"
            )}
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("testlab_agent %s failed", tool_name)
            return {"success": False, "error": f"{type(exc).__name__}: {exc}"}
        finally:
            var_child_runnable_config.reset(token)

    _bridge.__name__ = tool_name
    _bridge.__doc__ = (lc_tool.description or f"call {tool_name}").strip()
    # FastMCP 的函数模型直接读取 __annotations__；仅设置 __signature__ 会 KeyError。
    _bridge.__annotations__ = {**annotations, "return": Dict[str, Any]}
    _bridge.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
        parameters, return_annotation=Dict[str, Any]
    )
    mcp.add_tool(_bridge)


# ===================================================================== main


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="DeepTutor per-agent MCP server")
    p.add_argument(
        "--agent",
        required=True,
        choices=sorted(SUPPORTED_AGENTS.keys()),
        help=f"agent slug (one of {sorted(SUPPORTED_AGENTS.keys())})",
    )
    p.add_argument("--transport", default="streamable-http", choices=["stdio", "sse", "streamable-http"])
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, required=True, help="port (api=8011, perf=8012, security=8013, android=8014, testcase=8015, scheduler=8016, infra=8017)")
    return p.parse_args()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s | %(message)s",
        stream=sys.stderr,
    )
    args = parse_args()

    biz_tools = load_agent_tools(args.agent)
    logger.info("loaded %d tools for agent=%s", len(biz_tools), args.agent)

    # 重置 mcp name (不带空格,因为 serverName 会进 dsh 工具名前缀 mcp__<name>__*)
    import re

    server_name = os.environ.get("TESTLAB_BIZ_MCP_SERVER_NAME") or f"testlab_{args.agent}"
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", server_name):
        raise ValueError("TESTLAB_BIZ_MCP_SERVER_NAME 格式非法")
    # FastMCP 3.4 的 initialize 读取底层 LowLevelServer；外层显示名不用于握手。
    mcp._name = server_name
    mcp._mcp_server.name = server_name
    instructions = (
        f"MCP source: mcp:{server_name}. "
        f"DeepTutor {args.agent} agent business tools via fastmcp."
    )
    # dsh publishes the initialize response's low-level server instructions
    # into system/message under `mcp:testlab_<agent>`; retain both views.
    mcp._instructions = instructions
    mcp._mcp_server.instructions = instructions

    for _name, _tool in biz_tools.items():
        # 原工具清单必须原子继承；缺一个工具就拒绝启动残缺 agent，
        # 不能让 health 仍按 registry 的工具数报告成功。
        _register_langchain_tool(_tool, _name)

    # health probe
    @mcp.tool
    async def testlab_health() -> Dict[str, Any]:
        return {
            "ok": True,
            "agent": args.agent,
            "tool_count": len(biz_tools),
            "tools": sorted(biz_tools.keys()),
        }

    logger.info(
        "testlab_%s MCP Server -> %s:%s (%s) tools=%d",
        args.agent, args.host, args.port, args.transport, len(biz_tools) + 1,
    )

    if args.transport == "stdio":
        mcp.run()
    elif args.transport == "sse":
        mcp.run(transport="sse", host=args.host, port=args.port)
    else:
        mcp.run(transport="streamable-http", host=args.host, port=args.port)


if __name__ == "__main__":
    main()
