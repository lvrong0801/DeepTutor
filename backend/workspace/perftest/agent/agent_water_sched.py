#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Agent 形态水位验证 串行调度器(生产机执行)

用途: 按"模型 × 档位(30/70/90% × 30min)"串行跑 Agent 调用形态的水位验证,
      支持每模型一个"最早开始时间"闸门(KIMI 指定 12:00 后开跑)。

与 run_queue_all_v2.py 的差异:
1. 有效档位校验: 不仅要文件存在, 还要求 status=completed / elapsed>=1700s /
   steady.requests>0 —— 11-04 凌晨那批"worker 提前退出"的无效数据会被识别并重跑。
2. 时间闸门: 未到 not_before 就等待, 保证 KIMI 落在 12:00-14:00 窗口。
3. 健康探针失败(exit 42)不放弃, 等 5min 重试, 最多 3 次。

用法:
    python3 agent_water_sched.py [--restart-queue]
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
LOG_PATH = os.path.join(ROOT, "agent_water_sched.out")

# (plan 相对路径, 档位, 最早开始 HH:MM)
JOBS = [
    ("plans/GLM/S-GLM-WATER_AGENT.json", [86, 202, 259], "09:56"),
    ("plans/KIMI/S-KIMI-WATER_AGENT.json", [38, 90, 115], "12:00"),
    ("plans/DS/S-DS-WATER_AGENT.json", [48, 112, 144], "13:40"),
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


def wait_until(hhmm):
    h, m = (int(x) for x in hhmm.split(":"))
    now = time.localtime()
    target = time.mktime((now.tm_year, now.tm_mon, now.tm_mday, h, m, 0, 0, 0, -1))
    if time.time() >= target:
        return
    while time.time() < target:
        left = int(target - time.time())
        log(f"等待时间闸门 {hhmm}, 剩余 {left // 60}min{left % 60}s")
        time.sleep(min(300, max(20, target - time.time())))


def run_tier(plan_rel, conc, sid):
    cmd = [PY, os.path.join(BIN, "agent_runner.py"), os.path.join(ROOT, plan_rel), str(conc)]
    for attempt in range(1, 4):
        log(f"START {sid} c={conc} (第{attempt}次)")
        t0 = time.time()
        proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, bufsize=1)
        for line in proc.stdout:          # 心跳逐行落到 agent_water_sched.out, 便于看守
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
    restart_queue = "--restart-queue" in sys.argv
    log("=== AGENT WATER SCHED START ===")
    failed = []
    for plan_rel, tiers, not_before in JOBS:
        plan = json.load(open(os.path.join(ROOT, plan_rel), encoding="utf-8"))
        sid = plan["sid"]
        wait_until(not_before)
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

    log(f"=== AGENT WATER SCHED DONE failed={failed} ===")

    # 收工后把主队列挂回去(剩余非 Agent 场景), 不覆盖已完成场景
    if restart_queue and not failed:
        log("重启主队列 + 看门狗")
        subprocess.Popen(["bash", "-lc",
                          f"cd {ROOT} && setsid bash run_queue_all_v2.sh >> queue_restart.out 2>&1 &"])
        subprocess.Popen(["bash", "-lc",
                          f"cd {ROOT} && setsid bash watchdog_v2.sh >> watchdog.log 2>&1 &"])
    elif failed:
        log("有失败档位, 不自动重启主队列(需人工确认)")


if __name__ == "__main__":
    main()
