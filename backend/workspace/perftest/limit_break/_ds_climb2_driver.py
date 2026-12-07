#!/usr/bin/env python3
"""DS-DS climb 2 轮: c480/c512/c544/c576"""
import subprocess, time, os, json, datetime as dt, pathlib
V2 = "/root/perftest/all_v2"
PY = "/root/perftest/server_bundle_scenarios/.venv/bin/python"
TIER = f"{V2}/bin/tier_runner.py"
PLAN = f"{V2}/plans_fill/F-S-DS-WATER_DS-LIMIT-climb2.json"
SID = "S-DS-WATER_DS-LIMIT"
LOG = f"{V2}/results_limit_break/_climb2.log"
TIERS = [480, 512, 544, 576]
def log(m):
    ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {m}"
    print(line, flush=True)
    open(LOG, "a").write(line + "\n")
def get_flat(conc):
    p = pathlib.Path(f"{V2}/results_limit_break/{SID}/c{conc}.json")
    if not p.exists(): return None
    j = json.loads(p.read_text())
    fl = j.get("flat", {})
    return fl.get("rps"), fl.get("error_rate"), fl.get("ttft_p99_ms")
log("="*60); log(f"climb2 start tiers={TIERS}"); log("="*60)
# prev_rps 用 c448 落盘值
prev_rps = None
m448 = get_flat(448)
if m448 and m448[0]:
    prev_rps = m448[0]
    log(f"seed prev_rps=c448 rps={prev_rps:.2f}")
for conc in TIERS:
    out_json = pathlib.Path(f"{V2}/results_limit_break/{SID}/c{conc}.json")
    if out_json.exists():
        log(f"[skip] c{conc} already")
        m = get_flat(conc)
        if m and m[0]: prev_rps = m[0]
        continue
    log(f"[tier] c{conc} begin")
    env = dict(os.environ); env["TIER_KEY_IDX"] = "0"
    t0 = time.time()
    try:
        r = subprocess.run([PY, TIER, PLAN, str(conc)], env=env, timeout=1800)
    except subprocess.TimeoutExpired:
        log(f"[tier] c{conc} TIMEOUT"); break
    wall = time.time() - t0
    log(f"[tier] c{conc} done rc={r.returncode} wall={wall:.0f}s")
    m = get_flat(conc)
    if not m: log(f"[tier] c{conc} no json"); break
    rps, err, ttft_p99 = m
    log(f"[tier] c{conc} flat: rps={rps} err={err}% ttft_p99={ttft_p99}ms")
    if err is not None and err > 5:
        log(f"[STUCK] c{conc} err={err}% > 5%"); break
    if ttft_p99 is not None and ttft_p99 > 10000:
        log(f"[STUCK] c{conc} ttft_p99={ttft_p99}ms > 10s"); break
    if prev_rps and rps:
        drop = (prev_rps - rps) / prev_rps
        if drop > 0.30:
            log(f"[STUCK] c{conc} rps {prev_rps:.2f}→{rps:.2f} 跌 {drop*100:.1f}%"); break
    if rps: prev_rps = rps
    time.sleep(20)
log("="*60); log("climb2 done"); log("="*60)
