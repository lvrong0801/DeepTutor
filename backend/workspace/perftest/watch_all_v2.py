# -*- coding: utf-8 -*-
"""ALL-V2 全场景队列看守（只读巡检，绝不杀进程）

背景：2026-11-06 19:46:33 起的 59 场景全量队列（run_queue_all_v2.py）。
本脚本按固定间隔 SSH 到压测机核对：
  1. 队列进程是否存活（pgrep -f run_queue_all_v2）
  2. 队列日志是否在推进（tail queue_all.out 的 mtime + 末行内容）
  3. 已完成场景数（results/*/sweep_summary.json 计数）与当前场景
  4. 结束标记 `=== ALL-V2 QUEUE DONE` 是否出现

状态判定（红线：禁止只凭运行时长判失效）：
  RUNNING        进程在 + 日志在推进            → 正常
  STALLED        进程在 + 日志静止超阈值        → 报警，不杀
  DEAD_NO_DONE   进程没了但没有 DONE 标记       → 报警（需人工/再次巡检）
  DONE           DONE 标记出现                  → 输出收口清单后退出

用法:
    python watch_all_v2.py                # 默认 300s 巡检一次，最多看 24h
    python watch_all_v2.py --interval 600 --max-hours 30
"""
from __future__ import annotations

import argparse
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from creds import ssh_client  # noqa: E402

QUEUE_OUT = "/root/perftest/all_v2/queue_all.out"
RESULTS = "/root/perftest/all_v2/results"
TOTAL_SCENARIOS = 59
DONE_MARK = "=== ALL-V2 QUEUE DONE"


def log(msg):
    line = f"[{time.strftime('%F %T')}] {msg}"
    print(line, flush=True)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def probe():
    """一次远端快照。返回 dict。"""
    cmd = (
        f"pgrep -f run_queue_all_v2.py | head -1; echo '---'; "
        f"stat -c %Y {QUEUE_OUT} 2>/dev/null || echo 0; echo '---'; "
        f"tail -3 {QUEUE_OUT} 2>/dev/null; echo '---'; "
        f"ls -1d {RESULTS}/S-* 2>/dev/null | wc -l; echo '---'; "
        f"ls -1 {RESULTS}/S-*/sweep_summary.json 2>/dev/null | wc -l; echo '---'; "
        f"ps -eo pid,etime,cmd | grep -E 'tier_runner|sweep_orchestrator' | grep -v grep"
    )
    cli = ssh_client(timeout=30)
    try:
        _, out, _ = cli.exec_command(cmd, timeout=120)
        raw = out.read().decode("utf-8", "replace")
    finally:
        cli.close()
    parts = [p.strip() for p in raw.split("---")]
    pid = parts[0].splitlines()[0].strip() if parts[0].strip() else ""
    try:
        mtime = int(parts[1].splitlines()[0].strip() or 0)
    except Exception:
        mtime = 0
    tail_lines = [l for l in parts[2].splitlines() if l.strip()]
    dirs = int(parts[3].strip() or 0)
    summaries = int(parts[4].strip() or 0)
    procs = [l.strip() for l in parts[5].splitlines() if l.strip()] if len(parts) > 5 else []
    return {"pid": pid, "mtime": mtime, "tail": tail_lines, "dirs": dirs,
            "summaries": summaries, "procs": procs}


def current_scenario(snap):
    for line in reversed(snap["tail"]):
        if "SCENARIO START" in line:
            return line.split("SCENARIO START")[-1].replace("===", "").strip()
    return "?"


