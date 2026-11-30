#!/usr/bin/env python3
"""直接驱动 DeepTutor web_agent 跑一段任务 (A/B 对照实验 Drive)。

走 langgraph SDK :2026, graph_name='web_agent', 与 Task A/B/C 配对使用。

用法:
    .venv/Scripts/python.exe scripts/drive_web_agent.py \\
        --task "请用 mcp__playwright__browser_navigate 打开 example.com..." \\
        --out data/dsh_profile_web_agent/ab_experiment/A-lgr/

输出:
    <out>/prompt.txt     任务原文
    <out>/transcript.txt 全 reasoning + tool_call + 最终答复(+ model 名/key 等 metadata)
    <out>/metrics.json   工具调用次数 / token / 时长 / mcp 调用次数 / reasoning 段数
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

# 不让 .env/HTTP_PROXY 影响 127.0.0.1 直连
for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy", "NO_PROXY", "no_proxy"):
    os.environ.pop(k, None)

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from langgraph_sdk import get_client  # noqa: E402


def flatten_content(content) -> str:
    """langgraph message.content 可能是 str 或 [{type:..,text:..}] 数组, 摊平成 str"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        for chunk in content:
            if isinstance(chunk, dict) and chunk.get("type") == "text":
                return chunk.get("text", "")
        return json.dumps(content, ensure_ascii=False)
    return str(content)


