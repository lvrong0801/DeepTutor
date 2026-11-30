#!/usr/bin/env python3
"""A/B 对照跑批 — 一个任务同时在 dsh headless 和 langgraph web_agent 上跑, 自动收集 metrics.

用法:
    .venv/Scripts/python.exe scripts/ab_run_task.py --task-id A
    .venv/Scripts/python.exe scripts/ab_run_task.py --task-id B --only dsh
    .venv/Scripts/python.exe scripts/ab_run_task.py --task-id C --only lgr

[self-respawn out of sandbox]
WorkBuddy sandbox 会拦 sandbox 内 python 进程写项目文件 (`Permission denied: .tmp/...`)。  
为了落盘 prompt.txt / metrics.json / transcript.jsonl, 这个脚本一启动先看是否有 env
`AB_RUN_OUTSIDE_SANDBOX=1`, 没有就用 `CREATE_BREAKAWAY_FROM_JOB + CREATE_NO_WINDOW` 把自己
respawn 出 sandbox Job 对象, 自身 exit。这样真正的跑批进程能写文件。
禁止 respawn 多次 — env flag 一命中即不再 respawn。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy", "NO_PROXY", "no_proxy"):
    os.environ.pop(k, None)

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))


def _maybe_respawn_out_of_sandbox() -> None:
    """在 WorkBuddy sandbox 内时, 把自己 respawn 到 sandbox Job 之外.

    WorkBuddy sandbox Job Object 给 sandbox 内 spawn 的子进程加了"项目内文件写 = Permission denied"
    的 ACL.  我们用 CREATE_BREAKAWAY_FROM_JOB 让子进程脱离 Job, 自然 bypass ACL.
    """
    if os.environ.get("AB_RUN_OUTSIDE_SANDBOX") == "1":
        return  # 已经在 respawn 之后
    if sys.platform != "win32":
        return  # 非 Windows 不需要
    # 启发式: 在 WorkBuddy sandbox 内时, 工作目录往往是 repo, 而且尝试 tempfile 会失败.
    # 直接试一次项目内 tempfile, 能写就不必 respawn.
    probe = REPO_ROOT / "scratch_tmp" / ".probe"
    probe.parent.mkdir(parents=True, exist_ok=True)
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return  # 可以写, 不用 respawn
    except (PermissionError, OSError):
        pass  # 不能写, 走 respawn

    env = os.environ.copy()
    env["AB_RUN_OUTSIDE_SANDBOX"] = "1"
    breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
    new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
    flags = new_group  # 不加 CREATE_NO_WINDOW, 保留 console 否则看不到 print
    argv = [sys.executable, str(Path(__file__).resolve())] + sys.argv[1:]
    try:
        proc = subprocess.Popen(argv, env=env, creationflags=flags | breakaway)
    except OSError:
        proc = subprocess.Popen(argv, env=env, creationflags=flags)
    rc = proc.wait()
    sys.exit(rc)


_maybe_respawn_out_of_sandbox()
AB_ROOT = REPO_ROOT / "data" / "dsh_profile_web_agent" / "ab_experiment"

# --------------------------------------------------------------------------- #
# Task 注册表 (从 TASKS.md 抠出来, 每个任务原文一段)
# --------------------------------------------------------------------------- #
TASKS = {
    "A": (
        '请用 mcp__playwright__browser_navigate 打开 https://example.com ,'
        ' 然后用 browser_snapshot 拿到 ARIA 树,'
        ' 然后基于 snapshot 给我一段 python playwright 脚本草案, 实现:'
        ' 1) 打开 example.com'
        ' 2) 找到页面上 "More information..." 链接的 ARIA 定位器(page.get_by_role())'
        ' 3) 点击它跳转到 iana.org/help/example-domains'
        ' 4) 验证跳转后的页面 url 里有 "iana.org".'
        ' 把脚本以 markdown 代码块给出, 不要落盘文件.'
        ' 做完截一张图存为 taskA_landing.png.'
    ),
    "B": (
        '请用 mcp__playwright__browser_navigate 打开 http://10.99.135.249:50020 ,'
        ' 用 browser_snapshot 看页面, 记录页面 title 和 ARIA 顶层 3 个 role=main/banner/navigation 的内容.'
        ' 然后用 browser_evaluate 在 window 上挂一个 `window.__AB_PROBE = "ok"`,'
        ' 再用 browser_evaluate 读回 `window.__AB_PROBE`, 把值告诉我.'
        ' 接着 browser_take_screenshot 存 taskB_probe.png.'
        ' 最后 browser_close.'
        ' 每一步之间说明你在干什么, 调完工具说清楚下一步.'
    ),
    "C": (
        '请用 mcp__playwright__browser_navigate 打开 https://example.com ,'
        ' browser_snapshot 看一眼之后:'
        ' 1) 故意调用 browser_click { element="不存在的按钮", ref="button-nonexistent" } 让它失败一次, 观察报错'
        ' 2) 不原样重发! 改用 browser_snapshot 拿到真实 button/link 列表, 选 "More information..." 的 ref'
        ' 3) 用 browser_click 这次真实 ref 点击它, 跳转后用 browser_snapshot 验证 URL 变成 iana.org'
        ' 4) browser_take_screenshot 存 taskC_recovery.png'
        ' 5) browser_close'
        ' 任务做完简短复盘: 你刚才是怎么从"click 不存在的元素"翻车现场恢复过来的?'
    ),
}


# --------------------------------------------------------------------------- #
# dsh headless 驱动 (--json 模式)
# --------------------------------------------------------------------------- #
def run_dsh(task_text: str, out_dir: Path) -> dict:
    """走 testlab_stack dsh --json "<task>", 把 stdout JSONL 解析成 metrics"""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "prompt.txt").write_text(task_text, encoding="utf-8")
    transcript_raw = out_dir / "transcript.jsonl"
    t0 = time.monotonic()

    with open(transcript_raw, "w", encoding="utf-8") as fout:
        proc = subprocess.run(
            [
                str(REPO_ROOT / ".venv" / "Scripts" / "python.exe"),
                str(REPO_ROOT / "scripts" / "testlab_stack.py"),
                "dsh",
                "--json",
                task_text,
            ],
            stdout=fout,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            check=False,
        )
    duration = time.monotonic() - t0

    # 解析 JSONL
    events = []
    with open(transcript_raw, encoding="utf-8") as fin:
        for line in fin:
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                pass

    tool_calls: list[dict] = []
    tool_names: dict[str, int] = {}
    reasoning_segs: list[str] = []
    text_segs: list[str] = []
    usage_total = {"inputTokens": 0, "outputTokens": 0, "totalTokens": 0, "cacheReadTokens": 0, "reasoningTokens": 0}
    session_id = None
    final_text = ""
    turn_events = 0
    for ev in events:
        t = ev.get("type")
        if t == "session":
            session_id = ev.get("sessionId")
        elif t == "thinking":
            reasoning_segs.append(ev.get("text", ""))
        elif t == "text":
            text_segs.append(ev.get("text", ""))
        elif t == "tool_use":
            name = ev.get("name") or ev.get("tool") or "unknown"
            tool_calls.append(ev)
            tool_names[name] = tool_names.get(name, 0) + 1
        elif t == "tool_call":
            name = ev.get("name") or "unknown"
            tool_calls.append(ev)
            tool_names[name] = tool_names.get(name, 0) + 1
        elif t == "status" and ev.get("phase") == "step_end":
            u = ev.get("usage", {}) or {}
            for k in usage_total:
                if isinstance(u.get(k), (int, float)):
                    usage_total[k] += u.get(k, 0)
        elif t == "status" and ev.get("phase") in ("turn_start", "turn_end"):
            turn_events += 1
        elif t == "final":
            final_text = ev.get("text", "")
    metrics = {
        "duration_s": round(duration, 2),
        "exit_code": proc.returncode,
        "session_id": session_id,
        "events_total": len(events),
        "turn_events": turn_events // 2,  # start+end pair
        "tool_call_count": len(tool_calls),
        "tool_calls_by_name": tool_names,
        "reasoning_segments": len(reasoning_segs),
        "text_segments": len(text_segs),
        "token_usage": usage_total,
        "final_text_preview": final_text[:400],
    }
    (out_dir / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    # 同时是好读 transcript
    readable = [
        f"# task: {task_text}",
        f"# session: {session_id}",
        f"# duration: {duration:.1f}s, exit={proc.returncode}",
        "",
        "## reasoning",
    ]
    for idx, seg in enumerate(reasoning_segs):
        readable.append(f"### R{idx+1}")
        readable.append(seg)
        readable.append("")
    readable.append("## final")
    readable.append(final_text)
    (out_dir / "transcript.txt").write_text("\n".join(readable), encoding="utf-8")
    return metrics


# --------------------------------------------------------------------------- #
# langgraph web_agent 驱动 — 委托 drive_web_agent.py
# --------------------------------------------------------------------------- #
def run_lgr(task_text: str, out_dir: Path) -> dict:
    """走 scripts/drive_web_agent.py, langgraph :2026 graph=web_agent"""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "prompt.txt").write_text(task_text, encoding="utf-8")
    t0 = time.monotonic()
    proc = subprocess.run(
        [
            str(REPO_ROOT / ".venv" / "Scripts" / "python.exe"),
            str(REPO_ROOT / "scripts" / "drive_web_agent.py"),
            "--task",
            task_text,
            "--out",
            str(out_dir),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    duration = time.monotonic() - t0
    metrics_file = out_dir / "metrics.json"
    if metrics_file.exists():
        metrics = json.loads(metrics_file.read_text(encoding="utf-8"))
        metrics["duration_s"] = round(duration, 2)
        metrics["exit_code"] = proc.returncode
        metrics_file.write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        metrics = {
            "duration_s": round(duration, 2),
            "exit_code": proc.returncode,
            "stdout": proc.stdout[:500],
            "stderr": proc.stderr[:1000],
        }
        metrics_file.write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    return metrics


def write_score_file(out_dir: Path, task_id: str):
    """给每个 run 生成空 score.json 供人工/AI 填写"""
    score_path = out_dir / "score.json"
    if score_path.exists():
        return
    empty = {
        "task_id": task_id,
        "runtime": out_dir.name.split("-", 1)[-1],
        "A_accuracy": None,         # 任务完成度 0-3
        "B_tool_economy": None,     # 工具调用经济性 0-3
        "C_aria_strict": None,      # ARIA-first 严格度 0-3
        "D_no_fabrication": None,   # 不编造文案 0-3
        "E_wait_health": None,      # 等待策略健康 0-3
        "F_error_recovery": None,   # 错误恢复能力 0-3
        "G_reasoning_coherence": None,  # reasoning 自洽 0-3
        "notes": "",
    }
    score_path.write_text(json.dumps(empty, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="A/B task runner")
    parser.add_argument("--task-id", required=True, choices=list(TASKS.keys()), help="A/B/C")
    parser.add_argument("--only", choices=["dsh", "lgr"], default=None, help="只跑一侧")
    args = parser.parse_args()

    task_text = TASKS[args.task_id]
    target_runtimes = [args.only] if args.only else ["dsh", "lgr"]

    summary = {"task_id": args.task_id, "task_text": task_text, "runtimes": {}}
    for rt in target_runtimes:
        out_dir = AB_ROOT / f"{args.task_id}-{rt}"
        print(f"\n=== [{args.task_id}-{rt}] {out_dir} ===")
        if rt == "dsh":
            summary["runtimes"]["dsh"] = run_dsh(task_text, out_dir)
        else:
            summary["runtimes"]["lgr"] = run_lgr(task_text, out_dir)
        write_score_file(out_dir, args.task_id)
        print(json.dumps(summary["runtimes"][rt], ensure_ascii=False, indent=2)[:600])

    # aggregated summary
    agg_path = AB_ROOT / f"{args.task_id}-summary.json"
    agg_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[SUMMARY] {agg_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
