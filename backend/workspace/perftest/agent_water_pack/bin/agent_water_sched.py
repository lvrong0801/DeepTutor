#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Agent 形态水位验证 串行调度器(通用版, 可在任意 Linux 压测机/阿里云 ECS 上运行)

与生产机定制版的差异:
  - ROOT/PY 自适应: ROOT = 包根目录(bin 的上一级), PY = 当前 python3
  - 任务列表读包根 jobs.json(可自由增删模型/档位/时间闸门)
  - 无 --restart-queue(不联动主队列, 通用环境没有它)

用法:
    python3 bin/agent_water_sched.py            # 按 jobs.json 串行跑完
    python3 bin/agent_water_sched.py --only DS  # 只跑某个键
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(ROOT, "bin")
RESULTS = os.path.join(ROOT, "results")
PY = sys.executable
LOG_PATH = os.path.join(ROOT, "agent_water_sched.out")

COOLDOWN_S = 90
MIN_ELAPSED = 1700  # 定窗 1800s, 低于 1700s 视为中断/伪造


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
    if not hhmm:
        return
    h, m = (int(x) for x in hhmm.split(":"))
    now = time.localtime()
    target = time.mktime((now.tm_year, now.tm_mon, now.tm_mday, h, m, 0, 0, 0, -1))
    if time.time() >= target:
        return
    while time.time() < target:
        left = int(target - time.time())
        log(f"等待时间闸门 {hhmm}, 剩余 {left // 60}min{left % 60}s")
        time.sleep(min(300, max(20, target - time.time())))


def run_tier(plan_path, conc, sid):
    cmd = [PY, os.path.join(BIN, "agent_runner.py"), plan_path, str(conc)]
    for attempt in range(1, 4):
        log(f"START {sid} c={conc} (第{attempt}次)")
        t0 = time.time()
        proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, bufsize=1)
        for line in proc.stdout:          # 心跳逐行落到 .out, 便于看守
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
    only = None
    if "--only" in sys.argv:
        only = sys.argv[sys.argv.index("--only") + 1].upper()
    jobs = json.load(open(os.path.join(ROOT, "jobs.json"), encoding="utf-8"))["jobs"]
    log("=== AGENT WATER SCHED START === root=" + ROOT)
    failed = []
    for job in jobs:
        key = job["key"].upper()
        if only and key != only:
            continue
        plan_rel = job["plan"]
        plan_path = os.path.join(ROOT, plan_rel)
        plan = json.load(open(plan_path, encoding="utf-8"))
        sid = plan["sid"]
        wait_until(job.get("not_before"))
        log(f"--- {sid} model={plan['model']} 档位={job['tiers']}")
        for c in job["tiers"]:
            ok, why = tier_valid(sid, c)
            if ok:
                log(f"SKIP  {sid} c={c} 已有有效结果")
                continue
            if not run_tier(plan_path, c, sid):
                failed.append(f"{sid}/c{c}")
            time.sleep(COOLDOWN_S)
        log(f"--- {sid} 完成")
    log(f"=== AGENT WATER SCHED DONE failed={failed} ===")


if __name__ == "__main__":
    main()
