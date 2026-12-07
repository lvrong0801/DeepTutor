#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""KIMI 高并发补测队列(在压测机跑,等待主 DS+GLM 队列完工后串行追加)

部署: /root/perftest/all_v2/bin_peak/run_queue_peak_kimi.py
读 plan: /root/perftest/all_v2/plans_peak/KIMI/S-KIMI-*-PEAK.json
输出: /root/perftest/all_v2/results_ds_glm_peak/
日志: 共用 /root/perftest/all_v2/logs_peak/queue.out + queue_kimi.out
策略: 等主队列 (pid file logs_peak/queue.pid) 退出后再跑 KIMI 2 场景 ≈ 2h15min
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

ROOT = "/root/perftest/all_v2"
BIN = os.path.join(ROOT, "bin")
PLANS = os.path.join(ROOT, "plans_peak")
LOGS = os.path.join(ROOT, "logs_peak")
PY = "/root/perftest/server_bundle_scenarios/.venv/bin/python"
MAIN_PIDFILE = os.path.join(LOGS, "queue.pid")

os.makedirs(LOGS, exist_ok=True)
LOG_PATH = os.path.join(LOGS, "queue_kimi.out"

)

JOBS = [
    ("KIMI", "WATER_DS",    "KIMI/S-KIMI-WATER_DS-PEAK.json"),
    ("KIMI", "WATER_AGENT", "KIMI/S-KIMI-WATER_AGENT-PEAK.json"),
]

COOLDOWN_BETWEEN_JOBS = 240


def log(*a):
    line = f"[{time.strftime('%F %T')}] " + " ".join(str(x) for x in a)
    print(line, flush=True)
    for p in (LOG_PATH, os.path.join(LOGS, "queue.out")):
        try:
            with open(p, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


def wait_main_done():
    log("waiting main DS+GLM queue to finish ...")
    while True:
        try:
            with open(MAIN_PIDFILE, "r", encoding="utf-8") as f:
                pid = int(f.read().strip() or 0)
        except (OSError, ValueError):
            pid = 0
        if pid <= 0:
            log("main queue pidfile gone, main queue done")
            return
        try:
            os.kill(pid, 0)
        except OSError:
            log(f"main queue pid={pid} not alive, proceeding KIMI")
            return
        log(f"main queue pid={pid} still running, sleep 60s")
        time.sleep(60)


def run_plan(plan_rel: str) -> bool:
    plan_path = os.path.join(PLANS, plan_rel)
    plan = json.load(open(plan_path, encoding="utf-8"))
    sid = plan["sid"]
    tiers = plan["tiers"]
    kind = plan["scenario"]
    log(f"--- {sid} model={plan['model']} kind={kind} tiers={tiers} criteria=TTFT<2s")

    if kind == "WATER_DS":
        cmd = [PY, os.path.join(BIN, "sweep_orchestrator.py"), plan_path]
        log(f"cmd: {' '.join(cmd)}")
        proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, bufsize=1)
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                log("  " + line[:300])
        rc = proc.wait()
        log(f"--- {sid} sweep_orchestrator rc={rc}")
        return rc == 0

    failed_tiers = []
    for conc in tiers:
        cmd = [PY, os.path.join(BIN, "agent_runner.py"), plan_path, str(conc)]
        ok_this = False
        for attempt in range(1, 4):
            log(f"AGENT {sid} c={conc} attempt={attempt}")
            proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, bufsize=1)
            for line in proc.stdout:
                line = line.rstrip()
                if line:
                    log("  " + line[:300])
            rc = proc.wait()
            if rc == 0:
                ok_this = True
                break
            if rc == 42:
                log(f"  健康探针失败 rc=42, 300s 后重试")
                time.sleep(300)
                continue
            log(f"  fail rc={rc}, 60s 后重试")
            time.sleep(60)
        if not ok_this:
            failed_tiers.append(conc)
            log(f"AGENT {sid} c={conc} 3 次 attempt 均失败,跳过本档")
    if failed_tiers:
        log(f"--- {sid} failed_tiers={failed_tiers}")
    return not failed_tiers


def main() -> int:
    log("=== KIMI PEAK-FINDER QUEUE waiting main ===")
    wait_main_done()
    log("=== KIMI PEAK-FINDER QUEUE START  criteria=TTFT<2s ===")
    failed = []
    for i, (model, kind, rel) in enumerate(JOBS):
        if i:
            log(f"===> cooldown {COOLDOWN_BETWEEN_JOBS}s before next job")
            time.sleep(COOLDOWN_BETWEEN_JOBS)
        ok = run_plan(rel)
        if not ok:
            failed.append(f"{model}/{kind}")
    log(f"=== KIMI PEAK-FINDER QUEUE DONE failed={failed} ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
