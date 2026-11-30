"""交互式 Web 浏览器任务的统一契约。

只改变 web_agent 当前 run 的探索资源，不改变无人值守或共享浏览器默认值。
"""
from __future__ import annotations

import os
from typing import Any

WEB_EXECUTION_MODE = "web_execution_mode"
VISIBLE_BROWSER_MODE = "headful"
BROWSERSKILL_SLUGS = frozenset({"browserskill", "bsk"})


def has_browser_bindings(servers) -> bool:
    """mcp.json 中 bsk 与 browserskill 是同一能力，保留原工具名前缀。"""
    names = {server.slug for server in servers}
    return "playwright" in names and not BROWSERSKILL_SLUGS.isdisjoint(names)


def headful_browser_servers(servers) -> list:
    """可见运行只使用完整且唯一的两套浏览器绑定，不自动扩散到所有 MCP。"""
    servers = list(servers)
    names = [server.slug for server in servers]
    if len(names) != len(set(names)):
        raise RuntimeError("可见探索存在重复 MCP 服务注册名，无法确定工具归属")
    browsers = [
        server for server in servers
        if server.slug == "playwright" or server.slug in BROWSERSKILL_SLUGS
    ]
    if not has_browser_bindings(browsers):
        raise RuntimeError("可见探索需要同时绑定 playwright 与 browserskill 到 Web 测试助手")
    if len(browsers) != 2:
        raise RuntimeError("可见探索只允许一个 Playwright 与一个 BrowserSkill 会话")
    return browsers


def execution_config(config: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize Runtime context and legacy Web-test assistants consistently."""
    runtime = ((config or {}).get("configurable") or {}).get("langgraph_runtime")
    context = dict(getattr(runtime, "context", None) or {})
    for key, value in ((config or {}).get("configurable") or {}).items():
        context.setdefault(key, value)
    # Existing Web-test chats predate the selector and carry no mode. The
    # scenario page defaults to visible dual exploration. Explicit headless
    # remains opt-in; other agent/context kinds keep their disabled default.
    if context.get("template_type") == "web_test" and not context.get(WEB_EXECUTION_MODE):
        context[WEB_EXECUTION_MODE] = VISIBLE_BROWSER_MODE
    return context


def is_headful_run(slug: str, config: dict[str, Any] | None) -> bool:
    return slug == "web_agent" and execution_config(config).get(WEB_EXECUTION_MODE) == VISIBLE_BROWSER_MODE


async def ensure_headful_prerequisites(
    slug: str, config: dict[str, Any] | None, *, probe: bool = True,
) -> None:
    """Preflight creates no Chrome; the real lease establishes and verifies it."""
    if not is_headful_run(slug, config):
        return
    from fastapi import HTTPException
    from deeptutor.testlab_backend.agents.tools.mcp_plugins import get_bound_mcp_servers
    headful_browser_servers(await get_bound_mcp_servers(slug))
    if not probe:
        from deeptutor.testlab_backend.api.v2.bsk_daemon import read_browserskill_status
        status = await read_browserskill_status()
        if not status.alive or status.status_error:
            raise HTTPException(503, status.message or "BrowserSkill daemon 不可用")
        return
    import asyncio
    from deeptutor.testlab_backend.agents.web_mcp.shared_browser import (
        BSK_INSTANCE_ENV, browser_allocation, probe_managed_chrome,
    )
    from deeptutor.testlab_backend.api.v2.bsk_daemon import require_browserskill_ready
    status = await require_browserskill_ready(wait_timeout=20.0)
    await asyncio.to_thread(probe_managed_chrome)
    allocation = browser_allocation()
    expected_instance = allocation[BSK_INSTANCE_ENV]
    matches = [item for item in status.browsers
               if not item.unresponsive and item.instance_id == expected_instance]
    if len(matches) != 1:
        raise RuntimeError("BrowserSkill 扩展不属于共享测试 Chrome 的专用 profile，拒绝换用其他浏览器")


class HeadfulRunGraph(__import__("langgraph.pregel", fromlist=["Pregel"]).Pregel):
    """A per-run graph copy, owning all its dynamically bound MCP sessions."""

    def __init__(self, plugin, **attrs):
        super().__init__(**attrs)
        self._testlab_browser_plugin = plugin

    def copy(self, update=None):
        attrs = {key: value for key, value in self.__dict__.items()
                 if key not in {"__orig_class__", "_testlab_browser_plugin"}}
        attrs.update(update or {})
        return type(self)(self._testlab_browser_plugin, **attrs)

    async def astream(self, input, config=None, **kwargs):
        async with self._testlab_browser_plugin.run_scope(config):
            async for chunk in super().astream(input, config, **kwargs):
                yield chunk

    async def astream_events(self, input, config=None, **kwargs):
        async with self._testlab_browser_plugin.run_scope(config):
            async for event in super().astream_events(input, config, **kwargs):
                yield event
