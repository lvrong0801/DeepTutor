#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DS+GLM 高并发补测串行队列(在压测机 101.201.72.11 跑)

部署位置: /root/perftest/all_v2/bin_peak/run_queue_peak.py
读 plan:    /root/perftest/all_v2/plans_peak/<MODEL>/S-*-PEAK.json
结果位置:   /root/perftest/all_v2/results_ds_glm_peak/<SID>/{c*.json, agent_c*.json, sweep_summary.json}
日志:       /root/perftest/all_v2/logs_peak/queue.out

新拐点判据(用户钦定):TTFT p95>2000ms 或 TTFT_avg>2000ms 或 err>1% 或 rps 较峰值回落>10%
档位时长 1800s,场景间冷场 240s,预计 14 档 ≈ 7.5h 跑完。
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

os.makedirs(LOGS, exist_ok=True)
LOG_PATH = os.path.join(LOGS, "queue.out")

# DS 在前 GLM 在后,数据集形态在前,Agent 形态在后
JOBS = [
    ("DS",  "WATER_DS",    "DS/S-DS-WATER_DS-PEAK.json"),
    ("DS",  "WATER_AGENT", "DS/S-DS-WATER_AGENT-PEAK.json"),
    ("GLM", "WATER_DS",    "GLM/S-GLM-WATER_DS-PEAK.json"),
    ("GLM", "WATER_AGENT", "GLM/S-GLM-WATER_AGENT-PEAK.json"),
]

COOLDOWN_BETWEEN_JOBS = 240
MIN_ELAPSED_S = 1700


def log(*a):
    line = f"[{time.strftime('%F %T')}] " + " ".join(str(x) for x in a)
    print(line, flush=True)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")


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
    log("=== DS/GLM PEAK-FINDER QUEUE START  criteria=TTFT<2s ===")
    failed = []
    for i, (model, kind, rel) in enumerate(JOBS):
        if i:
            log(f"===> cooldown {COOLDOWN_BETWEEN_JOBS}s before next job")
            time.sleep(COOLDOWN_BETWEEN_JOBS)
        ok = run_plan(rel)
        if not ok:
            failed.append(f"{model}/{kind}")
    log(f"=== DS/GLM PEAK-FINDER QUEUE DONE failed={failed} ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