async def drive(task: str, out_dir: Path, base_url: str = "http://127.0.0.1:2026", project: str | None = None) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "prompt.txt").write_text(task, encoding="utf-8")
    transcript_lines = []
    tool_calls = []
    reasoning_segments = []
    final_message = ""
    token_usage = {}
    t0 = time.monotonic()

    client = get_client(url=base_url)
    transcript_lines.append(f"# task: {task}")
    transcript_lines.append("")

    # 1) 起 thread
    thread = await client.threads.create()
    thread_id = thread["thread_id"]
    configurable = {
        "thread_id": thread_id,
        "model_name": None,
        "user_id": "00000000-0000-0000-0000-000000000001",
    }
    if project:
        from sqlalchemy import select
        from deeptutor.testlab_backend.config.database import async_session_factory
        from deeptutor.testlab_backend.models.project import Project

        async with async_session_factory() as db:
            project_row = (await db.execute(
                select(Project).where(Project.identifier == project)
            )).scalar_one_or_none()
        if project_row is None:
            raise ValueError(f"testlab 项目不存在: {project}")
        configurable.update({
            "project_identifier": project,
            "project_id": str(project_row.id),
            "enable_rag": True,
        })
    transcript_lines.append(f"# thread_id: {thread_id}")

    # 2) 流式起 web_agent
    transcript_lines.append("# stream begin")
    transcript_lines.append("")
    try:
        async for event in client.runs.stream(
            thread_id,
            "web_agent",
            input={"messages": [{"role": "user", "content": task}]},
            stream_mode=["messages", "events"],
            config={
                "configurable": configurable,
                "recursion_limit": 400,
            },
        ):
            et = getattr(event, "event", "")
            data = getattr(event, "data", None)
            # messages 流: data 是 [msg_chunk, metadata]
            if et.startswith("messages") and isinstance(data, (list, tuple)) and len(data) >= 1:
                msg = data[0]
                if isinstance(msg, dict):
                    mtype = msg.get("type", "")
                    if "AIMessageChunk" in mtype or mtype == "ai":
                        text = flatten_content(msg.get("content", ""))
                        if text.strip():
                            transcript_lines.append(f"[AI] {text}")
                            final_message = text
                        # tool_calls / tool_call_chunks
                        for tc in msg.get("tool_calls") or []:
                            if isinstance(tc, dict):
                                tool_calls.append({"name": tc.get("name"), "args": tc.get("args")})
                                transcript_lines.append(f"[TOOL_CALL] {tc.get('name')} args={json.dumps(tc.get('args'), ensure_ascii=False)}")
                        # tool_call_chunks (增量)
                        for tcc in msg.get("tool_call_chunks") or []:
                            if isinstance(tcc, dict) and tcc.get("name"):
                                tool_calls.append({"name": tcc.get("name"), "args_partial": tcc.get("args")})
                                transcript_lines.append(f"[TOOL_CHUNK] {tcc.get('name')}")
                        usage = msg.get("usage_metadata")
                        if usage and isinstance(usage, dict):
                            for k, v in usage.items():
                                if isinstance(v, (int, float)):
                                    token_usage[k] = max(token_usage.get(k, 0), v)  # 取末次(cumulative)
                                else:
                                    token_usage[k] = v
                        # reasoning_content(若模型支持)
                        rc = (msg.get("additional_kwargs") or {}).get("reasoning_content")
                        if rc:
                            reasoning_segments.append(rc)
                            transcript_lines.append(f"[REASONING] {rc[:300]}")
                    elif "ToolMessage" in mtype or mtype == "tool":
                        content = flatten_content(msg.get("content", ""))[:500]
                        transcript_lines.append(f"[TOOL_RESULT] {content}")
            elif et == "events" and isinstance(data, dict):
                # events 流: on_chat_model_end / on_tool_end 等, 抠 value
                ev_name = data.get("event", "")
                if ev_name == "on_chat_model_end":
                    output = data.get("data", {}).get("output")
                    if isinstance(output, dict):
                        usage = output.get("usage_metadata")
                        if usage and isinstance(usage, dict):
                            for k, v in usage.items():
                                if isinstance(v, (int, float)):
                                    token_usage[k] = max(token_usage.get(k, 0), v)
                                else:
                                    token_usage[k] = v
                        # tool_calls (final, 非 stream)
                        for tc in output.get("tool_calls") or []:
                            if isinstance(tc, dict):
                                tool_calls.append({"name": tc.get("name"), "args": tc.get("args")})
                elif ev_name == "on_tool_start":
                    tool_name = data.get("name", "")
                    tool_input = data.get("data", {}).get("input")
                    transcript_lines.append(f"[TOOL_START] {tool_name} input={json.dumps(tool_input, ensure_ascii=False)[:200]}")
                elif ev_name == "on_tool_end":
                    tool_name = data.get("name", "")
                    transcript_lines.append(f"[TOOL_END] {tool_name}")
                else:
                    # 不记 (避免爆炸)
                    pass
    except Exception as exc:  # noqa: BLE001
        transcript_lines.append(f"[ERROR] {type(exc).__name__}: {exc}")

    duration = time.monotonic() - t0
    transcript_lines.append("")
    transcript_lines.append("# stream end")

    # 3) 写 transcript
    (out_dir / "transcript.txt").write_text("\n".join(transcript_lines), encoding="utf-8")

    metrics = {
        "duration_s": round(duration, 2),
        "tool_call_count": len(tool_calls),
        "tool_calls_by_name": {},
        "token_usage": token_usage,
        "reasoning_segments": len(reasoning_segments),
        "final_message": final_message[:500],
        "thread_id": thread_id,
    }
    # 去重: streaming 里同一个 tool_call 会被 chunk 多次累加 (同 name + args 重复)
    seen_calls = set()
    unique_tool_calls = []
    for tc in tool_calls:
        args_repr = json.dumps(tc.get("args") or tc.get("args_partial") or {}, sort_keys=True, ensure_ascii=False)
        key = (tc.get("name"), args_repr)
        if key not in seen_calls:
            seen_calls.add(key)
            unique_tool_calls.append(tc)
    metrics["tool_call_count"] = len(unique_tool_calls)
    for tc in unique_tool_calls:
        name = tc.get("name") or "unknown"
        metrics["tool_calls_by_name"][name] = metrics["tool_calls_by_name"].get(name, 0) + 1
    (out_dir / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    return metrics


def main() -> int:
    parser = argparse.ArgumentParser(description="drive web_agent one task")
    parser.add_argument("--task", required=True, help="任务原文")
    parser.add_argument("--out", required=True, help="输出目录")
    parser.add_argument("--base-url", default="http://127.0.0.1:2026", help="langgraph API base URL")
    parser.add_argument("--project", help="testlab project identifier, e.g. PR-1")
    args = parser.parse_args()

    out_dir = Path(args.out)
    asyncio.run(drive(args.task, out_dir, base_url=args.base_url, project=args.project))
    return 0


if __name__ == "__main__":
    sys.exit(main())
