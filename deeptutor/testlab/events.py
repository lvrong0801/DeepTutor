"""把远端 LangGraph 事件流翻译成 DeepTutor 的 StreamEvent。

LangGraph ``stream_mode=["messages", "updates"]`` 下：

- ``messages`` 事件：``(chunk, metadata)`` 二元组，``chunk`` 是序列化的
  LangChain message dict（含 ``type``/``content``/``tool_calls`` 等字段）。
- ``updates`` 事件：``{node_name: node_output}``，输出里常含 ``messages`` 列表，
  可据此恢复工具调用与工具结果，弥补 ``messages`` 模式只看模型 token 的盲区。
- ``error`` / ``end`` / ``metadata``：运行终态信号。
"""

from __future__ import annotations

from typing import Any

from deeptutor.runtime.stream_bus import StreamBus


def _content_text(content: Any) -> str:
    """从 LangChain 消息 content 中提取纯文本（兼容字符串与 blocks 列表）。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    return ""


def _reasoning_text(content: Any) -> str:
    """提取 reasoning/thinking blocks 的文本。"""
    if not isinstance(content, list):
        return ""
    parts = []
    for block in content:
        if isinstance(block, dict) and block.get("type") in {
            "reasoning",
            "thinking",
        }:
            for key in ("thinking", "reasoning", "text"):
                text = block.get(key)
                if isinstance(text, str) and text:
                    parts.append(text)
    return "".join(parts)


class LangGraphStreamTranslator:
    """把 LangGraph SSE 事件流实时写入 DeepTutor StreamBus。"""

    def __init__(self, stream: StreamBus, *, source: str, stage: str) -> None:
        self._stream = stream
        self._source = source
        self._stage = stage
        # 收敛后的助手最终文本（messages 模式里 AI 文本 chunk 的可拼接序列）
        self._assistant_parts: list[str] = []
        # 服务端 messages/partial 下发的是「累积快照」而非增量 token
        # （langgraph_api 0.5.x + 非流式网关的实案行为：2026-11-04 实机核对）。
        # 按消息 id 记住已发文本，只把「新增后缀」作为 delta 向下游转发。
        self._text_by_chunk_id: dict[str, str] = {}
        self._thinking_by_chunk_id: dict[str, str] = {}
        # 已转发过的工具消息 id，避免 updates 帧重复上报
        self._seen_tool_messages: set[str] = set()
        self._seen_tool_calls: set[str] = set()

    @staticmethod
    def _delta(store: dict[str, str], chunk_id: str, total: str) -> str:
        """从累积快照中提取增量；普通增量流（total 非前缀关系升级）退化等价。"""
        prev = store.get(chunk_id, "")
        if not total:
            return ""
        if total.startswith(prev):
            delta = total[len(prev) :]
            store[chunk_id] = total
            return delta
        # 新消息或乱序帧：直接采用全量，并为后续累积重新锚定
        store[chunk_id] = total
        return "" if total == prev else total

    @property
    def assistant_text(self) -> str:
        return "".join(self._assistant_parts).strip()

    async def handle(self, event: str, data: Any) -> None:
        # 真机下发的消息帧带后缀（messages/partial 逐 token、messages/complete
        # 整段、messages/metadata 元信息）。只消费逐 token 帧，complete 会造成
        # 内容重复，metadata 非消息二元组。
        if event in {"messages", "messages/partial"}:
            await self._handle_messages_event(data)
        elif event == "updates":
            await self._handle_updates_event(data)
        elif event == "error":
            message = data.get("error", str(data)) if isinstance(data, dict) else str(data)
            await self._stream.error(
                f"远程 agent 运行出错: {message}",
                source=self._source,
                stage=self._stage,
                metadata={"code": "remote_graph_error", "retryable": True},
            )
        # metadata / end / values 等帧当前不产生可见事件

    async def _handle_messages_event(self, data: Any) -> None:
        meta: dict[str, Any] = {}
        if isinstance(data, dict):
            chunk = data
        elif isinstance(data, list) and data and isinstance(data[0], dict):
            # 版本兼容：图内子图可能是 (chunk, metadata) 二元组；langgraph_api
            # 0.5.x 的 messages/partial 是单元素列表 [chunk]，无 metadata。
            chunk = data[0]
            if len(data) > 1 and isinstance(data[1], dict):
                meta = data[1]
        else:
            return
        msg_type = chunk.get("type", "")

        if msg_type in {"ai", "AIMessageChunk"}:
            # 工具调用 chunk：首次出现时上报 tool_call 事件
            for call in chunk.get("tool_calls") or []:
                call_id = str(call.get("id") or "")
                if call_id and call_id not in self._seen_tool_calls:
                    self._seen_tool_calls.add(call_id)
                    await self._stream.tool_call(
                        str(call.get("name") or "unknown_tool"),
                        call.get("args") if isinstance(call.get("args"), dict) else {},
                        source=self._source,
                        stage=self._stage,
                        metadata={"remote_node": str(meta.get("langgraph_node", ""))},
                    )
            chunk_id = str(chunk.get("id") or "")
            thinking = _reasoning_text(chunk.get("content"))
            if not thinking:
                # kimi/GLM 系模型的思维链通常放在 additional_kwargs.reasoning_content
                extra = chunk.get("additional_kwargs")
                if isinstance(extra, dict):
                    thinking = str(
                        extra.get("reasoning_content") or extra.get("thinking") or ""
                    )
            thinking_delta = self._delta(self._thinking_by_chunk_id, chunk_id, thinking)
            if thinking_delta:
                await self._stream.thinking(
                    thinking_delta, source=self._source, stage=self._stage
                )
            text = _content_text(chunk.get("content"))
            text_delta = self._delta(self._text_by_chunk_id, chunk_id, text)
            if text_delta:
                self._assistant_parts.append(text_delta)
                await self._stream.content(
                    text_delta, source=self._source, stage=self._stage
                )
        elif msg_type in {"tool", "ToolMessage"}:
            await self._emit_tool_message(chunk)

    async def _handle_updates_event(self, data: Any) -> None:
        if not isinstance(data, dict):
            return
        for node, output in data.items():
            if not isinstance(output, dict):
                continue
            messages = output.get("messages")
            if not isinstance(messages, list):
                continue
            for message in messages:
                if not isinstance(message, dict):
                    continue
                if message.get("type") == "tool":
                    await self._emit_tool_message(message, node=str(node))
                elif message.get("type") == "ai":
                    for call in message.get("tool_calls") or []:
                        call_id = str(call.get("id") or "")
                        if call_id and call_id not in self._seen_tool_calls:
                            self._seen_tool_calls.add(call_id)
                            await self._stream.tool_call(
                                str(call.get("name") or "unknown_tool"),
                                call.get("args") if isinstance(call.get("args"), dict) else {},
                                source=self._source,
                                stage=self._stage,
                                metadata={"remote_node": str(node)},
                            )

    async def _emit_tool_message(self, message: dict[str, Any], node: str = "") -> None:
        msg_id = str(message.get("id") or "")
        if msg_id and msg_id in self._seen_tool_messages:
            return
        if msg_id:
            self._seen_tool_messages.add(msg_id)
        content = _content_text(message.get("content"))
        if len(content) > 500:
            content = content[:500].rstrip() + " …"
        await self._stream.tool_result(
            str(message.get("name") or "tool"),
            content,
            source=self._source,
            stage=self._stage,
            metadata={"remote_node": node, "remote_status": message.get("status", "")},
        )


__all__ = ["LangGraphStreamTranslator"]
