"""MCP 服务库运行时:按 DB 绑定把外部 MCP 工具热注入 agent。

- 绑定存 mcp_agent_bindings(REST 维护);每个模型调用前按 agent 读取(TTL 缓存,
  默认 15s),连接失败的静默降级为空表不阻塞对话。
- stdio/sse/streamable_http 三种 transport;每个服务按配置哈希持有常驻 session
  (AsyncExitStack),配置变更自动重连,解绑后连接在下轮刷新关闭。
- 工具名统一加 "<slug>__" 前缀防与本地工具碰撞;执行走 PluginMCPMiddleware
  的 awrap_tool_call(request.override(tool=...))——框架对动态工具的要求,
  见 langchain.agents.factory DYNAMIC_TOOL_ERROR_TEMPLATE Option 2。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from contextlib import AsyncExitStack, asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from deeptutor.testlab_backend.agents._shared.messages import append_to_system_message
from langchain.agents.middleware import AgentMiddleware
from langchain_core.tools import BaseTool, tool
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools
from sqlalchemy import select

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.config.settings import settings

# 单源化阶段 1（2026-11-07）:
# testlab agent 的 MCP 注入改成 **只读基座 mcp.json**，不再读 PG `mcp_servers`
# 或 `mcp_agent_bindings`。绑定关系由 mcp.json 中 MCPServerConfig.agents
# （testlab 扩展字段，list[str]）维护。PG 老表保留但本模块不再使用。
from deeptutor.testlab_backend.models.skill_package import MCPAgentBinding as _DeprecatedMCPAgentBinding  # noqa: F401  # 仅向后兼容保留;本模块不再使用
from deeptutor.testlab_backend.models.skill_package import MCPServer  # noqa: F401  # 仅供类型注解

logger = logging.getLogger(__name__)
REPO_ROOT = Path(__file__).resolve().parents[4]

TRANSPORTS = ("stdio", "sse", "streamable_http")


# ===================================================================== 内置平台知识库工具
# DeepTutor 基座自带知识库(平台「知识库」页维护,含已登记的 LightRAG 服务)。
# 测试模块 agent 直接调用内置检索,不再经过外挂 rag MCP 进程。
# 工具名以 rag_ 开头:与既有 RAGMiddleware 的过滤前缀一致,复用 enable_rag 开关。
# kb_name 可省(默认取平台状态为 ready 的第一个知识库),降低 agent 的调用门槛。

def _default_kb_name() -> str | None:
    """平台「知识库」页里第一个 ready 的 KB(已经含 LightRAG 等外部索引源)。"""
    try:
        cfg = json.loads(
            (Path(__file__).resolve().parents[4] / "data" / "knowledge_bases" / "kb_config.json").read_text(encoding="utf-8")
        )
    except Exception:
        return None
    entries = list((cfg.get("knowledge_bases") or {}).items())
    entries.sort(key=lambda kv: 0 if (kv[1] or {}).get("status") == "ready" else 1)
    return entries[0][0] if entries else None


@tool("rag_kb_query")
async def _rag_kb_query(query: str, kb_name: str | None = None) -> str:
    """从平台知识库检索与 query 最相关的片段,返回汇总答案和来源。

    kb_name 不传时用平台状态为 ready 的第一个知识库(新部署的 LightRAG 服务
    在「知识库」页一登记就进来,不用 agent 操心名字)。
    """
    from deeptutor.tools.rag_tool import rag_search

    kb = (kb_name or "").strip() or _default_kb_name()
    if not kb:
        return json.dumps(
            {"error": "平台尚未登记任何可用的知识库,请先到「知识库」页添加"},
            ensure_ascii=False,
        )
    try:
        result = await rag_search(query=query, kb_name=kb)
    except Exception as exc:
        return json.dumps(
            {
                "kb_name": kb,
                "error": f"知识库检索失败: {type(exc).__name__}: {exc}",
            },
            ensure_ascii=False,
        )
    return json.dumps(
        {
            "kb_name": kb,
            "answer": result.get("answer"),
            "sources": result.get("sources", []),
        },
        ensure_ascii=False,
    )


PLATFORM_KB_TOOLS: dict[str, list] = {"rag": [_rag_kb_query]}


# ===================================================================== 配置

def validate_server_config(slug: str, transport: str, command: str | None, url: str | None) -> None:
    import re

    if not re.match(r"^[a-z0-9]([a-z0-9-]{0,58}[a-z0-9])?$", slug or "") or "--" in slug:
        raise ValueError("slug 须为小写字母/数字/单连字符(2-60 位),用于工具名前缀")
    if transport not in TRANSPORTS:
        raise ValueError(f"transport 仅支持 {TRANSPORTS}")
    if transport == "stdio":
        if not (command or "").strip():
            raise ValueError("stdio 类型必须提供 command")
    else:
        if not (url or "").strip():
            raise ValueError(f"{transport} 类型必须提供 url")


def build_client_config(server: MCPServer | dict) -> dict:
    """转成 MultiServerMCPClient 的单服务配置。"""
    get = (lambda k, d=None: server.get(k, d)) if isinstance(server, dict) else (lambda k, d=None: getattr(server, k, d))
    transport = get("transport")
    if transport == "stdio":
        env = {"PYTHONIOENCODING": "utf-8"}
        env.update(get("env") or {})
        return {
            "transport": "stdio",
            "command": get("command"),
            "args": get("args") or [],
            "env": env,
        }
    cfg: dict[str, Any] = {"transport": transport, "url": get("url")}
    headers = get("headers") or {}
    if headers:
        cfg["headers"] = headers
    return cfg


def _config_hash(slug: str, cfg: dict) -> str:
    return hashlib.sha256(f"{slug}|{json.dumps(cfg, sort_keys=True, default=str)}".encode()).hexdigest()


# ===================================================================== 连接池

class _ServerEntry:
    __slots__ = ("config_hash", "stack", "tools", "error", "failed_at", "lock", "slug", "timeout")

    def __init__(self, slug: str) -> None:
        self.slug = slug
        self.config_hash = ""
        self.stack: AsyncExitStack | None = None
        self.tools: list = []
        self.error: str | None = None
        self.failed_at = 0.0
        self.timeout: int | None = None
        self.lock = asyncio.Lock()


_POOL: dict[UUID, _ServerEntry] = {}


# ===================================================================== 自愈(self-heal)
#
# 2026-11-07 用户钦定:testlab agent 的 MCP 工具调用失败时,**先尝试自己拉起 MCP
# 服务进程,解决不了再降级为空表**。此前行为是 _connect 失败仅记 entry.error,
# 60s 后才 retry 且从不会拉起进程——一旦 8931 playwright-mcp 没起,所有
# web_agent 对话立刻 ConnectError 卡死。
#
# 兜底约束:
# - 只对本机 URL(127.0.0.1 / localhost / ::1)且配置了 command 的服务尝试拉起;
#   远程 URL 自己拉不动,直接留给 _connect 走原逻辑。
# - 每个 server 一把 self-heal 锁,并发线程不重复拉起。
# - 一次失败节流 60s(与 _connect 的 retry_due 共用窗口),防止 spin。
# - 自愈失败不抛错,记 warning 后照常走 _connect,让其写入 entry.error。

_SELF_HEAL_MIN_INTERVAL_S = 60.0
_SELF_HEAL_LOCKS: dict[str, asyncio.Lock] = {}
_SELF_HEAL_LAST_ATTEMPT: dict[str, float] = {}


def _self_heal_lock(slug: str) -> asyncio.Lock:
    lock = _SELF_HEAL_LOCKS.get(slug)
    if lock is None:
        lock = asyncio.Lock()
        _SELF_HEAL_LOCKS[slug] = lock
    return lock


def _is_local_url(url: str) -> bool:
    """该 MCP 服务 URL 是否指向本机(只对本机 URL 才能拉起本地进程)"""
    if not url:
        return False
    try:
        from urllib.parse import urlparse

        host = (urlparse(url).hostname or "").lower()
        return host in {"127.0.0.1", "localhost", "::1", "0.0.0.0"}
    except Exception:
        return False


async def _maybe_self_heal(server: Any) -> bool:
    """连接失败后兜底拉起本机 MCP 进程。返回 True 表示已尝试拉起且进程似乎存活。

    不抛错。任何子失败(无 command、launcher 不通、超时)都吞,让上层走 _connect 原逻辑。
    """
    slug = getattr(server, "slug", "") or ""
    url = getattr(server, "url", "") or ""
    if not slug or not _is_local_url(url):
        return False

    now = time.monotonic()
    last = _SELF_HEAL_LAST_ATTEMPT.get(slug, 0.0)
    if now - last < _SELF_HEAL_MIN_INTERVAL_S:
        return False

    lock = _self_heal_lock(slug)
    if lock.locked():
        return False  # 另一线程正在拉起;不阻塞自己

    async with lock:
        _SELF_HEAL_LAST_ATTEMPT[slug] = time.monotonic()
        try:
            from deeptutor.testlab_backend.services import mcp_launcher

            if not mcp_launcher.manageable(server):
                logger.info("self-heal skip slug=%s: not manageable (no command/url/transport)", slug)
                return False
            if mcp_launcher.process_alive(server):
                # PID 还在但入口仍 connect 失败? 多半是悬挂 session,留给 _POOL/reset 路径;
                # 我们不重复拉起新进程,直接返回 False 走原 retry。
                return False

            logger.warning("self-heal: MCP %s 本机进程不在,尝试拉起(url=%s)...", slug, url)
            result = await asyncio.to_thread(mcp_launcher.start_server, server)
            ok = bool(result.get("ok"))
            alive = bool(result.get("alive"))
            msg = result.get("message") or ""
            if ok and alive:
                logger.warning("self-heal: MCP %s 拉起成功 pid=%s", slug, result.get("pid"))
                return True
            logger.warning("self-heal: MCP %s 拉起未就绪 ok=%s alive=%s msg=%s", slug, ok, alive, msg)
            return False
        except Exception as exc:
            logger.warning("self-heal: MCP %s 拉起异常: %s", slug, exc)
            return False


async def _connect(entry: _ServerEntry, slug: str, cfg: dict, chash: str, tool_timeout: int | None = None) -> None:
    """(重)建常驻 session 并加载工具,加 slug 前缀。所有异常吞为 entry.error。"""
    if entry.stack is not None:
        try:
            await entry.stack.aclose()
        except Exception:
            pass
        entry.stack = None
        entry.tools = []
    stack = AsyncExitStack()
    try:
        client = MultiServerMCPClient({slug: cfg})
        session = await asyncio.wait_for(stack.enter_async_context(client.session(slug)), timeout=30)
        tools = await asyncio.wait_for(load_mcp_tools(session), timeout=30)
        for tool in tools:
            tool.name = f"{slug}__{getattr(tool, 'name', '') or 'tool'}"
        if tool_timeout:
            from deeptutor.testlab_backend.agents.tools.error_handler import wrap_tools_with_timeout

            tools = wrap_tools_with_timeout(tools, timeout=float(tool_timeout))
        entry.stack = stack
        entry.tools = tools
        entry.error = None
        entry.config_hash = chash
        logger.info("MCP 服务 %s 已接入,工具数=%d: %s", slug, len(tools), [t.name for t in tools])
    except BaseException as e:
        # 成功才转移 stack 所有权给池；失败/取消时必须在这里关闭本次 session。
        await asyncio.shield(stack.aclose())
        if isinstance(e, asyncio.CancelledError):
            raise
        entry.error = str(e)
        entry.failed_at = time.monotonic()
        entry.tools = []
        logger.warning("MCP 服务 %s 接入失败(降级为空): %s", slug, e)


async def _get_server_tools(server: MCPServer) -> list:
    cfg = build_client_config(server)
    chash = _config_hash(server.slug, cfg)
    timeout = getattr(server, "tool_timeout_seconds", None)
    entry = _POOL.get(server.id)
    if entry is None:
        entry = _ServerEntry(server.slug)
        _POOL[server.id] = entry
    async with entry.lock:
        retry_due = entry.error and (time.monotonic() - entry.failed_at) > 60
        need_reconnect = entry.config_hash != chash or retry_due or entry.timeout != timeout
        if need_reconnect:
            # 首次连接 (entry.config_hash="") 或 上次连接失败 → 先试自愈拉起
            # (本机 URL + 有 command 才生效);无论自愈成败都继续走 _connect,
            # 让其刷新 entry.error / entry.tools
            is_first_try = not entry.config_hash
            if is_first_try or entry.error:
                await _maybe_self_heal(server)
            await _connect(entry, server.slug, cfg, chash, timeout)
            entry.timeout = timeout
        return list(entry.tools)


async def _drop_stale(wanted_ids: set[UUID]) -> None:
    for sid in [sid for sid in _POOL if sid not in wanted_ids]:
        entry = _POOL.pop(sid)
        if entry.stack is not None:
            try:
                await entry.stack.aclose()
            except Exception:
                pass
        logger.info("MCP 服务 %s 已解绑,连接已关闭", entry.slug)


# ===================================================================== 绑定读取

_BINDINGS_CACHE: dict[str, tuple[float, list]] = {}


def _base_registry_servers() -> list:
    """基座「个性化」里配置的 MCP 服务(部署级 settings/mcp.json)。

    单源化融合约定（2026-11-07）:
    - testlab agent 的 MCP 注入 **只从基座 mcp.json 读**,不再 merge PG
      `mcp_servers`/`mcp_agent_bindings`(legacy 已废弃)
    - 每个 MCPServerConfig 可加 `agents: list[str]` 字段(testlab 扩展):
      声明该 server 仅对哪些 testlab agent 生效;空/缺省表示对所有 agent 生效
      (与基座原生行为一致)。
    - 读取失败时降级为空,不影响 agent 主流程。
    """
    try:
        from deeptutor.services.mcp.config import load_mcp_config
        cfg = load_mcp_config()
    except Exception as e:  # 基座尚未初始化等场景,降级为空
        logger.warning("读取基座 MCP 注册表失败(降级为空): %s", e)
        return []
    transport_map = {"stdio": "stdio", "sse": "sse", "streamableHttp": "streamable_http"}
    out: list = []
    for name, sc in cfg.servers.items():
        if not sc.enabled:
            continue
        rtype = sc.resolved_type()
        if rtype is None or rtype not in transport_map:
            continue
        # testlab 扩展字段(基座 MCPServerConfig 不识别,但 pydantic 默认 ignore
        # extra fields,因此 agents 字段会出现在 model_extra;为最大兼容,这里
        # 也从原始 dict 兜底取一次)
        agents_field = (
            getattr(sc, "agents", None)
            or (getattr(sc, "model_extra", None) or {}).get("agents")
            or []
        )
        out.append(
            SimpleNamespace(
                id=f"base:{name}",
                slug=name,
                name=name,
                description=f"来自基座个性化配置",
                transport=transport_map[rtype],
                command=sc.command or None,
                args=list(sc.args or []),
                env=dict(sc.env or {}),
                url=sc.url or None,
                headers=dict(sc.headers or {}),
                enabled=True,
                tool_timeout_seconds=sc.tool_timeout,
                enabled_tools=list(sc.enabled_tools or []),
                disabled_tools=list(sc.disabled_tools or []),
                agents=list(agents_field) if isinstance(agents_field, list) else [],
            )
        )
    return out


def _tool_allowed(server: Any, tool_name: str) -> bool:
    """按服务的 enabled_tools/disabled_tools 过滤工具(个性化配置可裁剪)。

    测试平台 DB 里的 MCPServer 没有这两个字段,视为全放行。
    工具名带 "<slug>__" 前缀,过滤按去掉前缀后的裸名判断。
    """
    enabled = getattr(server, "enabled_tools", None)
    disabled = getattr(server, "disabled_tools", None)
    if not enabled and not disabled:
        return True
    raw = tool_name.split("__", 1)[1] if "__" in (tool_name or "") else (tool_name or "")
    if disabled and (raw in disabled or tool_name in disabled):
        return False
    if enabled and "*" not in enabled:
        return raw in enabled or tool_name in enabled
    return True


async def _load_bound_servers(agent: str) -> list:
    """返回该 agent 可用的 MCP 服务列表(= 基座个性化 mcp.json,按 agents 字段过滤)。

    单源化阶段 1:
    - 不再读 PG `mcp_servers`/`mcp_agent_bindings`(已废弃,保留为只读视图)
    - mcp.json 中每个 server 可加 `agents: list[str]` 字段;空数组或不设置
      表示对所有 testlab agent 生效(默认行为),非空表示仅对指定 agent 生效
    """
    hit = _BINDINGS_CACHE.get(agent)
    ttl = settings.mcp_binding_cache_ttl
    if hit and (time.monotonic() - hit[0]) < ttl:
        return hit[1]
    base_servers = _base_registry_servers()
    # agents 字段为空 → 所有 agent 可用;非空 → 仅对列表内 agent 生效
    merged = [s for s in base_servers if not s.agents or agent in s.agents]
    _BINDINGS_CACHE[agent] = (time.monotonic(), merged)
    return merged


def invalidate_bindings_cache() -> None:
    """REST 侧改绑定/配置后调用,下一轮模型调用立即生效。"""
    _BINDINGS_CACHE.clear()


async def reset_pool_entry(server_id: UUID) -> bool:
    """关闭并清掉指定 server 的常驻 MCP session,下次 _get_server_tools 时重建。

    场景: server 进程被外部重启(如 mcp_launcher stop → start)后,pool 里
    持有的旧 ClientSession 已断,但 config_hash 一致且无 error →
    _get_server_tools 不会自动 reconnect, tool 调用会持续 ClosedResourceError。
    """
    entry = _POOL.pop(server_id, None)
    if entry is None:
        return False
    if entry.stack is not None:
        try:
            await entry.stack.aclose()
        except Exception:
            pass
    return True


async def get_bound_mcp_servers(agent: str) -> list:
    """供 dsh 等其他运行时复用原 MCP 绑定；保持与 LangGraph 同一真源。"""
    return await _load_bound_servers(agent)


async def get_bound_mcp_tools(agent: str) -> tuple[list, list[str]]:
    """返回 (工具列表, 每个已接入服务的摘要行)。

    slug 名为 `rag` 的绑定不再拉起外挂 MCP 进程,而是注入平台知识库
    的内置检索工具(DeepTutor 基座自带,工具名与旧 rag MCP 同前缀约定)。
    """
    servers = await _load_bound_servers(agent)
    if not servers:
        await _drop_stale(set())
        return [], []
    await _drop_stale({s.id for s in servers if str(getattr(s, "slug", "")) != "rag"})
    tools: list = []
    notes: list[str] = []
    for s in servers:
        if str(getattr(s, "slug", "")) == "rag":
            tools.extend(PLATFORM_KB_TOOLS["rag"])
            notes.append(
                "- 内置平台知识库「rag」(基座自带): 1 个工具 `rag_kb_query`"
            )
            continue
        st = await _get_server_tools(s)
        st = [t for t in st if _tool_allowed(s, getattr(t, "name", ""))]
        tools.extend(st)
        if st:
            notes.append(f"- 服务 `{s.slug}`({s.name}): {len(st)} 个工具,前缀 `{s.slug}__`")
        else:
            notes.append(f"- 服务 `{s.slug}`({s.name}): 连接失败不可用")
    return tools, notes


# ===================================================================== 中间件

PLUGIN_PROMPT_TEMPLATE = """