def run_grafana_capture():
    """每轮巡检顺手把"刚跑完的场景"在 Grafana 上的服务端数据采下来。

    用户 2026-11-06 21:14：跑的过程中要采纳 Grafana 数据。逐场景增量采集的好处是
    不依赖 Prometheus 保留期，且队列还在跑时就能看到服务端真实负载。
    """
    import subprocess
    script = os.path.join(HERE, "grafana_capture.py")
    if not os.path.exists(script):
        return
    try:
        r = subprocess.run([sys.executable, script, "--pending", "--refresh-summaries"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           cwd=HERE, timeout=900)
        out = (r.stdout or "").strip().splitlines()
        for line in out[-2:]:
            log(f"  grafana| {line}")
    except Exception as e:
        log(f"  grafana 采集异常（下一轮再试）: {type(e).__name__}: {e}")


def run_closeout(reason):
    """队列一结束就出报告（用户 2026-11-06 21:08 指令："跑完直接出报告"）。
    closeout_all_v2.py 自身幂等 + 有锁，重复调用不会重复出报告。"""
    import subprocess
    script = os.path.join(HERE, "closeout_all_v2.py")
    log(f"触发收口（{reason}）: {os.path.basename(script)} --now")
    try:
        r = subprocess.run([sys.executable, script, "--now"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           cwd=HERE, timeout=1800)
        for line in (r.stdout or "").splitlines():
            log(f"  收口| {line}")
        if r.returncode != 0:
            log(f"  收口返回 rc={r.returncode}: {(r.stderr or '')[-600:]}")
    except Exception as e:
        log(f"  收口异常 {type(e).__name__}: {e}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=int, default=300)
    ap.add_argument("--max-hours", type=float, default=24.0)
    ap.add_argument("--stall-s", type=int, default=3600,
                    help="日志静止超过该秒数才报 STALLED（默认 1h，远大于单档窗口）")
    ap.add_argument("--once", action="store_true", help="只巡检一次就退出（自检用）")
    a = ap.parse_args()

    deadline = time.time() + a.max_hours * 3600
    last_mtime = 0
    stall_since = None
    log(f"=== WATCH ALL-V2 START interval={a.interval}s max={a.max_hours}h ===")

    while time.time() < deadline:
        try:
            snap = probe()
        except Exception as e:
            log(f"PROBE-ERROR {type(e).__name__}: {e}（下次继续）")
            time.sleep(a.interval)
            continue

        pid = snap["pid"]
        done = any(DONE_MARK in l for l in snap["tail"])
        advanced = snap["mtime"] != last_mtime
        if advanced:
            last_mtime = snap["mtime"]
            stall_since = None
        elif stall_since is None:
            stall_since = time.time()

        prog = f"{snap['summaries']}/{TOTAL_SCENARIOS} 完成, 目录 {snap['dirs']}"
        cur = current_scenario(snap)

        if done:
            log(f"DONE 队列结束 | {prog}")
            for l in snap["tail"]:
                log(f"    {l}")
            run_closeout("DONE")
            log("=== WATCH ALL-V2 END (DONE) ===")
            return 0

        if not pid:
            if stall_since and time.time() - stall_since > 120:
                log(f"DEAD-NO-DONE 进程已退出但未见 DONE 标记 | {prog} | 末行: {snap['tail'][-1] if snap['tail'] else '-'}")
                run_closeout("DEAD（按已完成结果出草稿）")
                log("=== WATCH ALL-V2 END (DEAD) ===")
                return 2
            log(f"WAIT 未取到 PID（可能切换进程瞬间）| {prog}")
        elif stall_since and time.time() - stall_since > a.stall_s:
            mins = int((time.time() - stall_since) / 60)
            log(f"STALLED 日志静止 {mins}min（进程 pid={pid} 在, 当前 {cur}）| {prog} | 末行: {snap['tail'][-1] if snap['tail'] else '-'}")
            log("           → 只报警，不杀进程（红线：不凭时长判失效）")
        else:
            log(f"RUNNING pid={pid} | {cur} | {prog} | 末行: {snap['tail'][-1] if snap['tail'] else '-'}")

        run_grafana_capture()

        if a.once:
            log("=== WATCH ALL-V2 (--once) ===")
            return 0
        time.sleep(a.interval)

    log("=== WATCH ALL-V2 END (TIMEOUT) 未在 max-hours 内看到结束 ===")
    return 3


if __name__ == "__main__":
    LOG_PATH = os.path.join(HERE, "logs",
                            f"watch_all_v2_{time.strftime('%Y%m%d')}.log")
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    sys.exit(main())
