"""任务 #75 / #78 真实验收: 向 :2026 已运行的 web_agent graph 提交一次
真实 thread + run,记录:

- run status / error / elapsed
- 输出消息列表 (前 200 char / 条)
- 用到的 tool 名单
- 是否走了 dsh runtime (从 metadata / runtime hints 探)
- 真实 spawn 出的 dsh child PID (从最新 run 的 metadata 拿)

这不会重启 worker, 不会切 env, 仅向现有 :2026 提交一个一次性 run。

跑法:
    python scripts/run_simple_2026_test.py

要求: 项目 .venv, 已起 :2026(langgraph 8912 或更新), PG 库可写。
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import os
os.chdir(REPO)

TASK_IDENTITY = (
    "用一句话告诉我你叫啥、并给我你当前可调用的工具的**总数**(数字); "
    "**不要列名单**。如果你不是 dsh runtime, 直接说不是。"
)

# 强制一次真实 tool call: 让模型必须用 navigate 打开 example.com 并回报页面 title;
# 这个 playwright_mcp 是 web_agent 配置里 enable_playwright_mcp=True 默认就挂载的;
# 8931 健康时可正常 serve; 不打开就停报「无法继续」即可 — 我们关心的是 tool pipeline 真走通,
# 而非业务结果本身。
TASK = (
    "**必须**调用 `mcp__testlab_biz__check_web_test_env` 工具一次(不需要参数), "
    "拿到结果后用一句话告诉我**这个工具真实返回的 status 或 ok 字段是什么**; "
    "不要做修复、不要重启任何服务,不要调别的工具。"
)
OUT_JSON = REPO / "data" / "audit_2026_run_web_agent.json"


async def main() -> int:
    from langgraph_sdk import get_client

    client = get_client(url="http://127.0.0.1:2026")

    # 找一个已注册的 web_agent assistant; 没有就让 server 用 graph_id 直接当 assistant_id
    assistants = await client.assistants.search(limit=50)
    web_agent = next((a for a in assistants if a.get("graph_id") == "web_agent"), None)
    assistant_id = (
        web_agent["assistant_id"] if web_agent else "web_agent"
    )
    print(f"[run] assistant_id = {assistant_id} (graph_id=web_agent)")

    # 起 thread
    thread = await client.threads.create()
    thread_id = thread["thread_id"]
    print(f"[run] thread_id    = {thread_id}")

    # 起 run (block until done)
    started = time.monotonic()
    run = await client.runs.wait(
        thread_id,
        assistant_id,
        input={
            "messages": [
                {"role": "user", "content": TASK},
            ],
        },
        config={
            "configurable": {
                "thread_id": thread_id,
                # 仅 memory/context, dsh_assets 才知道这些字段
                "project_id": "PR-0001",
                "project_identifier": "PR-0001",
                "user_id": "00000000-0000-0000-0000-000000000001",
                "folder_id": "00000000-0000-0000-0000-000000000101",
            },
        },
        if_not_exists="reject",
    )
    elapsed = time.monotonic() - started
    status = run.get("status")
    print(f"[run] status       = {status}  elapsed={elapsed:.2f}s")

    # 拉最终 thread state 拿到 messages
    state = await client.threads.get_state(thread_id)
    values = state.get("values") or {}
    messages = values.get("messages") or []

    tools_used: list[str] = []
    previews: list[dict[str, str]] = []
    for msg in messages:
        role = msg.get("type") or msg.get("role") or "?"
        content = msg.get("content")
        if isinstance(content, list):
            text = " ".join(str(p.get("text", "") if isinstance(p, dict) else p) for p in content)
        else:
            text = str(content or "")
        previews.append({"role": role, "preview": text[:240]})
        # tool calls / tool results
        for tc in msg.get("tool_calls") or []:
            name = tc.get("name") if isinstance(tc, dict) else getattr(tc, "name", None)
            if name:
                tools_used.append(str(name))
        if role == "tool":
            name = msg.get("name")
            if name:
                tools_used.append(str(name))

    report = {
        "thread_id": thread_id,
        "run_id": run.get("run_id"),
        "assistant_id": assistant_id,
        "status": status,
        "elapsed_s": round(elapsed, 3),
        "task": TASK,
        "messages": previews,
        "tools_used": tools_used,
        "run_metadata": run.get("metadata") or {},
        "run_kwargs": run.get("kwargs") or {},
    }
    OUT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[run] tools_used   = {sorted(set(tools_used)) or '[]'}")
    print(f"[run] saved        = {OUT_JSON}")
    final_text = (previews[-1]["preview"] if previews else "").strip()
    print(f"[run] final AI     = {final_text[:400]!r}")
    return 0 if status == "success" else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
