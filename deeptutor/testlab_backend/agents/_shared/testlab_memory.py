"""testlab surface memory — thin emit helpers.

Platform-related facts (MCP plumbing / env addresses / perf boundaries / agent
lifecycle / build hooks) belong in the *user-facing* memory surface ``testlab``,
not just in the WorkBuddy workspace's private ``.workbuddy/memory/``.

Two writing paths:

- :func:`emit` — fire-and-forget L1 trace event. Use from async code inside
  the testlab backend (agents, services, MCP plumbing). Never raises; failures
  are logged by the trace layer.
- :func:`emit_sync` — sync convenience wrapper. ONLY safe outside a running
  event loop.

Reading: platform UI / API can fetch L2 doc via ``GET /api/memory/doc/L2/testlab``
automatically (the surface is registered in :mod:`deeptutor.services.memory.paths`).
The next L2 update run consolidates trace into ``L2/testlab.md``.

Do NOT record front-end build / Next.js / Turbopack / web-build struggles here
— the user explicitly scoped testlab surface to: MCP·agent·langgraph·环境地址·
perf 边界. Front-end build logs stay in workspace memory only.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)

SURFACE = "testlab"  # keep in sync with deeptutor.services.memory.paths.Surface


async def emit(
    kind: str,
    payload: dict[str, Any],
    *,
    session_id: str | None = None,
    turn_id: str | None = None,
) -> str:
    """Append one L1 trace event on the testlab surface.

    Returns the trace id (``t_...``). Never raises — appended events are
    wrapped by the trace layer; here we additionally catch import / loop
    problems so testlab code can call this unconditionally.

    Imports are lazy: the heavy memory stack (consolidator → snapshot →
    workspace → settings → tools.catalog) drags optional deps like
    ``packaging.requirements`` that may be absent on a bare install; we
    only need :mod:`deeptutor.services.memory.trace` here.
    """
    try:
        from deeptutor.services.memory.trace import TraceEvent, append

        event = TraceEvent.new(
            SURFACE, kind, payload, session_id=session_id, turn_id=turn_id  # type: ignore[arg-type]
        )
        await append(event)
        return event.id
    except Exception:  # pragma: no cover — memory must never break testlab
        logger.warning("testlab_memory.emit failed kind=%s", kind, exc_info=True)
        return ""


def emit_sync(
    kind: str,
    payload: dict[str, Any],
    *,
    session_id: str | None = None,
    turn_id: str | None = None,
) -> str:
    """Sync wrapper for :func:`emit`. Use only from sync code outside a loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(emit(kind, payload, session_id=session_id, turn_id=turn_id))
    logger.warning(
        "testlab_memory.emit_sync called inside a running loop — schedule emit() instead; kind=%s",
        kind,
    )
    return ""


# ── Kind vocabulary (L2 consolidator-friendly) ──────────────────────────
#
# Use these ``kind`` strings instead of free-form ones so that the L2
# consolidator prompt sees a stable shape.
#
KIND_ENV_ADDRESS = "env_address"           # 环境地址钦定 (prod/test gateway, web tests base_url)
KIND_MCP_SERVER = "mcp_server"             # playwright-mcp / rag / etc 注册、绑定、重启、_POOL
KIND_AGENT_LIFECYCLE = "agent_lifecycle"   # langgraph/web_agent restart, port takeover, RunModelOverride
KIND_PERF_BOUNDARY = "perf_boundary"       # perf 压测边界、key 上限、模型名大小写、压测机
KIND_GOTCHA = "gotcha"                     # 已踩过的坑 + 修法 (open)
KIND_DECISION = "decision"                 # 用户钦定的方案选择

__all__ = [
    "SURFACE",
    "KIND_ENV_ADDRESS",
    "KIND_MCP_SERVER",
    "KIND_AGENT_LIFECYCLE",
    "KIND_PERF_BOUNDARY",
    "KIND_GOTCHA",
    "KIND_DECISION",
    "emit",
    "emit_sync",
]
