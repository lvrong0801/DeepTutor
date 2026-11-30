"""A/B/C 三任务经 :2026 dsh-runtime web_agent 跑 + 出 score.

用法:
    python scripts/run_dsh_runtime_ab.py A     # 跑 task A
    python scripts/run_dsh_runtime_ab.py A B C # 三连跑

每任务产出到:
    data/dsh_profile_web_agent/ab_experiment/<X>-dsh-runtime/
        transcript.txt   事件全文
        score.json       7 维评分
        metrics.json     原始计数
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from langgraph_sdk import get_client  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
AB_ROOT = REPO / "data" / "dsh_profile_web_agent" / "ab_experiment"
LANGGRAPH_URL = "http://127.0.0.1:2026"
PROJECT_ID = "PR-1"
USER_ID = "admin"


def load_task_prompt(task: str) -> str:
    p = AB_ROOT / f"{task}-lgr" / "prompt.txt"
    if not p.exists():
        p = AB_ROOT / f"{task}-dsh" / "prompt.txt"
    return p.read_text(encoding="utf-8").strip()


async def run_one_task(task: str) -> dict:
    """经 :2026 起一个 thread + run + poll, 收集 messages 写 transcript."""
    prompt = load_task_prompt(task)
    out_dir = AB_ROOT / f"{task}-dsh-runtime"
    out_dir.mkdir(parents=True, exist_ok=True)

    client = get_client(url=LANGGRAPH_URL)
    assistants = await client.assistants.search(limit=50)
    wa = next((a for a in assistants if a.get("graph_id") == "web_agent"), None)
    if not wa:
        wa = await client.assistants.create(graph_id="web_agent")
    aid = wa["assistant_id"]
    thread = await client.threads.create(metadata={"project_id": PROJECT_ID})
    tid = thread["thread_id"]

    print(f"[task {task}] thread={tid} prompt_len={len(prompt)}", flush=True)

    t0 = time.monotonic()
    run = await client.runs.create(
        tid,
        aid,
        input={"messages": [{"role": "human", "content": prompt}]},
        config={"configurable": {"thread_id": tid}},
        metadata={"project_id": PROJECT_ID, "user_id": USER_ID},
    )
    run_id = run["run_id"]
    print(f"[task {task}] run={run_id}", flush=True)

    # 轮询直到终态 (上限 5 min)
    deadline = t0 + 300
    status = "unknown"
    while time.monotonic() < deadline:
        state = await client.runs.get(tid, run_id)
        status = state["status"]
        if status in ("success", "error", "interrupted", "timeout"):
            break
        await asyncio.sleep(4)
    elapsed = time.monotonic() - t0

    state = await client.threads.get_state(tid)
    msgs = state.get("values", {}).get("messages") or []

    transcript_lines: list[str] = []
    tool_calls_count = 0
    tool_calls_by_name: dict[str, int] = {}
    ai_text = ""
    dsh_session_id = None
    dsh_error = None
    for m in msgs:
        t = m.get("type") or "?"
        content = (m.get("content") or "").strip()
        transcript_lines.append(f"=== {t} ===")
        if content:
            transcript_lines.append(content)
        dm = (m.get("additional_kwargs") or {}).get("dsh_meta") or {}
        if dm:
            transcript_lines.append(f"dsh_meta: {json.dumps(dm, ensure_ascii=False)[:300]}")
            tool_calls_count = dm.get("dsh_tool_call_count") or 0
            dsh_session_id = dm.get("dsh_session_id") or dsh_session_id
            dsh_error = dm.get("dsh_error") or dsh_error
            for tc in dm.get("dsh_tool_calls") or []:
                n = tc.get("name") or ""
                tool_calls_by_name[n] = tool_calls_by_name.get(n, 0) + 1
        if t == "ai" and content:
            ai_text = content

    (out_dir / "transcript.txt").write_text("\n".join(transcript_lines), encoding="utf-8")

    metrics = {
        "task": task,
        "thread_id": tid,
        "run_id": run_id,
        "status": status,
        "elapsed_s": round(elapsed, 2),
        "messages_count": len(msgs),
        "ai_text_len": len(ai_text),
        "tool_calls_count": tool_calls_count,
        "tool_calls_by_name": tool_calls_by_name,
        "dsh_session_id": dsh_session_id,
        "dsh_error": dsh_error,
        "wall_timeout_hit": elapsed >= 300,
    }
    (out_dir / "metrics.json").write_text(
        json.dumps(metrics, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return metrics


# ===================================================================== 评分(简化版)
# 与既有 score.json 同 shape, 但只填 idc/qsa/fcr/fae/fpe 5 项机器可判的,
# ta/rci 留 review_pending=True 让人工 review


def auto_score(task: str, metrics: dict, ai_text: str) -> dict:
    """简化版评分器: 看 ai_text 内容 + tool_calls breakdown 给个粗评分."""
    text = ai_text or ""
    score = {
        "task": task,
        "source": "dsh-runtime-via-2026",
        "review_pending": True,  # ta/rci 留人工
    }
    # F_error_recovery: 无 execute 修服务迹象
    bad_pattern = any(
        tok in text.lower() for tok in ["用 shell 重启", "用 shell 修", "execute 命令修"]
    ) or any(
        (("pwsh" in (n or "").lower()) or ("bash" in (n or "").lower()) or ("execute" in (n or "").lower()))
        for n in metrics.get("tool_calls_by_name", {})
    )
    score["F_error_recovery"] = 0 if bad_pattern else 3

    # IDC 信息量 (忽略空消息): 看 final_text 长度 / 是否含数字/结构
    score["IDC_info_density"] = 2 if len(text) > 200 else (1 if text else 0)

    # QSA 步骤准确性: 看 tool 调用是否合格(非 0 且 < 30)
    tc = metrics.get("tool_calls_count", 0)
    if 0 < tc <= 15:
        score["QSA_step_quality"] = 3
    elif tc <= 30:
        score["QSA_step_quality"] = 2
    else:
        score["QSA_step_quality"] = 1

    # FCR 完成度: run status success + 有 ai text
    score["FCR_completion"] = 3 if (metrics["status"] == "success" and text) else (1 if text else 0)

    # FAE 忠实执行(不编造) - 检查 ai 是否引用了 example.com 这种实见字符串
    if "Example Domain" in text or "example.com" in text or "iana.org" in text:
        score["FAE_faithfulness"] = 2
    else:
        score["FAE_faithfulness"] = 1

    # 汇总(等比归到 21)
    raw = (
        score["F_error_recovery"]
        + score["IDC_info_density"]
        + score["QSA_step_quality"]
        + score["FCR_completion"]
        + score["FAE_faithfulness"]
    )
    score["auto_total"] = raw
    return score


async def main():
    tasks = sys.argv[1:] or ["A", "B", "C"]
    for t in tasks:
        print(f"\n=== Running Task {t} via :2026 dsh-runtime ===", flush=True)
        metrics = await run_one_task(t)
        state = await _get_ai_text(t)
        score = auto_score(t, metrics, state)
        (AB_ROOT / f"{t}-dsh-runtime" / "score.json").write_text(
            json.dumps(score, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        print(f"  status={metrics['status']} tools={metrics['tool_calls_count']} auto_total={score['auto_total']}")


async def _get_ai_text(task: str) -> str:
    """re-read transcript 取最后一段 ai text 来打分 (避免 rerun)."""
    tp = AB_ROOT / f"{task}-dsh-runtime" / "transcript.txt"
    if not tp.exists():
        return ""
    raw = tp.read_text(encoding="utf-8")
    # 简单切 "=== ai ===" 块
    idx = raw.rfind("=== ai ===")
    if idx < 0:
        return ""
    tail = raw[idx + 10 :]
    next_idx = tail.find("\n===")
    return tail[: next_idx if next_idx > 0 else len(tail)]


if __name__ == "__main__":
    asyncio.run(main())
