"""MCP 服务库路由

- GET    /mcp-servers                 列表(env/headers 值脱敏)
- POST   /mcp-servers                 新增
- GET    /mcp-servers/{id}            详情
- PATCH  /mcp-servers/{id}            修改(env/headers 留空字段保持不变)
- DELETE /mcp-servers/{id}            删除(级联删绑定)
- POST   /mcp-servers/{id}/test       连接测试(列出工具并回写 last_test_*)
- POST   /mcp-servers/{id}/start      拉起本机进程(需配 command;远程 transport)
- POST   /mcp-servers/{id}/stop       回收本机进程(pidfile / url 端口反查)
- PUT    /mcp-servers/{id}/bindings   设置 agent 绑定(下一轮模型调用即生效)

stdio 类型意味着在本机执行该命令——仅管理员可配,前端表单已加警示。
进程托管细节见 services/mcp_launcher.py;响应的 process_alive 为 None 表示不可托管。
"""

from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from deeptutor.testlab_backend.api.deps import CurrentUserIdDep, DbSessionDep
from deeptutor.testlab_backend.models.skill_package import MCPAgentBinding, MCPServer
from deeptutor.testlab_backend.services import mcp_launcher
from deeptutor.testlab_backend.services.mcp_registry_sync import sync_agent_binding, sync_server_definition

router = APIRouter()

SECRET_KEYS = ("env", "headers")
MASK = "********"


def _runtime_plugins():
    """Load the agent middleware only when a mutating operation needs it."""
    from deeptutor.testlab_backend.agents.tools import mcp_plugins

    return mcp_plugins


class MCPServerIn(BaseModel):
    slug: str = Field(min_length=2, max_length=60)
    name: str = Field(min_length=1, max_length=200)
    description: Optional[str] = None
    transport: str
    command: Optional[str] = None
    args: Optional[list[str]] = None
    env: Optional[dict[str, str]] = None
    url: Optional[str] = None
    headers: Optional[dict[str, str]] = None
    enabled: bool = True
    tool_timeout_seconds: Optional[int] = Field(None, ge=1, le=3600)


class MCPServerPatch(BaseModel):
    slug: Optional[str] = Field(None, min_length=2, max_length=60)
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    description: Optional[str] = None
    transport: Optional[str] = None
    command: Optional[str] = None
    args: Optional[list[str]] = None
    env: Optional[dict[str, str]] = None
    url: Optional[str] = None
    headers: Optional[dict[str, str]] = None
    enabled: Optional[bool] = None
    tool_timeout_seconds: Optional[int] = Field(None, ge=1, le=3600)


class BindingsIn(BaseModel):
    agents: list[str] = Field(default_factory=list)


def _mask(mapping: dict | None) -> dict:
    return {k: MASK for k in (mapping or {})}


def _out(s: MCPServer, agents: list[str]) -> dict[str, Any]:
    return {
        "id": str(s.id),
        "slug": s.slug,
        "name": s.name,
        "description": s.description,
        "transport": s.transport,
        "command": s.command,
        "args": s.args or [],
        "env": _mask(s.env),
        "url": s.url,
        "headers": _mask(s.headers),
        "enabled": s.enabled,
        "tool_timeout_seconds": s.tool_timeout_seconds,
        # rag is provided by the platform's direct rag_kb_query tool.  A stopped
        # legacy 8008 process is not an error and must never be auto-restarted.
        "process_alive": None if s.slug == "rag" else mcp_launcher.process_alive(s),
        "capability": "platform_kb" if s.slug == "rag" else "mcp",
        "agents": agents,
        "last_test_ok": s.last_test_ok,
        "last_test_tools": s.last_test_tools,
        "last_test_error": s.last_test_error,
        "created_at": s.created_at.isoformat() if s.created_at else None,
        "updated_at": s.updated_at.isoformat() if s.updated_at else None,
    }


async def _get_or_404(db, server_id: UUID) -> MCPServer:
    row = (await db.execute(select(MCPServer).where(MCPServer.id == server_id))).scalar_one_or_none()
    if row is None:
        raise HTTPException(404, "MCP 服务不存在")
    return row


@router.get("")
async def list_servers(db: DbSessionDep, _: CurrentUserIdDep):
    servers = (await db.execute(select(MCPServer).order_by(MCPServer.slug))).scalars().all()
    bind_rows = (await db.execute(select(MCPAgentBinding.server_id, MCPAgentBinding.agent))).all()
    bind_map: dict[Any, list[str]] = {}
    for sid, agent in bind_rows:
        bind_map.setdefault(sid, []).append(agent)
    items = [_out(s, sorted(bind_map.get(s.id, []))) for s in servers]
    return {"items": items, "total": len(items)}


