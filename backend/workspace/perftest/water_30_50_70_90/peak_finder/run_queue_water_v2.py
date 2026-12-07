#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WATER v2 (30/50/70/90% × 30min) 串行队列

部署: /root/perftest/all_v2/bin_peak/run_queue_water_v2.py
读 plan: /root/perftest/all_v2/plans_water_v2/<MODEL>/S-*-WATER_{DS,AGENT}-V2.json (6个)
结果: /root/perftest/all_v2/results_water_v2/<SID>/{c*.json,agent_c*.json,sweep_summary.json}
日志: /root/perftest/all_v2/logs_peak/queue_water_v2.out
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

ROOT = "/root/perftest/all_v2"
BIN = os.path.join(ROOT, "bin")
PLANS = os.path.join(ROOT, "plans_water_v2")
LOGS = os.path.join(ROOT, "logs_peak")
PY = "/root/perftest/server_bundle_scenarios/.venv/bin/python"

os.makedirs(LOGS, exist_ok=True)
LOG_PATH = os.path.join(LOGS, "queue_water_v2.out")

JOBS = [
    ("DS",   "WATER_DS",    "DS/S-DS-WATER_DS-V2.json"),
    ("DS",   "WATER_AGENT", "DS/S-DS-WATER_AGENT-V2.json"),
    ("GLM",  "WATER_DS",    "GLM/S-GLM-WATER_DS-V2.json"),
    ("GLM",  "WATER_AGENT", "GLM/S-GLM-WATER_AGENT-V2.json"),
    ("KIMI", "WATER_DS",    "KIMI/S-KIMI-WATER_DS-V2.json"),
    ("KIMI", "WATER_AGENT", "KIMI/S-KIMI-WATER_AGENT-V2.json"),
]

COOLDOWN_BETWEEN_JOBS = 120


def log(*a):
    line = f"[{time.strftime('%F %T')}] " + " ".join(str(x) for x in a)
    print(line, flush=True)
    for p in (LOG_PATH, os.path.join(LOGS, "queue.out")):
        try:
            with open(p, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


def run_plan(plan_rel: str) -> bool:
    plan_path = os.path.join(PLANS, plan_rel)
    plan = json.load(open(plan_path, encoding="utf-8"))
    sid = plan["sid"]
    tiers = plan["tiers"]
    kind = plan["scenario"]
    anchor = plan.get("inflection", {}).get("anchor")
    log(f"--- {sid} model={plan['model']} kind={kind} anchor={anchor} tiers={tiers}")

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
    log("=== WATER_V2 QUEUE START ===")
    failed = []
    for i, (model, kind, rel) in enumerate(JOBS):
        if i:
            log(f"===> cooldown {COOLDOWN_BETWEEN_JOBS}s before next job")
            time.sleep(COOLDOWN_BETWEEN_JOBS)
        ok = run_plan(rel)
        if not ok:
            failed.append(f"{model}/{kind}")
    log(f"=== WATER_V2 QUEUE DONE failed={failed} ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
