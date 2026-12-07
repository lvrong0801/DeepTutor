#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""night2 串行队列 runner(压测机上跑)

按 KIMI -> DS 顺序扫 NIGHT2_ROOT/plans/<KEY>/*_night2.json
每个 plan 顺序跑 tiers,上一个 tier 跑完才进下一个。
单档失败不阻塞,记录到 fail list 末尾,继续往下。
所有输出落 run.log, 失败清单落 run.fails.json
"""
import json
import os
import subprocess
import sys
import time
import traceback

NIGHT2_ROOT = "/root/perftest/all_v2/night2_20261110"
TIER_RUNNER = "/root/perftest/all_v2/bin/tier_runner.py"
PY = "/root/perftest/server_bundle_scenarios/.venv/bin/python"  # 压测机专用 venv,含 evalscope
LOG = os.path.join(NIGHT2_ROOT, "run.log")
FAILS = os.path.join(NIGHT2_ROOT, "run.fails.json")


def log(*a):
    line = f"[{time.strftime('%F %T')}] " + " ".join(str(x) for x in a)
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def main():
    order = ["KIMI", "DS"]
    plans = []
    for key in order:
        d = os.path.join(NIGHT2_ROOT, "plans", key)
        if not os.path.isdir(d):
            log(f"!! 缺 plan 目录 {d}")
            continue
        for fn in sorted(os.listdir(d)):
            if fn.endswith("_night2.json"):
                plans.append(os.path.join(d, fn))
    log(f"共 {len(plans)} 个 night2 plan")
    fails = []
    for plan_fp in plans:
        sid = os.path.basename(plan_fp).replace(".json", "")
        try:
            plan = json.load(open(plan_fp, encoding="utf-8"))
        except Exception as e:
            log(f"!! 读 plan 失败 {plan_fp}: {e}")
            fails.append({"plan": plan_fp, "tier": None, "err": f"read plan: {e}"})
            continue
        tiers = plan.get("tiers") or []
        log(f"== {sid}  tiers={tiers}")
        for conc in tiers:
            t0 = time.time()
            log(f"  -> {sid} c={conc} start")
            try:
                p = subprocess.run(
                    [PY, TIER_RUNNER, plan_fp, str(conc), "night2"],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    timeout=3600, text=True, encoding="utf-8", errors="replace",
                )
                dt = time.time() - t0
                tail = (p.stdout or "").strip().splitlines()[-8:]
                log(f"  <- {sid} c={conc} rc={p.returncode} 用时 {dt:.0f}s")
                for line in tail:
                    log("     | " + line)
                if p.returncode != 0:
                    fails.append({"plan": plan_fp, "tier": conc, "err": f"rc={p.returncode}",
                                  "tail": tail})
            except subprocess.TimeoutExpired:
                log(f"  !! {sid} c={conc} TIMEOUT")
                fails.append({"plan": plan_fp, "tier": conc, "err": "timeout"})
            except Exception as e:
                log(f"  !! {sid} c={conc} EXC {e}")
                traceback.print_exc()
                fails.append({"plan": plan_fp, "tier": conc, "err": str(e)})
    with open(FAILS, "w", encoding="utf-8") as f:
        json.dump(fails, f, ensure_ascii=False, indent=1)
    log(f"全部结束。失败 {len(fails)} 项,清单见 {FAILS}")


if __name__ == "__main__":
    main()
