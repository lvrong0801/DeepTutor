"""Keep the TestLab MCP page on the base registry actually used by agents."""
from __future__ import annotations

from deeptutor.services.mcp.config import load_mcp_config, save_mcp_config

BUILTIN_RAG = "testlab-builtin-rag"


def _invalidate_bindings_cache() -> None:
    from deeptutor.testlab_backend.agents.tools import mcp_plugins

    mcp_plugins.invalidate_bindings_cache()


def sync_agent_binding(name: str, *, enabled: bool, agents: list[str]) -> None:
    """Atomically update only one definition, never reload shared connections.

    RAG is a capability marker for the platform's direct LightRAG tool.  Its
    former 8008 endpoint is not a connection that must be started or reloaded.
    """
    config = load_mcp_config()
    if name not in config.servers:
        raise ValueError(f"基座 MCP 注册表没有服务: {name}")
    server = config.servers[name]
    updated = server.model_copy(update={"enabled": enabled, "agents": list(agents)})
    if name == "rag":
        updated = updated.model_copy(update={"catalog_entry": BUILTIN_RAG})
    config.servers[name] = updated
    save_mcp_config(config)
    _invalidate_bindings_cache()


def sync_server_definition(server) -> None:
    """Mirror only connection fields; never expose credentials or reset bindings."""
    config = load_mcp_config()
    current = config.servers.get(server.slug)
    if current is None and server.slug == "browserskill" and "bsk" in config.servers:
        # 一次性的旧简称迁移；只保留原连接与绑定，不创建第二份注册。
        current = config.servers.pop("bsk")
    if current is None:
        raise ValueError(f"基座 MCP 注册表没有服务: {server.slug}")
    transport = {"stdio": "stdio", "sse": "sse", "streamable_http": "streamableHttp"}.get(
        server.transport,
    )
    if transport is None:
        raise ValueError(f"不支持的 MCP transport: {server.transport}")
    agents = list(getattr(current, "agents", None) or (current.model_extra or {}).get("agents") or [])
    config.servers[server.slug] = current.model_copy(update={
        "type": transport,
        "command": server.command or "",
        "args": list(server.args or []),
        "url": server.url or "",
        "agents": agents,
        "enabled": server.enabled,
    })
    save_mcp_config(config)
    _invalidate_bindings_cache()
