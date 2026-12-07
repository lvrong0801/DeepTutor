#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""KIMI_PRO (Kimi-K3.1-Pro) 20 场景串行队列驱动 (压测机上跑)

按以下顺序扫 plans/KIMI_PRO/*.json, 逐 plan / 逐 tier 串行执行:
  链路预演 -> 全量主批 -> 撞墙复核 (CHOKE 最后)

执行顺序 (scen_order):
   1 BASELINE /  2 WARMUP /  3 TTFT_GRID_SHORT    <- 链路预演 (最短 3 个, 任一失败立即退出)
   4 TTFT_GRID_LONG
   5 LONGTEXT
   6 GEN_1K_1K ... GEN_128K_1K                    <- 泛化矩阵 8 份
   7 SOAK / 8 MIXED / 9 WATER_DS / 10 WATER_AGENT / 11 BURST / 12 PREFIX_CACHE
  13 CHOKE                                        <- 撞墙复核, needs_review_after_limit_break=True

模式:
  python kimi_pro_runner.py --phase sanity   # 只跑前三 (BASELINE/WARMUP/TTFT_GRID_SHORT)
  python kimi_pro_runner.py --phase main     # 跳过 sanity 已 done, 跑剩余
  python kimi_pro_runner.py --phase all      # 全跑 (含 sanity)
  python kimi_pro_runner.py --phase choke    # 只跑 CHOKE 复核

失败容忍: 单档失败记录到 run.fails.json, 继续往下; 不阻塞其它 plan.
看门狗约定: 主批循环每次迭代开始前, count 进程内 PID 还在则继续; 调用方
            负责 nohup + log tail 监控 (本脚本不写心跳文件, 看门狗只盯
            pid + log heartbeat, 见 perftest 红线 4).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import traceback

ROOT = "/root/perftest/all_v2"
PLANS_DIR = os.path.join(ROOT, "plans", "KIMI_PRO")
TIER_RUNNER = os.path.join(ROOT, "bin", "tier_runner.py")
AGENT_RUNNER = os.path.join(ROOT, "bin", "agent_runner.py")
BURST_RUNNER = os.path.join(ROOT, "bin", "burst_runner.py")
MIXED_RUNNER = os.path.join(ROOT, "bin", "mixed_runner.py")
CHOKE_RUNNER = os.path.join(ROOT, "bin", "choke_runner.py")
PREFIX_RUNNER = os.path.join(ROOT, "bin", "prefix_cache_runner.py")
PY = "/root/perftest/venv-evalscope/bin/python"  # 2026-11-15 实测: 真正的 evalscope venv

LOG_DIR = os.path.join(ROOT, "results_kimi_pro_v2")
LOG = os.path.join(LOG_DIR, "kimi_pro_queue.log")
FAILS = os.path.join(LOG_DIR, "kimi_pro_queue.fails.json")
ABORT_SENTINEL = os.path.join(LOG_DIR, "_ABORTED")

# 场景执行顺序
ORDER = [
    # phase=sanity (3 个最短, 验证链路)
    ("S-KIMI_PRO-BASELINE", 1),
    ("S-KIMI_PRO-WARMUP", 2),
    ("S-KIMI_PRO-TTFT_GRID_SHORT", 3),
    # phase=main
    ("S-KIMI_PRO-TTFT_GRID_LONG", 4),
    ("S-KIMI_PRO-LONGTEXT", 5),
    # GEN 矩阵按输入长度升序
    ("S-KIMI_PRO-GEN_1K_1K", 6),
    ("S-KIMI_PRO-GEN_2K_2K", 7),
    ("S-KIMI_PRO-GEN_4K_4K", 8),
    ("S-KIMI_PRO-GEN_8K_1K", 9),
    ("S-KIMI_PRO-GEN_16K_1K", 10),
    ("S-KIMI_PRO-GEN_32K_1K", 11),
    ("S-KIMI_PRO-GEN_64K_1K", 12),
    ("S-KIMI_PRO-GEN_128K_1K", 13),
    # 长稳 + 水位 + 突发 + 缓存
    ("S-KIMI_PRO-SOAK", 14),
    ("S-KIMI_PRO-MIXED", 15),
    ("S-KIMI_PRO-WATER_DS", 16),
    ("S-KIMI_PRO-WATER_AGENT", 17),
    ("S-KIMI_PRO-BURST", 18),
    ("S-KIMI_PRO-PREFIX_CACHE", 19),
    # 撞墙复核放最后
    ("S-KIMI_PRO-CHOKE", 20),
]

SANITY_SIDS = {"S-KIMI_PRO-BASELINE", "S-KIMI_PRO-WARMUP", "S-KIMI_PRO-TTFT_GRID_SHORT"}
CHOKE_SID = "S-KIMI_PRO-CHOKE"


def log(*a):
    line = f"[{time.strftime('%F %T')}] " + " ".join(str(x) for x in a)
    print(line, flush=True)
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def aborted() -> bool:
    return os.path.exists(ABORT_SENTINEL)


def scenario_done(plan: dict) -> tuple[bool, int, int]:
    """沿用 run_queue_all_v2.py 的判定口径: sweep 看 c*.json, agent 看 agent_c*.json,
    burst/mixed 看 <runner>.json, choke/prefix_cache 看 <runner>.json"""
    sid = plan["sid"]
    runner = plan["runner"]
    out_dir = os.path.join(plan["outputs_dir"], sid)

    if runner == "sweep":
        need = len(plan.get("tiers") or [])
        ok = 0
        for c in (plan.get("tiers") or []):
            fp = os.path.join(out_dir, f"c{c}.json")
            if os.path.exists(fp):
                try:
                    if json.load(open(fp)).get("status", "").startswith("completed"):
                        ok += 1
                except Exception:
                    pass
        return ok >= need and need > 0, ok, need

    if runner == "agent":
        need = len(plan.get("tiers") or [])
        ok = 0
        for c in (plan.get("tiers") or []):
            fp = os.path.join(out_dir, f"agent_c{c}.json")
            if os.path.exists(fp):
                try:
                    if json.load(open(fp)).get("status", "").startswith("completed"):
                        ok += 1
                except Exception:
                    pass
        return ok >= need and need > 0, ok, need

    if runner in ("burst", "mixed", "choke", "prefix_cache"):
        fp = os.path.join(out_dir, f"{runner}.json")
        return os.path.exists(fp), (1 if os.path.exists(fp) else 0), 1

    return False, 0, 0


def run_one_tier(plan_fp: str, plan: dict, conc: int, tag: str = "kimi_pro") -> tuple[int, str]:
    """单档 sweep tier; 返回 (rc, tail_str)"""
    timeout = int(plan.get("duration") or 100) * 4 + 3600
    try:
        p = subprocess.run(
            [PY, TIER_RUNNER, plan_fp, str(conc), tag],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=timeout, text=True, encoding="utf-8", errors="replace",
        )
        tail = "\n".join((p.stdout or "").strip().splitlines()[-8:])
        return p.returncode, tail
    except subprocess.TimeoutExpired:
        return -9, f"TIMEOUT after {timeout}s"
    except Exception as e:
        return -1, f"EXC {e}\n{traceback.format_exc(limit=3)}"


def run_agent_tier(plan_fp: str, plan: dict, conc: int) -> tuple[int, str]:
    timeout = int(plan.get("duration") or 100) + 1800
    try:
        p = subprocess.run(
            [PY, AGENT_RUNNER, plan_fp, str(conc)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=timeout, text=True, encoding="utf-8", errors="replace",
        )
        tail = "\n".join((p.stdout or "").strip().splitlines()[-8:])
        return p.returncode, tail
    except subprocess.TimeoutExpired:
        return -9, f"TIMEOUT after {timeout}s"
    except Exception as e:
        return -1, f"EXC {e}"


def run_whole_plan(plan_fp: str, plan: dict, runner_path: str, label: str) -> tuple[int, str]:
    """对 burst/mixed/choke/prefix_cache 一次性跑整个 plan 的 runner"""
    timeout = int(plan.get("duration") or 100) * 4 + 3600
    try:
        p = subprocess.run(
            [PY, runner_path, plan_fp],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=timeout, text=True, encoding="utf-8", errors="replace",
        )
        tail = "\n".join((p.stdout or "").strip().splitlines()[-15:])
        return p.returncode, tail
    except subprocess.TimeoutExpired:
        return -9, f"TIMEOUT after {timeout}s"
    except Exception as e:
        return -1, f"EXC {e}"


def execute_plan(plan_fp: str, phase_tag: str, fails: list):
    """执行单个 plan, 按 runner 类型分支"""
    sid = os.path.basename(plan_fp).replace(".json", "")
    try:
        plan = json.load(open(plan_fp, encoding="utf-8"))
    except Exception as e:
        log(f"!! 读 plan 失败 {plan_fp}: {e}")
        fails.append({"plan": plan_fp, "tier": None, "err": f"read plan: {e}"})
        return

    runner = plan.get("runner")
    title = plan.get("title", "")
    tiers = plan.get("tiers") or []
    log(f"=== PLAN START {sid}  runner={runner}  tiers={tiers}  title={title}")

    if aborted():
        log(f"  !! 发现 _ABORTED 哨兵, 跳过 {sid}")
        return

    if runner == "sweep":
        for conc in tiers:
            tier_fp = os.path.join(plan["outputs_dir"], sid, f"c{conc}.json")
            if os.path.exists(tier_fp):
                try:
                    if json.load(open(tier_fp)).get("status", "").startswith("completed"):
                        log(f"  -- {sid} c={conc} 已 done, 跳过")
                        continue
                except Exception:
                    pass
            t0 = time.time()
            log(f"  -> {sid} c={conc} start")
            rc, tail = run_one_tier(plan_fp, plan, conc, tag=phase_tag)
            dt = time.time() - t0
            log(f"  <- {sid} c={conc} rc={rc} 用时 {dt:.0f}s")
            for line in tail.splitlines():
                log("     | " + line)
            if rc != 0:
                fails.append({"plan": plan_fp, "tier": conc, "err": f"rc={rc}", "tail": tail})

    elif runner == "agent":
        for conc in tiers:
            tier_fp = os.path.join(plan["outputs_dir"], sid, f"agent_c{conc}.json")
            if os.path.exists(tier_fp):
                try:
                    if json.load(open(tier_fp)).get("status", "").startswith("completed"):
                        log(f"  -- {sid} agent_c={conc} 已 done, 跳过")
                        continue
                except Exception:
                    pass
            t0 = time.time()
            log(f"  -> {sid} agent c={conc} start")
            rc, tail = run_agent_tier(plan_fp, plan, conc)
            dt = time.time() - t0
            log(f"  <- {sid} agent c={conc} rc={rc} 用时 {dt:.0f}s")
            for line in tail.splitlines():
                log("     | " + line)
            if rc != 0:
                fails.append({"plan": plan_fp, "tier": conc, "err": f"rc={rc}", "tail": tail})

    elif runner == "burst":
        t0 = time.time()
        log(f"  -> {sid} BURST start")
        rc, tail = run_whole_plan(plan_fp, plan, BURST_RUNNER, "burst")
        dt = time.time() - t0
        log(f"  <- {sid} BURST rc={rc} 用时 {dt:.0f}s")
        for line in tail.splitlines():
            log("     | " + line)
        if rc != 0:
            fails.append({"plan": plan_fp, "tier": None, "err": f"rc={rc}", "tail": tail})

    elif runner == "mixed":
        t0 = time.time()
        log(f"  -> {sid} MIXED start")
        rc, tail = run_whole_plan(plan_fp, plan, MIXED_RUNNER, "mixed")
        dt = time.time() - t0
        log(f"  <- {sid} MIXED rc={rc} 用时 {dt:.0f}s")
        for line in tail.splitlines():
            log("     | " + line)
        if rc != 0:
            fails.append({"plan": plan_fp, "tier": None, "err": f"rc={rc}", "tail": tail})

    elif runner == "choke":
        # 撞墙复核: 挂 needs_review_after_limit_break=true 的 plan
        # 本轮 (2026-11-15) 已实测回填 (128,200) 到 creds, 通过 human_review
        # 但 choke_ratios=[1.2,1.4,1.6] 中 1.6 档 = 205 > cap=200, 守卫在 choke_runner
        # 内部跳过. 这里直接调用, 由 choke_runner 自行判定档位.
        t0 = time.time()
        log(f"  -> {sid} CHOKE start (ratios={plan.get('choke_ratios')})")
        rc, tail = run_whole_plan(plan_fp, plan, CHOKE_RUNNER, "choke")
        dt = time.time() - t0
        log(f"  <- {sid} CHOKE rc={rc} 用时 {dt:.0f}s")
        for line in tail.splitlines():
            log("     | " + line)
        if rc != 0:
            fails.append({"plan": plan_fp, "tier": None, "err": f"rc={rc}", "tail": tail})

    elif runner == "prefix_cache":
        t0 = time.time()
        log(f"  -> {sid} PREFIX_CACHE start")
        rc, tail = run_whole_plan(plan_fp, plan, PREFIX_RUNNER, "prefix_cache")
        dt = time.time() - t0
        log(f"  <- {sid} PREFIX_CACHE rc={rc} 用时 {dt:.0f}s")
        for line in tail.splitlines():
            log("     | " + line)
        if rc != 0:
            fails.append({"plan": plan_fp, "tier": None, "err": f"rc={rc}", "tail": tail})

    else:
        log(f"  !! {sid} 未知 runner={runner}, 跳过")
        fails.append({"plan": plan_fp, "tier": None, "err": f"unknown runner {runner}"})

    log(f"=== PLAN END {sid}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=["sanity", "main", "choke", "all"], default="all")
    args = ap.parse_args()

    log("=== KIMI_PRO QUEUE START === phase=" + args.phase)

    # 加载所有 plan
    plan_files = {}
    for fn in sorted(os.listdir(PLANS_DIR)):
        if fn.endswith(".json"):
            plan_files[fn[:-5]] = os.path.join(PLANS_DIR, fn)
    log(f"plans/{'KIMI_PRO'}/ 下共 {len(plan_files)} 份 plan")

    # 过滤 LIMIT plan (limit_break 用过的两份, 不属于本次全量)
    plan_files = {k: v for k, v in plan_files.items() if not k.endswith("-LIMIT")}
    log(f"过滤 *-LIMIT 后 {len(plan_files)} 份 plan")

    # 按 ORDER 排序
    order_map = dict(ORDER)
    def key_fn(item):
        sid, fp = item
        return order_map.get(sid, 999)
    sorted_plans = sorted(plan_files.items(), key=key_fn)

    # 按 phase 过滤
    if args.phase == "sanity":
        sorted_plans = [(s, f) for s, f in sorted_plans if s in SANITY_SIDS]
    elif args.phase == "main":
        sorted_plans = [(s, f) for s, f in sorted_plans if s not in SANITY_SIDS and s != CHOKE_SID]
    elif args.phase == "choke":
        sorted_plans = [(s, f) for s, f in sorted_plans if s == CHOKE_SID]
    # all: 全部

    log(f"phase={args.phase}  将跑 {len(sorted_plans)} 个 plan")
    fails = []
    start = time.time()

    for sid, fp in sorted_plans:
        if aborted():
            log(f"! 检测到 _ABORTED, 终止队列 (已完成 {len([f for f in fails])} 失败)")
            break
        execute_plan(fp, args.phase, fails)

    # 写失败清单
    os.makedirs(LOG_DIR, exist_ok=True)
    with open(FAILS, "w", encoding="utf-8") as f:
        json.dump(fails, f, ensure_ascii=False, indent=1)

    elapsed = time.time() - start
    log(f"=== KIMI_PRO QUEUE DONE elapsed={elapsed:.0f}s fails={len(fails)} ===")
    if fails:
        log(f"失败清单见 {FAILS}")
        for f in fails[:10]:
            log(f"  FAIL {f.get('plan')} tier={f.get('tier')} err={f.get('err')}")
    return 0 if not fails else 3


if __name__ == "__main__":
    sys.exit(main())