---

# 🔌 检索 / MCP 工具(动态接入)

当前会话按管理员配置接入了以下服务(包含平台内置知识库),工具与本地工具同样可调:

{server_notes}

调用外部工具失败时如实告知用户该服务不可用,不要反复重试。"""


class PluginMCPMiddleware(AgentMiddleware):
    """按 DB 绑定为 agent 热注入外部 MCP 工具(见 app/agents/tools/mcp_plugins.py)。"""

    def __init__(self, agent: str) -> None:
        super().__init__()
        self.agent = agent
        # 同一图可并发处理多个 run。工具目录属于当前协程树，不能放进中间件单例。
        self._run_tools: ContextVar[list[BaseTool] | None] = ContextVar(
            f"testlab_{agent}_run_tools", default=None,
        )
        self._run_tool_by_name: ContextVar[dict[str, BaseTool]] = ContextVar(
            f"testlab_{agent}_run_tool_by_name", default={},
        )

    @asynccontextmanager
    async def run_scope(self, config: dict | None):
        """同一运行对象持有动态工具；完整执行退出时由外层关闭资源。"""
        from deeptutor.testlab_backend.agents.web_mcp.browser_execution import is_headful_run
        if not is_headful_run(self.agent, config):
            yield self
            return
        from deeptutor.testlab_backend.agents.web_mcp.browser_auth import apply_browser_auth_context
        from deeptutor.testlab_backend.agents.web_mcp.browser_execution import execution_config
        from deeptutor.testlab_backend.agents.web_mcp.shared_browser import browser_allocation
        from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import (
            _bound_browserskill_server, _isolated_playwright_server,
            _BROWSER_PRIVATE_GENERATION, _BROWSER_SECRET_VALUES, PreparedRuntime,
            _browser_secret_bindings, cleanup_browser_secret_files,
            bind_browser_secret_to_server,
        )
        runtime_context = execution_config(config)
        if not runtime_context.get("project_identifier"):
            raise ValueError("可见 Web 测试缺少 project_identifier，拒绝读取其他项目的登录数据")
        context = {
            **runtime_context,
            **await apply_browser_auth_context(runtime_context, required=False),
            **browser_allocation(),
        }
        from deeptutor.testlab_backend.agents.web_mcp.browser_execution import ensure_headful_prerequisites
        await ensure_headful_prerequisites(self.agent, {"configurable": context})
        servers = await get_bound_mcp_servers(self.agent)
        from deeptutor.testlab_backend.agents.web_mcp.browser_execution import headful_browser_servers
        servers = headful_browser_servers(servers)
        from deeptutor.testlab_backend.agents.web_mcp.shared_browser import shared_browser_lock
        from uuid import uuid4
        prepared_thread_id = f"native-{uuid4().hex}"
        runtime_dir = REPO_ROOT / "data" / "dsh_runtime" / prepared_thread_id
        generation = uuid4().hex
        # Keep one ownership record for both native child env and cleanup. The
        # actual isolated server is assembled below; its non-secret args are
        # still supplied by the real playwright registry entry.
        prepared = PreparedRuntime([{"name": "playwright", "transport": "stdio"}], {})
        prepared.__dict__[_BROWSER_PRIVATE_GENERATION] = generation
        prepared.__dict__[_BROWSER_SECRET_VALUES] = ()
        async with shared_browser_lock(context):
            tools: list[BaseTool] = []
            tool_token = self._run_tools.set(tools)
            # 从进入 scope 起本轮目录始终拒绝共享池回退。
            tool_by_name: dict[str, BaseTool] = {}
            name_token = self._run_tool_by_name.set(tool_by_name)
            stack = AsyncExitStack()
            try:
                async with stack:
                    for server in servers:
                        isolated = _isolated_playwright_server({
                            "transport": server.transport, "command": server.command,
                            "args": list(server.args or []), "url": server.url,
                            "cwd": str(REPO_ROOT), "env": dict(server.env or {}),
                        }, headed=True, runtime_context=context) if server.slug == "playwright" else _bound_browserskill_server({
                            "transport": server.transport, "command": server.command,
                            "args": list(server.args or []), "url": server.url,
                            "env": dict(server.env or {}), "headers": dict(server.headers or {}),
                        }, context)
                        if server.slug == "playwright":
                            secret_env, _sensitive = await _browser_secret_bindings(
                                context, prepared_thread_id, generation, prepared,
                            )
                            bind_browser_secret_to_server(isolated, secret_env, prepared)
                            prepared.__dict__[_BROWSER_SECRET_VALUES] = _sensitive
                        if isolated.get("transport") != "stdio":
                            raise RuntimeError("可见 Web 测试需要本次运行专属的 stdio MCP 会话")
                        cfg = build_client_config({
                            **isolated,
                            "env": dict(isolated.get("_runtime_env") or isolated.get("env") or {}),
                        })
                        client = MultiServerMCPClient({server.slug: cfg})
                        session = await stack.enter_async_context(client.session(server.slug))
                        connected = [
                            tool for tool in await load_mcp_tools(session)
                            if _tool_allowed(server, tool.name)
                        ]
                        for tool in connected:
                            prefix = f"{server.slug}__"
                            if not tool.name.startswith(prefix):
                                tool.name = f"{prefix}{tool.name}"
                            if tool.name in tool_by_name:
                                raise RuntimeError(f"可见探索检测到重复工具名，拒绝错误分派: {tool.name}")
                            tool_by_name[tool.name] = tool
                        tools.extend(connected)
                    yield self
            finally:
                cleanup_browser_secret_files(runtime_dir, prepared)
                self._run_tools.reset(tool_token)
                self._run_tool_by_name.reset(name_token)

    def execute_run_tool(self, request, handler):
        assert self._run_tools.get() is not None
        tool = self._run_tool_by_name.get().get(request.tool_call.get("name", ""))
        if tool is not None:
            return handler(request.override(tool=tool))
        if request.tool.name.startswith(("playwright__", "browserskill__", "bsk__")):
            raise RuntimeError(f"本次可见运行未授权 {request.tool.name}")
        return handler(request)
    def _prefixed(self, name: str) -> bool:
        return "__" in (name or "")

    def _is_platform_kb_tool(self, name: str) -> bool:
        return (name or "").startswith("rag_")

    async def awrap_model_call(self, request, handler):
        run_tools = self._run_tools.get()
        if run_tools is not None:
            notes = ["- 本次由 Playwright 与 BrowserSkill 共用平台测试专用 Chrome 持久化 profile；各自只操作自己新建的任务 tab，不借用已有 tab。普通 DOM 操作直接执行，不主动请求常规人工帮助；验证码、OTP、扫码、支付等遵循扩展安全设置，不做绕过。"]
            tools = run_tools
            new_request = request.override(tools=list(request.tools) + tools)
            appendix = PLUGIN_PROMPT_TEMPLATE.format(server_notes="\n".join(notes))
            return await handler(new_request.override(
                system_message=append_to_system_message(new_request.system_message, appendix),
            ))
        try:
            tools, notes = await get_bound_mcp_tools(self.agent)
        except Exception as e:
            logger.warning("MCP 插件注入失败(忽略): %s", e)
            return await handler(request)
        if not tools:
            return await handler(request)
        new_request = request.override(tools=list(request.tools) + tools)
        appendix = PLUGIN_PROMPT_TEMPLATE.format(server_notes="\n".join(notes))
        new_request = new_request.override(
            system_message=append_to_system_message(new_request.system_message, appendix)
        )
        return await handler(new_request)

    def wrap_model_call(self, request, handler):
        return handler(request)

    async def awrap_tool_call(self, request, handler):
        """动态工具执行:把模型调用的 slug__ 前缀工具替换回活连接上的真实工具实例。

        注意:ToolCallRequest 只有 tool_call/tool/state/runtime 四个字段(无 tools),
        池内未命中时原样放行,由 ToolNode 用模型请求里已注入的实例执行。
        平台内置的知识库检索工具(rag_ 前缀)直接被 ToolNode 执行,无需此处兜底。
        """
        if self._run_tools.get() is not None:
            return await self.execute_run_tool(request, handler)
        name = request.tool_call.get("name", "")
        if self._prefixed(name):
            servers = await _load_bound_servers(self.agent)
            for s in servers:
                if name.startswith(f"{s.slug}__"):
                    for tool in await _get_server_tools(s):
                        if tool.name == name:
                            return await handler(request.override(tool=tool))
        return await handler(request)

    def wrap_tool_call(self, request, handler):
        return handler(request)
