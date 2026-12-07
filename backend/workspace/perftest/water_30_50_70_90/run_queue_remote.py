#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""水位四档(30/50/70/90%)× 双形态(WATER_DS / WATER_AGENT) 串行队列(在压测机跑)

部署位置: /root/perftest/all_v2/bin_water_4t/run_queue_remote.py
读 plan:    /root/perftest/all_v2/plans_water_4t/<MODEL>/S-*-4T.json
结果位置:   /root/perftest/all_v2/results_water_4t/<SID>/{c*.json, agent_c*.json, sweep_summary.json}

调用路径(避免重复造轮子):
  - WATER_DS(sweep 形态): 远端 bin/sweep_orchestrator.py
      自动读 plan["tiers"] 逐档跑、TIER_KEY_IDX 多 key 分片、合并写 c<conc>.json + sweep_summary.json。
  - WATER_AGENT(agent 形态): 远端 bin/agent_runner.py
      runner 内部按 plan["api_keys"] 多 key 分片,单次调用即出 agent_c<conc>.json;每个档调一次。

与既有 59 场景队列的隔离:
  不读 /root/perftest/all_v2/gen_queue.out、不写 results/(读 results_water_4t)、
  不动 plans/、不启动也不解除任何既看门狗。绝对独立。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

ROOT = "/root/perftest/all_v2"
BIN = os.path.join(ROOT, "bin")
PLANS = os.path.join(ROOT, "plans_water_4t")
LOGS = os.path.join(ROOT, "logs_water_4t")
PY = "/root/perftest/server_bundle_scenarios/.venv/bin/python"

os.makedirs(LOGS, exist_ok=True)
LOG_PATH = os.path.join(LOGS, "queue.out")

MIN_ELAPSED_S = 1700  # 沿用 agent_water_*.py 的 tier_valid 心跳(PERFTEST_HANDOVER §5 口径)
SWEEP_KWS = {"duration"}  # (留作以后调试 sweep_orchestrator 用)

# (plan 相对路径):6 个场景,DS → GLM → KIMI;数据集形态在前,Agent 形态在后
JOBS = [
    ("DS",   "WATER_DS",    "DS/S-DS-WATER_DS-4T.json"),
    ("DS",   "WATER_AGENT", "DS/S-DS-WATER_AGENT-4T.json"),
    ("GLM",  "WATER_DS",    "GLM/S-GLM-WATER_DS-4T.json"),
    ("GLM",  "WATER_AGENT", "GLM/S-GLM-WATER_AGENT-4T.json"),
    ("KIMI", "WATER_DS",    "KIMI/S-KIMI-WATER_DS-4T.json"),
    ("KIMI", "WATER_AGENT", "KIMI/S-KIMI-WATER_AGENT-4T.json"),
]

COOLDOWN_BETWEEN_JOBS = 180  # 场景间冷场(比档间单次 90s 宽,前一场景余波滤尽再上)


def log(*a):
    line = f"[{time.strftime('%F %T')}] " + " ".join(str(x) for x in a)
    print(line, flush=True)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def run_plan(plan_rel: str) -> bool:
    """跑一份 plan;sweep 调 orchestrator(自动四档),agent 每档调 agent_runner。"""
    plan_path = os.path.join(PLANS, plan_rel)
    plan = json.load(open(plan_path, encoding="utf-8"))
    sid = plan["sid"]
    tiers = plan["tiers"]
    kind = plan["scenario"]
    log(f"--- {sid} model={plan['model']} kind={kind} tiers={tiers}")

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

    # WATER_AGENT: agent_runner 一次一个档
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
            log(f"AGENT {sid} c={conc} 3 次attempt均失败,跳过本档")
    if failed_tiers:
        log(f"--- {sid} failed_tiers={failed_tiers}")
    return not failed_tiers


def main() -> int:
    log("=== WATER_4T QUEUE START ===")
    failed = []
    for i, (model, kind, rel) in enumerate(JOBS):
        if i:
            log(f"===> cooldown {COOLDOWN_BETWEEN_JOBS}s before next job")
            time.sleep(COOLDOWN_BETWEEN_JOBS)
        ok = run_plan(rel)
        if not ok:
            failed.append(f"{model}/{kind}")
    log(f"=== WATER_4T QUEUE DONE failed={failed} ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
