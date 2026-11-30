# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "fastmcp>=4.0",
#     "httpx>=0.27",
#     "python-dotenv>=1.0",
# ]
# ///
"""
LightRAG 知识库 MCP Server —— 单文件版

参考 rag_server.py 的生产级结构实现的 LightRAG MCP 查询服务：
- 8 个工具：RAG 问答 / 上下文检索 / 结构化检索 / 图谱搜索 / 子图 / 标签 / 文档状态 / 健康检查
- 认证：JWT（/login 用户名密码） 或 API Key，二选一；401 自动重新登录
- 多租户/工作区：可配置的 Workspace 请求头（企业版 LightRAG 用 LIGHTRAG-WORKSPACE）
- 生产级：httpx 连接池 + 指数退避自动重试 + 生命周期管理

用法（PEP723 内联依赖，无需预建 venv）：
    # 交互自检（stdio 调试）
    uv run lightrag_kb_mcp.py --username admin --password xxx --workspace token_factory
    # 跑成 SSE 服务给其他项目用
    uv run lightrag_kb_mcp.py --transport sse --port 8008

配置优先级：命令行参数 > 环境变量(LIGHTRAG_*) > 当前目录 .env > 内置默认。
环境变量：LIGHTRAG_BASE_URL / LIGHTRAG_API_KEY / LIGHTRAG_USERNAME /
          LIGHTRAG_PASSWORD / LIGHTRAG_WORKSPACE / LIGHTRAG_WORKSPACE_HEADER / LIGHTRAG_TIMEOUT

MCP 客户端注册示例（stdio）：
    {
      "mcp_servers": {
        "lightrag_kb": {
          "command": "uv",
          "args": ["run", "C:\\\\path\\\\lightrag_kb_mcp.py", "--transport", "stdio",
                   "--username", "admin", "--password", "xxx", "--workspace", "token_factory"],
          "timeout": 600
        }
      }
    }
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from typing import Any, Dict, List, Optional

import httpx
from dotenv import load_dotenv
from fastmcp import FastMCP

# ===================================================================== 常量

logger = logging.getLogger("lightrag-kb-mcp")

VALID_MODES = ("local", "global", "hybrid", "naive", "mix", "bypass")

DEFAULT_BASE_URL = "http://localhost:5173"
DEFAULT_TIMEOUT = 300.0      # hybrid 带 LLM 生成冷启动可到 100s+，默认留足
MAX_RETRIES = 3
RETRY_BACKOFF = 1.0

# 企业版 LightRAG（本项目）用 LIGHTRAG-WORKSPACE；上游多租户版常见 X-Space-Id
DEFAULT_WORKSPACE_HEADER = "LIGHTRAG-WORKSPACE"


# ===================================================================== 配置

class ServerConfig:
    """集中解析配置：命令行 > 环境变量 > .env > 默认"""

    def __init__(self, args: argparse.Namespace) -> None:
        self.base_url: str = (
            args.base_url or os.environ.get("LIGHTRAG_BASE_URL") or DEFAULT_BASE_URL
        ).rstrip("/")
        self.api_key: Optional[str] = args.api_key or os.environ.get("LIGHTRAG_API_KEY")
        self.username: Optional[str] = args.username or os.environ.get("LIGHTRAG_USERNAME")
        self.password: Optional[str] = args.password or os.environ.get("LIGHTRAG_PASSWORD")
        self.workspace: str = (
            args.workspace if args.workspace is not None
            else os.environ.get("LIGHTRAG_WORKSPACE", "")
        )
        self.workspace_header: str = (
            args.workspace_header
            or os.environ.get("LIGHTRAG_WORKSPACE_HEADER")
            or DEFAULT_WORKSPACE_HEADER
        )
        self.timeout: float = float(
            args.timeout or float(os.environ.get("LIGHTRAG_TIMEOUT", DEFAULT_TIMEOUT))
        )
        self.api_timeout: float = min(self.timeout, max(self.timeout, 300.0))
        self.transport: str = args.transport
        self.host: str = args.host
        self.port: int = args.port

    def describe_auth(self) -> str:
        if self.username and self.password:
            return f"JWT登录({self.username})"
        if self.api_key:
            return "API Key"
        return "无认证（要求服务端未开启 auth 或已信任来源）"


# ===================================================================== 异常

class RAGAPIError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"[HTTP {status_code}] {detail}")


# ===================================================================== HTTP 客户端

class LightRAGClient:
    """LightRAG API 客户端

    - httpx.AsyncClient 连接池
    - JWT 自动登录 / 401 自动续期；或 API Key 直通
    - Workspace 请求头注入（header 名可配，兼容 LightRAG 多租户变体）
    - 自动重试 + 指数退避
    """

    def __init__(self, cfg: ServerConfig) -> None:
        self.cfg = cfg
        self._client: Optional[httpx.AsyncClient] = None
        self._jwt: Optional[str] = None
        self._lock = asyncio.Lock()

    # ---- 鉴权 ----

    async def _login(self) -> str:
        c = self.cfg
        if not (c.username and c.password):
            raise RAGAPIError(401, "缺少用户名/密码（--username/--password 或 LIGHTRAG_USERNAME/LIGHTRAG_PASSWORD）")
        async with httpx.AsyncClient(base_url=c.base_url, timeout=c.timeout) as tmp:
            resp = await tmp.post(
                "/login",
                data={"username": c.username, "password": c.password},
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            if resp.status_code != 200:
                raise RAGAPIError(resp.status_code, f"登录失败: {resp.text[:200]}")
            token = resp.json().get("access_token")
            if not token:
                raise RAGAPIError(500, f"登录响应缺少 access_token: {resp.text[:200]}")
            logger.info("JWT 登录成功: %s @ %s", c.username, c.base_url)
            return token

    def _headers(self) -> Dict[str, str]:
        c = self.cfg
        h: Dict[str, str] = {"Content-Type": "application/json"}
        if self._jwt:
            h["Authorization"] = f"Bearer {self._jwt}"
        elif c.api_key:
            h["Authorization"] = f"Bearer {c.api_key}"
            # 上游 LightRAG 也支持 X-API-Key；附带无害
            h["X-API-Key"] = c.api_key
        if c.workspace_header and c.workspace:
            h[c.workspace_header] = c.workspace
        return h

    async def _ensure(self) -> httpx.AsyncClient:
        async with self._lock:
            if self._client is None or self._client.is_closed:
                if self.cfg.username and self.cfg.password and not self._jwt:
                    self._jwt = await self._login()
                self._client = httpx.AsyncClient(
                    base_url=self.cfg.base_url,
                    headers=self._headers(),
                    timeout=self.cfg.timeout,
                )
            return self._client

    async def close(self) -> None:
        if self._client and not self._client.is_closed:
            await self._client.aclose()
        self._client = None
        self._jwt = None

    # ---- 带重试与 401 续期的请求 ----

    async def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Optional[Dict[str, Any]] = None,
        params: Optional[Dict[str, Any]] = None,
        workspace: Optional[str] = None,
    ) -> Any:
        client = await self._ensure()
        extra: Dict[str, str] = {}
        if workspace is not None and self.cfg.workspace_header:
            extra[self.cfg.workspace_header] = workspace

        last_exc: Optional[Exception] = None
        for attempt in range(MAX_RETRIES):
            try:
                resp = await client.request(method, path, json=json_body, params=params, headers=extra or None)
                resp.raise_for_status()
                if resp.content:
                    return resp.json()
                return {}
            except httpx.HTTPStatusError as e:
                code = e.response.status_code
                if code == 401 and self.cfg.username and self.cfg.password:
                    logger.info("JWT 过期，重新登录…")
                    await self.close()
                    self._jwt = None
                    client = await self._ensure()
                    last_exc = e
                    continue
                if 400 <= code < 500:
                    detail = e.response.text[:300]
                    try:
                        detail = e.response.json().get("detail", detail)
                    except Exception:
                        pass
                    raise RAGAPIError(code, str(detail)) from e
                last_exc = e
            except (httpx.RequestError, httpx.TimeoutException) as e:
                last_exc = e
            if attempt < MAX_RETRIES - 1:
                wait = RETRY_BACKOFF * (2 ** attempt)
                logger.warning("%s %s 失败(%d/%d)，%.1fs 后重试: %s", method, path, attempt + 1, MAX_RETRIES, wait, last_exc)
                await asyncio.sleep(wait)
        raise RAGAPIError(502, f"{method} {path} 重试 {MAX_RETRIES} 次仍失败: {last_exc}")

    async def post(self, path: str, body: Dict[str, Any], workspace: Optional[str] = None) -> Any:
        return await self.request("POST", path, json_body=body, workspace=workspace)

    async def get(self, path: str, params: Optional[Dict[str, Any]] = None, workspace: Optional[str] = None) -> Any:
        return await self.request("GET", path, params=params, workspace=workspace)


# ===================================================================== 全局单例（stdio 单进程模型足够）

_CONFIG: Optional[ServerConfig] = None
_CLIENT: Optional[LightRAGClient] = None


def set_config(cfg: ServerConfig) -> None:
    global _CONFIG, _CLIENT
    _CONFIG = cfg
    _CLIENT = LightRAGClient(cfg)


def _client() -> LightRAGClient:
    assert _CLIENT is not None, "server config not initialized (call main / set_config first)"
    return _CLIENT


# ===================================================================== 业务实现（供工具薄封装，也可直接调用）

async def _kb_query(query: str, mode: str, workspace: Optional[str],
                    include_references: bool, top_k: Optional[int],
                    chunk_top_k: Optional[int], enable_rerank: Optional[bool],
                    stream: bool = False) -> Dict[str, Any]:
    body: Dict[str, Any] = {"query": query, "mode": mode, "include_references": include_references}
    if top_k is not None:
        body["top_k"] = top_k
    if chunk_top_k is not None:
        body["chunk_top_k"] = chunk_top_k
    if enable_rerank is not None:
        body["enable_rerank"] = enable_rerank
    if stream:
        body["stream"] = True
    ws = workspace  # None → 用客户端默认工作区
    result = await _client().post("/query", body, workspace=ws)
    return result if isinstance(result, dict) else {"response": str(result)}


async def _kb_context(query: str, mode: str, workspace: Optional[str], top_k: Optional[int]) -> Dict[str, Any]:
    body: Dict[str, Any] = {"query": query, "mode": mode, "only_need_context": True}
    if top_k is not None:
        body["top_k"] = top_k
    result = await _client().post("/query", body, workspace=workspace)
    return result if isinstance(result, dict) else {"response": str(result)}


async def _kb_query_data(query: str, mode: str, workspace: Optional[str], top_k: Optional[int]) -> Dict[str, Any]:
    body: Dict[str, Any] = {"query": query, "mode": mode}
    if top_k is not None:
        body["top_k"] = top_k
    result = await _client().post("/query/data", body, workspace=workspace)
    return result if isinstance(result, dict) else {"data": result}


async def _kb_graph_search(q: str, limit: int, workspace: Optional[str]) -> Any:
    return await _client().get("/graph/label/search", params={"q": q, "limit": min(max(limit, 1), 100)}, workspace=workspace)


async def _kb_graph_get(label: str, max_depth: int, workspace: Optional[str]) -> Any:
    return await _client().get("/graphs", params={"label": label, "max_depth": min(max(max_depth, 1), 3)}, workspace=workspace)


async def _kb_graph_labels(workspace: Optional[str]) -> Any:
    return await _client().get("/graph/label/list", workspace=workspace)


async def _kb_document_status(workspace: Optional[str]) -> Dict[str, Any]:
    pipeline = await _client().get("/documents/pipeline_status", workspace=workspace)
    counts = await _client().get("/documents/status_counts", workspace=workspace)
    return {"pipeline": pipeline, "status_counts": counts}


async def _kb_health() -> Dict[str, Any]:
    health = await _client().get("/health")
    out: Dict[str, Any] = {"healthy": True, "base_url": _CONFIG.base_url if _CONFIG else ""}
    if isinstance(health, dict):
        out.update({
            "auth_mode": health.get("auth_mode"),
            "core_version": health.get("core_version"),
            "api_version": health.get("api_version"),
            "pipeline_busy": health.get("pipeline_busy"),
        })
    try:
        ws = await _client().get("/workspaces")
        if isinstance(ws, list):
            out["workspaces"] = [w.get("name") for w in ws]
    except Exception as e:  # noqa: BLE001 - 健康检查不因 workspaces 失败而失败
        out["workspaces_error"] = str(e)[:200]
    if _CONFIG:
        out["default_workspace"] = _CONFIG.workspace or "(默认库)"
        out["workspace_header"] = _CONFIG.workspace_header
    return out


# ===================================================================== MCP 工具薄封装

mcp = FastMCP(
    name="lightrag-kb",
    instructions=(
        "LightRAG 知识库查询服务。kb_query 取带引用的完整回答；kb_context 只取原文上下文（快）；"
        "kb_query_data 取结构化实体/关系/文本块；kb_graph_* 探索知识图谱；kb_health 做接入自检。"
    ),
)


@mcp.tool
async def kb_query(
    query: str,
    mode: str = "hybrid",
    workspace: Optional[str] = None,
    include_references: bool = True,
    top_k: Optional[int] = None,
    chunk_top_k: Optional[int] = None,
    enable_rerank: Optional[bool] = None,
) -> Dict[str, Any]:
    """完整 RAG 问答：LLM 基于知识库生成答案（含引用来源）。

    Args:
        query: 自然语言问题，越具体越好，中文即可
        mode: 检索模式 hybrid(默认)/mix/local/global/naive/bypass
        workspace: 工作区覆盖（不传用服务默认）
        include_references: 返回引用列表
        top_k / chunk_top_k / enable_rerank: 可选的高级检索参数

    Returns: answer(答案文本), references, llm_generated, response_time, error(失败时)
    """
    if mode not in VALID_MODES:
        return {"error": f"mode 必须为 {VALID_MODES} 之一"}
    try:
        r = await _kb_query(query, mode, workspace, include_references, top_k, chunk_top_k, enable_rerank)
        return {
            "answer": r.get("response", ""),
            "references": r.get("references") or [],
            "llm_generated": r.get("llm_generated"),
            "response_time": r.get("response_time"),
        }
    except RAGAPIError as e:
        return {"error": str(e), "status": e.status_code}
    except Exception as e:  # noqa: BLE001
        logger.exception("kb_query failed")
        return {"error": f"{type(e).__name__}: {e}"}


@mcp.tool
async def kb_context(
    query: str,
    mode: str = "naive",
    workspace: Optional[str] = None,
    top_k: Optional[int] = None,
) -> Dict[str, Any]:
    """只检索原文上下文（不经 LLM 生成），速度快，适合取原始片段/自行归纳。

    Args:
        query: 检索文本
        mode: naive(默认,纯向量最快)/hybrid/mix/local/global
        workspace: 工作区覆盖
        top_k: 条数（默认服务端决定）
    """
    if mode not in VALID_MODES or mode == "bypass":
        return {"error": "kb_context 不支持 bypass"}
    try:
        r = await _kb_context(query, mode, workspace, top_k)
        return {"context": r.get("response", "")}
    except RAGAPIError as e:
        return {"error": str(e), "status": e.status_code}
    except Exception as e:  # noqa: BLE001
        logger.exception("kb_context failed")
        return {"error": f"{type(e).__name__}: {e}"}


@mcp.tool
async def kb_query_data(
    query: str,
    mode: str = "mix",
    workspace: Optional[str] = None,
    top_k: Optional[int] = None,
) -> Dict[str, Any]:
    """结构化检索：返回实体、关系、文本块等原始结构化数据（/query/data）。

    适合要做程序化后处理（如评测、证据提取）的场景。
    """
    if mode not in VALID_MODES or mode == "bypass":
        return {"error": "kb_query_data 不支持 bypass"}
    try:
        return await _kb_query_data(query, mode, workspace, top_k)
    except RAGAPIError as e:
        return {"error": str(e), "status": e.status_code}
    except Exception as e:  # noqa: BLE001
        logger.exception("kb_query_data failed")
        return {"error": f"{type(e).__name__}: {e}"}


@mcp.tool
async def kb_graph_search(q: str, limit: int = 30, workspace: Optional[str] = None) -> Any:
    """知识图谱实体模糊搜索：按关键词找实体标签（模块/接口/概念名）。"""
    try:
        return await _kb_graph_search(q, limit, workspace)
    except RAGAPIError as e:
        return {"error": str(e), "status": e.status_code}
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


@mcp.tool
async def kb_graph_get(label: str, max_depth: int = 2, workspace: Optional[str] = None) -> Any:
    """获取指定实体（精确名）周围的子图：节点和边，探索上下游关系。"""
    try:
        return await _kb_graph_get(label, max_depth, workspace)
    except RAGAPIError as e:
        return {"error": str(e), "status": e.status_code}
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


@mcp.tool
async def kb_graph_labels(workspace: Optional[str] = None) -> Any:
    """列出知识图谱中的所有实体标签，了解图谱整体结构。"""
    try:
        return await _kb_graph_labels(workspace)
    except RAGAPIError as e:
        return {"error": str(e), "status": e.status_code}
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


@mcp.tool
async def kb_document_status(workspace: Optional[str] = None) -> Dict[str, Any]:
    """文档处理状态：管线忙闲 + 各状态文档计数（监控入库进度）。"""
    try:
        return await _kb_document_status(workspace)
    except RAGAPIError as e:
        return {"error": str(e), "status": e.status_code}
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


@mcp.tool
async def kb_health() -> Dict[str, Any]:
    """健康检查：服务可达性、版本、忙闲、可用工作区列表、当前默认工作区。"""
    try:
        return await _kb_health()
    except Exception as e:  # noqa: BLE001
        hint = "（检查 LightRAG 是否启动、--base-url 是否正确）"
        return {"healthy": False, "error": f"{type(e).__name__}: {e} {hint}"}


# ===================================================================== 入口

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="LightRAG 知识库 MCP Server（单文件版）")
    p.add_argument("--base-url", help=f"LightRAG 地址 (env LIGHTRAG_BASE_URL, 默认 {DEFAULT_BASE_URL})")
    p.add_argument("--api-key", help="API Key（与用户名密码二选一）(env LIGHTRAG_API_KEY)")
    p.add_argument("--username", help="登录用户名 (env LIGHTRAG_USERNAME)")
    p.add_argument("--password", help="登录密码 (env LIGHTRAG_PASSWORD)")
    p.add_argument("--workspace", help="默认工作区 (env LIGHTRAG_WORKSPACE；空串=默认库)")
    p.add_argument("--workspace-header", help=f"工作区请求头名 (默认 {DEFAULT_WORKSPACE_HEADER}，其他变体如 X-Space-Id)")
    p.add_argument("--timeout", type=float, help=f"请求超时秒 (默认 {DEFAULT_TIMEOUT})")
    p.add_argument("--transport", choices=["stdio", "sse", "streamable-http"], default="stdio", help="MCP 传输方式 (默认 stdio)")
    p.add_argument("--host", default="127.0.0.1", help="SSE/HTTP 监听地址 (默认 127.0.0.1)")
    p.add_argument("--port", type=int, default=8008, help="SSE/HTTP 端口 (默认 8008)")
    return p.parse_args()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        stream=sys.stderr,  # stdio 模式下日志必须走 stderr
    )
    load_dotenv()           # 当前目录 .env（若存在）
    args = parse_args()
    cfg = ServerConfig(args)
    set_config(cfg)

    logger.info("LightRAG MCP Server → %s | 认证: %s | 工作区: %s (header=%s) | transport=%s",
                cfg.base_url, cfg.describe_auth(), cfg.workspace or "(默认库)",
                cfg.workspace_header, cfg.transport)

    if cfg.transport == "stdio":
        mcp.run()
    elif cfg.transport == "sse":
        mcp.run(transport="sse", host=cfg.host, port=cfg.port)
    else:
        mcp.run(transport="streamable-http", host=cfg.host, port=cfg.port)


if __name__ == "__main__":
    main()
