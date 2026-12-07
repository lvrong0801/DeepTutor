# -*- coding: utf-8 -*-
"""盯 64K/128K 补跑的 6 个场景：c*.json 达到档位要求数(或 sweep 进程全退)后收口。

判完成口径: 该场景目录下 c*.json 数 >= plan.tiers 数 - 1（留一档容忍度，
最后一档 128K 可能只跑 3 档里 2 档也算大体完成）；进程全退则按现状收口。
"""
import argparse
import glob
import json
import os
import subprocess
import sys
import time

PYEXE = r"D:\A-lvrong\PythonProject\DeepTutor\.venv\Scripts\python.exe"
ROOT = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(ROOT, "logs", f"watch_regen_{time.strftime('%Y%m%d')}.log")
R_RESULTS = "/root/perftest/all_v2/results"
R_LOGS = "/root/perftest/all_v2/regen_20261107.out"

SIDS = [
    "S-DS-GEN_64K_1K", "S-DS-GEN_128K_1K",
    "S-KIMI-GEN_64K_1K", "S-KIMI-GEN_128K_1K",
    "S-GLM-GEN_64K_1K", "S-GLM-GEN_128K_1K",
]


def log(msg):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    line = f"[{time.strftime('%F %T')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def ssh(cmd, timeout=60):
    env = dict(os.environ, MSYS_NO_PATHCONV="1")
    r = subprocess.run([PYEXE, os.path.join(ROOT, "ssh_probe.py"), cmd],
                       capture_output=True, text=True, env=env, timeout=timeout)
    return r.stdout or ""


def tier_counts():
    """返回 {sid: (c_count, expected, has_summary)}"""
    out = {}
    for sid in SIDS:
        plan_path = f"/root/perftest/all_v2/plans/{sid.split('-')[1]}/{sid}.json"
        expected_raw = ssh(f"python3 -c \"import json;d=json.load(open('{plan_path}'));print(len(d.get('tiers') or []))\"")
        try:
            expected = int(expected_raw.strip().splitlines()[-1])
        except Exception:
            expected = 0
        ls = ssh(f"ls {R_RESULTS}/{sid}/ 2>/dev/null")
        c_n = sum(1 for ln in ls.splitlines()
                  if ln.startswith("c") and ln.endswith(".json") and ln[1:-5].isdigit())
        out[sid] = (c_n, expected, "sweep_summary.json" in ls)
    return out


def runners_alive():
    out = ssh("ps -eo cmd | grep sweep_orchestrator | grep -v grep | wc -l")
    try:
        return int(out.strip().splitlines()[-1]) > 0
    except Exception:
        return False


def closeout():
    log("触发收口 closeout_all_v2.py --now")
    env = dict(os.environ, MSYS_NO_PATHCONV="1")
    r = subprocess.run([PYEXE, os.path.join(ROOT, "closeout_all_v2.py"), "--now"],
                       capture_output=True, text=True, env=env, timeout=900)
    log("收口输出尾:\n" + (r.stdout or "")[-1200:])
    return r.returncode


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=int, default=300)
    ap.add_argument("--max-min", type=int, default=240)
    a = ap.parse_args()
    deadline = time.time() + a.max_min * 60
    log(f"=== WATCH REGEN-64K START interval={a.interval}s max={a.max_min}min sids={len(SIDS)} ===")
    seen_done = set()
    while time.time() < deadline:
        counts = tier_counts()
        alive = runners_alive()
        parts = []
        for sid, (c_n, exp, has_sum) in counts.items():
            mark = "✓" if c_n >= max(1, exp - 1) else "…"
            if c_n >= max(1, exp - 1) and sid not in seen_done:
                seen_done.add(sid)
                log(f"  {sid} 达标 {c_n}/{exp}")
            parts.append(f"{sid.split('-', 1)[1]}={c_n}/{exp}{mark}{'!' if not alive and c_n < exp else ''}")
        log(f"alive={alive} | " + " | ".join(parts))
        # 全部达标 or 进程全退
        if all(c_n >= max(1, exp - 1) for c_n, exp, _ in counts.values()):
            log("6 个场景全部达标")
            return closeout()
        if not alive:
            log("sweep 进程全部退出")
            return closeout()
        time.sleep(a.interval)
    log("超时未结束")
    return 3


if __name__ == "__main__":
    sys.exit(main())
