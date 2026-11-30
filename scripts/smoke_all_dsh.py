"""smoke_all_dsh — 离线逐 agent 冒烟 dsh runtime.

不重启 :2026, 直接在脚本里:
  factory = make_dsh_agent_for(slug)
  async with factory() as g:
      result = await g.ainvoke({"messages": [HumanMessage("简单任务")]}, config=...)

每个 agent 发一条简单 prompt,验证 dsh 能起来 + biz MCP 能调通 + 返回 text.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path

# sandbox env 兜底
os.environ.setdefault("TMPDIR", r"D:\A-lvrong\PythonProject\DeepTutor\data\svc_tmp")
os.environ.setdefault("TMP", os.environ["TMPDIR"])
os.environ.setdefault("TEMP", os.environ["TMPDIR"])

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from langchain_core.messages import HumanMessage  # noqa: E402

from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import (  # noqa: E402
    make_dsh_agent_for,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s | %(message)s")
logger = logging.getLogger("smoke_all_dsh")


TASKS = {
    "web_agent":                "用 1-2 句话告诉我:你这个 agent 是干什么的?不要调任何工具,直接回答.",
    "api_agent":                "用 1-2 句话告诉我:你这个 agent 是干什么的?不要调任何工具,直接回答.",
    "perf_agent":               "用 1-2 句话告诉我:你这个 agent 是干什么的?不要调任何工具,直接回答.",
    "security_agent":           "用 1-2 句话告诉我:你这个 agent 是干什么的?不要调任何工具,直接回答.",
    "android_agent":            "用 1-2 句话告诉我:你这个 agent 是干什么的?不要调任何工具,直接回答.",
    "testcase_generator_agent": "用 1-2 句话告诉我:你这个 agent 是干什么的?不要调任何工具,直接回答.",
    "scheduler_agent":          "用 1-2 句话告诉我:你这个 agent 是干什么的?不要调任何工具,直接回答.",
    "infra_agent":              "用 1-2 句话告诉我:你这个 agent 是干什么的?不要调任何工具,直接回答.",
    "chat_agent":               "用 1-2 句话告诉我:你这个 agent 是干什么的?不要调任何工具,直接回答.",
}


async def smoke_one(slug: str, prompt: str) -> dict:
    """对一个 slug 跑 dsh factory."""
    factory = make_dsh_agent_for(slug)
    started = time.time()
    err = None
    body = ""
    tool_count = 0
    session_id = None
    try:
        async with factory() as g:
            thread_id = f"SMOKE-{slug}-{int(started)}"
            config = {"configurable": {"thread_id": thread_id}}
            state = {"messages": [HumanMessage(content=prompt)]}
            result = await asyncio.wait_for(g.ainvoke(state, config=config), timeout=180.0)
            msgs = result.get("messages") or []
            for m in msgs:
                if m.type == "ai":
                    body = m.content if isinstance(m.content, str) else str(m.content)
                    meta = (m.additional_kwargs or {}).get("dsh_meta") or {}
                    session_id = meta.get("dsh_session_id")
                    tool_count = meta.get("dsh_tool_call_count", 0)
                    err = meta.get("dsh_error")
    except Exception as e:
        err = f"{type(e).__name__}: {e}"
    return {
        "slug": slug,
        "duration_s": round(time.time() - started, 1),
        "session_id": session_id,
        "tool_count": tool_count,
        "error": err,
        "body": (body or "")[:300],
    }


async def main(slugs: list[str]) -> int:
    out_dir = REPO_ROOT / "data" / "dsh_runtime" / "smoke_all"
    out_dir.mkdir(parents=True, exist_ok=True)
    report = []
    for slug in slugs:
        prompt = TASKS[slug]
        logger.info("=========== %s ===========", slug)
        r = await smoke_one(slug, prompt)
        report.append(r)
        logger.info("  -> dur=%ss tool=%d err=%s body=%s",
                    r["duration_s"], r["tool_count"], r["error"], (r["body"] or "")[:120])
        # 落盘 single
        (out_dir / f"{slug}.json").write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")
    summary_path = out_dir / "summary.json"
    summary_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    ok = sum(1 for r in report if not r["error"])
    print(f"\n=== SUMMARY === {ok}/{len(report)} ok -> {summary_path}")
    return 0 if ok == len(report) else 1


if __name__ == "__main__":
    slugs = sys.argv[1:] or list(TASKS.keys())
    sys.exit(asyncio.run(main(slugs)))
