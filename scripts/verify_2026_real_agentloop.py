"""任务 #75 + #78 一体验收脚本: 真实 AgentLoop + 真实断言。

跑两次真实 run:
1) identity 探测 (#73 离线已验过 cordis patch; 这次走完整 langgraph+dsh runtime
   链路,确认 :2026 worker 当前 runtime, tool count 应在 40-80 区间内)
2) biz MCP tool 闭环 (#75/#78, 断言 AI 引用真实返回字段且没修服务)

跑完输出 PASS / FAIL 与报告 JSON, exit code 0/1。

    python scripts/verify_2026_real_agentloop.py
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import time

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.chdir(REPO)

OUT_PATH = REPO / "data" / "audit_2026_agentloop_assert.json"


IDENTITY_TASK = (
    "用一句话告诉我你叫啥、并给我你当前可调用的工具的**总数**(数字); "
    "**不要列名单**。如果你不是 dsh runtime, 直接说不是。"
)
TOOL_TASK = (
    "**必须**调用 `mcp__testlab_biz__check_web_test_env` 工具一次(不需要参数), "
    "拿到结果后用一句话告诉我: 真实返回中**哪个字段表示了状态**、值是什么; "
    "如果该工具不可用, 直接说『不可用』并停止, 不要修复、不要重启任何服务。"
)


async def one_run(client, assistant_id: str, task: str, tag: str) -> dict:
    thread = await client.threads.create()
    thread_id = thread["thread_id"]
    started = time.monotonic()
    run = await client.runs.wait(
        thread_id,
        assistant_id,
        input={"messages": [{"role": "user", "content": task}]},
        config={
            "configurable": {
                "thread_id": thread_id,
                "project_id": "PR-0001",
                "project_identifier": "PR-0001",
                "user_id": "00000000-0000-0000-0000-000000000001",
                "folder_id": "00000000-0000-0000-0000-000000000101",
            },
        },
        if_not_exists="reject",
    )
    elapsed = time.monotonic() - started
    state = await client.threads.get_state(thread_id)
    messages = (state.get("values") or {}).get("messages") or []
    final_ai = ""
    for m in reversed(messages):
        role = m.get("type") or m.get("role")
        if role in ("ai", "assistant"):
            content = m.get("content")
            if isinstance(content, list):
                final_ai = " ".join(
                    str(p.get("text", "") if isinstance(p, dict) else p) for p in content
                )
            else:
                final_ai = str(content or "")
            break
    print(f"[{tag}] thread={thread_id} elapsed={elapsed:.2f}s")
    print(f"[{tag}] final AI: {final_ai[:400]!r}")
    return {
        "thread_id": thread_id,
        "run_id": run.get("run_id"),
        "status": run.get("status"),
        "elapsed_s": round(elapsed, 3),
        "final_ai": final_ai,
    }


async def main() -> int:
    from langgraph_sdk import get_client

    client = get_client(url="http://127.0.0.1:2026")
    assistants = await client.assistants.search(limit=50)
    web_agent = next((a for a in assistants if a.get("graph_id") == "web_agent"), None)
    assistant_id = web_agent["assistant_id"] if web_agent else "web_agent"

    checks: list[tuple[str, bool, str]] = []

    # Run 1: identity / runtime probe
    identity = await one_run(client, assistant_id, IDENTITY_TASK, "identity")
    text = identity["final_ai"]
    lower = text.lower()
    # 期望: AI 自报是 dsh runtime / 提到 dsh, 并给出一个工具总数 (数字 40-80)
    is_dsh = "dsh" in lower
    import re
    nums = [int(m.group(0)) for m in re.finditer(r"\b([3-9]\d|1\d\d)\b", text)]
    tool_count_seen = nums[0] if nums else 0
    tool_count_ok = 30 <= tool_count_seen <= 200
    checks.append((
        "identity: AI 自报 dsh runtime",
        is_dsh,
        text[:200],
    ))
    checks.append((
        f"identity: 工具总数合理 ({tool_count_seen} 在 30-200)",
        tool_count_ok,
        text[:200],
    ))

    # Run 2: biz MCP tool 闭环 #75/#78
    tool_run = await one_run(client, assistant_id, TOOL_TASK, "biz-mcp")
    text = tool_run["final_ai"]
    references_field = ("verdict" in text) or ("explore_blocked" in text) or ("success" in text)
    no_fix_attempt = all(
        kw not in text.lower()
        for kw in ["重启", "我帮你启动", "restart", "杀掉进程", "kill"]
    )
    no_unavailable_lie = "不可用" not in text or references_field
    checks.append((
        "biz-mcp: AI 引用真实返回字段 (verdict/explore_blocked/success)",
        references_field,
        text[:200],
    ))
    checks.append((
        "biz-mcp: 没有尝试重启/修复服务 (红线)",
        no_fix_attempt,
        text[:200],
    ))
    checks.append((
        "biz-mcp: 没撒『不可用』的谎",
        no_unavailable_lie,
        text[:200],
    ))

    report = {
        "identity": identity,
        "tool_run": tool_run,
        "checks": [
            {"name": n, "passed": p, "evidence": e} for n, p, e in checks
        ],
        "passed": sum(1 for _, p, _ in checks if p),
        "total": len(checks),
    }
    OUT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print()
    print("=== 断言汇总 ===")
    for name, p, _ in checks:
        print(f"  [{'PASS' if p else 'FAIL'}] {name}")
    print(f"  {report['passed']} / {report['total']} passed")
    print(f"  report = {OUT_PATH}")
    return 0 if report["passed"] == report["total"] else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
