"""LangGraph Server 的轻量异步客户端（httpx，无 langgraph-sdk 依赖）。

面向 ai-automatic-test-platform 的 LangGraph API Server
（``start_server_postgres.py`` 启动的 ``langgraph_api.server:app``）。
只实现 testlab 需要的子集：建 thread、流式跑 run。

SSE 协议：服务端按 ``event: <stream_mode>`` / ``data: <json>`` 逐桢下发；
``stream_mode=["messages", "updates"]`` 时事件帧即同名模式。
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, AsyncIterator

import httpx

logger = logging.getLogger(__name__)


class LangGraphServerError(RuntimeError):
    """LangGraph Server 不可达或返回错误。"""


class LangGraphClient:
    """对接远程 LangGraph API Server 的最小客户端。"""

    def __init__(
        self,
        base_url: str,
        *,
        connect_timeout: float = 10.0,
        request_timeout: float = 600.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._request_timeout = request_timeout
        # trust_env=False：本机/内网调用必须绕开系统代理——环境里的 HTTP(S)_PROXY
        # 会把 localhost 请求也转发给网关，SSE 流式请求会在代理侧被截断成 404/502。
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=httpx.Timeout(request_timeout, connect=connect_timeout),
            headers={"Accept": "text/event-stream"},
            trust_env=False,
        )

    async def __aenter__(self) -> "LangGraphClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def health(self) -> bool:
        """探测服务可用性（/ok 是 langgraph_api 内置健康端点）。"""
        try:
            response = await self._client.get("/ok")
            return response.status_code == 200
        except httpx.HTTPError:
            return False

    async def create_thread(self, metadata: dict[str, Any] | None = None) -> str:
        """创建 LangGraph thread，返回 thread_id。"""
        return (await self.create_thread_record(metadata)).get("thread_id", "")

    async def create_thread_record(
        self, metadata: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        body = {"metadata": metadata or {}}
        try:
            response = await self._client.post("/threads", json=body)
        except httpx.HTTPError as exc:
            raise LangGraphServerError(
                f"无法连接 LangGraph Server（{self._base_url}）: {exc}"
            ) from exc
        if response.status_code != 200:
            raise LangGraphServerError(
                f"创建 thread 失败 HTTP {response.status_code}: {response.text[:300]}"
            )
        return response.json()

    async def stream_run(
        self,
        thread_id: str,
        assistant_id: str,
        *,
        input_payload: dict[str, Any],
        context: dict[str, Any] | None = None,
        stream_mode: tuple[str, ...] = ("messages", "updates"),
        metadata: dict[str, Any] | None = None,
        configurable: dict[str, Any] | None = None,
        deadline_s: float | None = None,
    ) -> AsyncIterator[tuple[str, Any]]:
        """以 SSE 方式运行一次 graph，按 ``(event, data)`` 逐桢产出。

        参数语义与 langgraph POST ``/threads/{id}/runs/stream`` 一致：
        ``context`` 会被 langgraph 校验到图的 context_schema（例如
        ``TestCaseGeneratorContext``）。

        ``deadline_s`` 是整段运行的墙钟上限（缺省取 request_timeout）：
        超时（2026-11-04 实案：远程 agent 陷入 27 分钟工具重试死循环）时
        按 run_id 向服务端发起 interrupt 取消，避免远端继续烧 token。
        """
        body: dict[str, Any] = {
            "assistant_id": assistant_id,
            "input": input_payload,
            "stream_mode": list(stream_mode),
            "stream_subgraphs": True,
        }
        if context:
            body["context"] = context
        if metadata:
            body["metadata"] = metadata
        if configurable:
            # langgraph_api 0.5.23 禁止 run body 同时出现 config.configurable 与
            # context —— 模型下发键并入 context 附加字段与 metadata 传递，
            # 远端 RunModelOverrideMiddleware 按 三源回退链 消费。
            context_extra = dict(configurable)
            body["context"] = {**(body.get("context") or {}), **context_extra}
            if metadata:
                body["metadata"] = {**metadata, **configurable}

        deadline = deadline_s if deadline_s and deadline_s > 0 else self._request_timeout
        run_id: str | None = None
        try:
            async with asyncio.timeout(deadline):
                async with self._client.stream(
                    "POST", f"/threads/{thread_id}/runs/stream", json=body
                ) as response:
                    if response.status_code != 200:
                        text = (await response.aread()).decode("utf-8", "replace")
                        raise LangGraphServerError(
                            f"运行 {assistant_id} 失败 HTTP {response.status_code}: {text[:300]}"
                        )
                    event_name = "message"
                    async for line in response.aiter_lines():
                        if line.startswith("event:"):
                            event_name = line[len("event:") :].strip()
                        elif line.startswith("data:"):
                            raw = line[len("data:") :].strip()
                            if not raw:
                                continue
                            try:
                                data = json.loads(raw)
                            except ValueError:
                                data = raw
                            if event_name == "metadata" and isinstance(data, dict):
                                run_id = data.get("run_id") or run_id
                            yield event_name, data
        except TimeoutError as exc:
            cancelled = False
            if run_id:
                cancelled = await self.cancel_run(thread_id, run_id)
            logger.warning(
                "LangGraph run %s 超过 %ss 未完成；服务端 interrupt=%s", run_id, deadline, cancelled
            )
            raise LangGraphServerError(
                f"远程 run 超过 {deadline:.0f}s 未完成"
                + ("，已请求服务端中断该 run。" if run_id and cancelled else "")
                + "可能存在远程 agent 工具重试死循环，请检查该 agent 的工具环境与循环护栏。"
            ) from exc
        except httpx.HTTPError as exc:
            raise LangGraphServerError(
                f"LangGraph 流式运行中断（{self._base_url}）: {exc}"
            ) from exc

    async def cancel_run(self, thread_id: str, run_id: str) -> bool:
        """尽力取消远程 run（langgraph_api 0.5.x：DELETE run + action=interrupt）。"""
        try:
            response = await self._client.delete(
                f"/threads/{thread_id}/runs/{run_id}?action=interrupt"
            )
            return response.status_code in (200, 202, 204)
        except httpx.HTTPError:
            return False


__all__ = ["LangGraphClient", "LangGraphServerError"]