@router.post("")
async def create_server(db: DbSessionDep, _: CurrentUserIdDep, body: MCPServerIn):
    try:
        _runtime_plugins().validate_server_config(
            body.slug, body.transport, body.command, body.url
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    dup = (await db.execute(select(MCPServer.id).where(MCPServer.slug == body.slug))).scalar_one_or_none()
    if dup:
        raise HTTPException(409, f"slug 已存在: {body.slug}")
    row = MCPServer(**body.model_dump())
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return _out(row, [])


@router.get("/{server_id}")
async def get_server(db: DbSessionDep, _: CurrentUserIdDep, server_id: UUID):
    row = await _get_or_404(db, server_id)
    agents = (
        await db.execute(select(MCPAgentBinding.agent).where(MCPAgentBinding.server_id == row.id))
    ).scalars().all()
    return _out(row, sorted(agents))


@router.patch("/{server_id}")
async def update_server(db: DbSessionDep, _: CurrentUserIdDep, server_id: UUID, body: MCPServerPatch):
    row = await _get_or_404(db, server_id)
    data = body.model_dump(exclude_unset=True)
    # env/headers 中被掩码回传的值视为"保持不变"
    for key in SECRET_KEYS:
        if isinstance(data.get(key), dict):
            merged = dict(getattr(row, key) or {})
            for k, v in data[key].items():
                if v in (None, ""):
                    merged.pop(k, None)
                elif v != MASK:
                    merged[k] = v
            data[key] = merged
    merged_view = {**{f.name: getattr(row, f.name) for f in MCPServer.__table__.columns}, **data}
    try:
        _runtime_plugins().validate_server_config(
            merged_view["slug"], merged_view["transport"],
            merged_view["command"], merged_view["url"]
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    if data.get("slug") and data["slug"] != row.slug:
        dup = (await db.execute(select(MCPServer.id).where(MCPServer.slug == data["slug"]))).scalar_one_or_none()
        if dup:
            raise HTTPException(409, f"slug 已存在: {data['slug']}")
    for k, v in data.items():
        setattr(row, k, v)
    await db.commit()
    await db.refresh(row)
    # DB 是服务页面登记源，基座 mcp.json 是 dsh 每轮实际读取的兼容性镜像。
    sync_server_definition(row)
    _runtime_plugins().invalidate_bindings_cache()
    agents = (
        await db.execute(select(MCPAgentBinding.agent).where(MCPAgentBinding.server_id == row.id))
    ).scalars().all()
    return _out(row, sorted(agents))


@router.delete("/{server_id}")
async def delete_server(db: DbSessionDep, _: CurrentUserIdDep, server_id: UUID):
    row = await _get_or_404(db, server_id)
    await db.execute(delete(MCPAgentBinding).where(MCPAgentBinding.server_id == row.id))
    await db.delete(row)
    await db.commit()
    _runtime_plugins().invalidate_bindings_cache()
    return {"deleted": True}


@router.post("/{server_id}/test")
async def test_server(db: DbSessionDep, _: CurrentUserIdDep, server_id: UUID, timeout: int = Query(30, ge=5, le=120)):
    import asyncio

    from langchain_mcp_adapters.client import MultiServerMCPClient
    from langchain_mcp_adapters.tools import load_mcp_tools

    row = await _get_or_404(db, server_id)
    if row.slug == "rag":
        # The platform exposes this native tool to agents without a child process
        # or an external MCP handshake. Never invoke the retired FastMCP proxy.
        tools = [tool.name for tool in _runtime_plugins().PLATFORM_KB_TOOLS["rag"]]
        if tools != ["rag_kb_query"]:
            raise HTTPException(503, "内置知识库工具 rag_kb_query 未注册")
        return {"ok": True, "tools_count": 1, "error": None, "capability": "platform_kb"}
    cfg = _runtime_plugins().build_client_config(row)
    ok, tools_count, error = False, None, None
    try:
        client = MultiServerMCPClient({row.slug: cfg})
        async with client.session(row.slug) as session:
            tools = await asyncio.wait_for(load_mcp_tools(session), timeout=timeout)
            tools_count = len(tools)
            ok = True
    except Exception as e:
        error = str(e)[:500]
    row.last_test_ok = ok
    row.last_test_tools = tools_count
    row.last_test_error = error
    await db.commit()
    return {"ok": ok, "tools_count": tools_count, "error": error}


@router.post("/{server_id}/start")
async def start_server(db: DbSessionDep, _: CurrentUserIdDep, server_id: UUID):
    """拉起配备了 command 的远程 MCP 服务(DETACHED,uvicorn 重启不受影响)"""
    row = await _get_or_404(db, server_id)
    try:
        return mcp_launcher.start_server(row)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/{server_id}/stop")
async def stop_server(db: DbSessionDep, _: CurrentUserIdDep, server_id: UUID):
    """回收服务进程:pidfile 优先,缺失时按 url 端口反查(也覆盖手工拉起的实例)"""
    row = await _get_or_404(db, server_id)
    return mcp_launcher.stop_server(row)


@router.put("/{server_id}/bindings")
async def set_bindings(db: DbSessionDep, _: CurrentUserIdDep, server_id: UUID, body: BindingsIn):
    row = await _get_or_404(db, server_id)
    from deeptutor.testlab_backend.services.skill_store_service import AGENT_SKILL_TARGETS

    unknown = [a for a in body.agents if a not in AGENT_SKILL_TARGETS]
    if unknown:
        raise HTTPException(400, f"未知 agent: {unknown}")
    current = set(
        (await db.execute(select(MCPAgentBinding.agent).where(MCPAgentBinding.server_id == row.id))).scalars().all()
    )
    desired = set(body.agents)
    for agent in desired - current:
        db.add(MCPAgentBinding(server_id=row.id, agent=agent))
    if current - desired:
        await db.execute(
            delete(MCPAgentBinding).where(
                MCPAgentBinding.server_id == row.id, MCPAgentBinding.agent.in_(list(current - desired))
            )
        )
    await db.commit()
    try:
        # Compatibility mirror only: dsh/langgraph read this base registry,
        # not the legacy PG binding rows above. No shared process is reloaded.
        sync_agent_binding(row.slug, enabled=row.enabled, agents=sorted(desired))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    _runtime_plugins().invalidate_bindings_cache()
    return {"server_id": str(row.id), "agents": sorted(desired)}
