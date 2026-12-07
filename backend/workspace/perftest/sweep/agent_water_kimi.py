#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Agent 形态水位验证 部分恢复调度器(生产机执行, 2026-11-04 13:10 用户指示)

只跑 KIMI 的 Agent 水位(2026-11-04 13:59 用户指示: 最后跑 KIMI)。
三档 c38/90/115, 由 DS+GLM 收口任务在确认无其他负载后接力启动。
跑完直接退出, 不联动主队列(主队列保持暂停)。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

ROOT = "/root/perftest/all_v2"
BIN = os.path.join(ROOT, "bin")
RESULTS = os.path.join(ROOT, "results")
PY = "/root/perftest/server_bundle_scenarios/.venv/bin/python"
LOG_PATH = os.path.join(ROOT, "agent_water_kimi.out")

JOBS = [
    ("plans/KIMI/S-KIMI-WATER_AGENT.json", [38, 90, 115]),
]
COOLDOWN_S = 90
MIN_ELAPSED = 1700


def log(*a):
    line = f"[{time.strftime('%F %T')}] " + " ".join(str(x) for x in a)
    print(line, flush=True)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def tier_valid(sid, conc):
    p = os.path.join(RESULTS, sid, f"agent_c{conc}.json")
    if not os.path.exists(p):
        return False, "no-file"
    try:
        d = json.load(open(p, encoding="utf-8"))
    except Exception:
        return False, "bad-json"
    steady = d.get("steady") or {}
    if not str(d.get("status", "")).startswith("completed"):
        return False, f"status={d.get('status')}"
    if float(d.get("elapsed_s") or 0) < MIN_ELAPSED:
        return False, f"elapsed={d.get('elapsed_s')}"
    if int(steady.get("requests") or 0) <= 0:
        return False, "steady=0(worker提前退出)"
    return True, "ok"


def run_tier(plan_rel, conc, sid):
    cmd = [PY, os.path.join(BIN, "agent_runner.py"), os.path.join(ROOT, plan_rel), str(conc)]
    for attempt in range(1, 4):
        log(f"START {sid} c={conc} (第{attempt}次)")
        t0 = time.time()
        proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, bufsize=1)
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                log("  " + line[:300])
        r = proc.wait()
        dt = time.time() - t0
        if r == 0:
            ok, why = tier_valid(sid, conc)
            log(f"END   {sid} c={conc} in {dt:.0f}s -> {'OK' if ok else 'INVALID(' + why + ')'}")
            return ok
        if r == 42:
            log(f"DEFER {sid} c={conc} 健康探针失败, 等 300s 重试")
            time.sleep(300)
            continue
        log(f"FAIL  {sid} c={conc} exit={r}, 等 60s 重试")
        time.sleep(60)
    return False


def main():
    log("=== AGENT WATER KIMI SCHED START ===")
    failed = []
    for plan_rel, tiers in JOBS:
        plan = json.load(open(os.path.join(ROOT, plan_rel), encoding="utf-8"))
        sid = plan["sid"]
        log(f"--- {sid} model={plan['model']} 档位={tiers}")
        for c in tiers:
            ok, why = tier_valid(sid, c)
            if ok:
                log(f"SKIP  {sid} c={c} 已有有效结果")
                continue
            if not run_tier(plan_rel, c, sid):
                failed.append(f"{sid}/c{c}")
            time.sleep(COOLDOWN_S)
        log(f"--- {sid} 完成")
    log(f"=== AGENT WATER KIMI SCHED DONE failed={failed} ===")


if __name__ == "__main__":
    main()
