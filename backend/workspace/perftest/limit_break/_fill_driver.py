#!/usr/bin/env python3
"""9 点前补测 driver: 顺序跑 4 档 (GLM c256 / KIMI c128 / DS c160+c192), 全部走 tier_runner.
完全复用 LIMIT_BREAK V2 已有产物, 跑完自退.
"""
import subprocess, sys, time, os, json, pathlib, datetime as dt

V2 = "/root/perftest/all_v2"
PY = "/root/perftest/server_bundle_scenarios/.venv/bin/python"
TIER = f"{V2}/bin/tier_runner.py"
LOG = f"{V2}/results_limit_break/_fill.log"

CASES = [
    # (plan_abs, concurrency, sid, tag)
    (f"{V2}/plans_fill/A-S-GLM-WATER_DS-RETRY-c256.json",     256, "S-GLM-WATER_DS-RETRY", "A"),
    (f"{V2}/plans_fill/B-S-KIMI-WATER_DS-LIMIT-c128.json",    128, "S-KIMI-WATER_DS-LIMIT", "B"),
    (f"{V2}/plans_fill/C-S-DS-WATER_DS-LIMIT-c160-c192.json", 160, "S-DS-WATER_DS-LIMIT",   "C1"),
    (f"{V2}/plans_fill/C-S-DS-WATER_DS-LIMIT-c160-c192.json", 192, "S-DS-WATER_DS-LIMIT",   "C2"),
]

def log(msg):
    ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")

def main():
    log("="*70); log("fill driver start"); log("="*70)
    t_start = time.time()
    hard_deadline = t_start + 95*60   # 95min, 9:00 前要回链
    for plan, conc, sid, tag in CASES:
        remain = hard_deadline - time.time()
        if remain < 600:
            log(f"[skip] {tag} {sid} c{conc}  剩余 {remain:.0f}s 不够跑一档, 跳出")
            break
        # 若该档已落盘则跳过 (幂等, 防止重跑)
        out_json = pathlib.Path(f"{V2}/results_limit_break/{sid}/c{conc}.json")
        if out_json.exists():
            log(f"[skip] {tag} {sid} c{conc}  已落盘, 直接跳过")
            continue
        log(f"[{tag}] {sid} c{conc}  begin")
        cmd = [PY, TIER, plan, str(conc)]
        env = dict(os.environ)
        env["TIER_KEY_IDX"] = "0"
        try:
            r = subprocess.run(cmd, env=env, timeout=1800)  # 30min/tier 保险
            log(f"[{tag}] {sid} c{conc}  done rc={r.returncode} wall={time.time()-t_start:.0f}s")
        except subprocess.TimeoutExpired:
            log(f"[{tag}] {sid} c{conc}  TIMEOUT 1800s, abandoning")
            break
        except Exception as e:
            log(f"[{tag}] {sid} c{conc}  EXC {type(e).__name__}: {e}")
            break
        # 档间冷却 20s
        time.sleep(20)
    log("="*70); log(f"fill driver finish, total wall={time.time()-t_start:.0f}s"); log("="*70)

if __name__ == "__main__":
    main()
