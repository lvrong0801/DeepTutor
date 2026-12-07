#!/usr/bin/env python3
import subprocess, time, os, datetime as dt, pathlib
V2 = "/root/perftest/all_v2"
PY = f"{V2}/../server_bundle_scenarios/.venv/bin/python"
PY = "/root/perftest/server_bundle_scenarios/.venv/bin/python"
TIER = f"{V2}/bin/tier_runner.py"
LOG = f"{V2}/results_limit_break/_c320.log"
def log(m):
    ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {m}"
    print(line, flush=True)
    open(LOG, "a").write(line + "\n")
log("c320 fill start")
env = dict(os.environ); env["TIER_KEY_IDX"] = "0"
t0 = time.time()
r = subprocess.run([PY, TIER, f"{V2}/plans_fill/D-S-DS-WATER_DS-LIMIT-c320.json", "320"], env=env, timeout=1800)
log(f"c320 done rc={r.returncode} wall={time.time()-t0:.0f}s")
