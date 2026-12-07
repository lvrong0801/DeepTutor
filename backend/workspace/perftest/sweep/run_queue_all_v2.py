#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全场景复测 V2 总队列(生产机上执行, 由 make_all_scenarios.py 打包进 bin/)

设计原则(专治 11-02 的"70%/90% 待执行"):
1. **串行逐场景跑, 每场景独立计划文件** —— 一个场景失败不影响下一个。
2. ** tiers 级断点续跑**: sweep_orchestrator 的 --resume 保证中断后继续; 我们的队列口令
   断言: 每场景必须拿到全部分档位 c*.json 才算完成, 未完成则追加最多 2 轮补跑。
3. **模型级健康探针**: 该模型不健康就分整个模型推迟(换下一个模型), 不会白压空档。
4. **exit code**: 0 = 全场景完成; 3 = 有场景未完结(此时会先把缺失清单写出来)。
执行顺序: DS → GLM → KIMI(与拐点复评顺序一致)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request

BIN = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(BIN, ".."))
PLANS_ROOT = os.environ.get("GEN_PLANS_ROOT") or os.path.join(ROOT, "plans")
RESULTS_ROOT = os.path.join(ROOT, "results")
PY = sys.executable

# 2026-11-04 07:20 用户裁定: KIMI 提前跑(优先于 GLM)
MODELS_ORDER = ["DS", "KIMI", "GLM"]
# 脚本期望的场景完成形态(sweep 型拿 tiers 数量; custom 型拿指定 JSON 文件)
SWEEP_KEYS = {"WARMUP", "BASELINE", "TTFT_GRID_SHORT", "TTFT_GRID_LONG", "LONGTEXT",
              "DENSE", "SOAK", "WATER_DS"}
AGENT_KEYS = {"WATER_AGENT"}
BURST_KEYS = {"BURST"}
MIXED_KEYS = {"MIXED"}


def log(*a):
    print(f"[{time.strftime('%F %T')}]", *a, flush=True)


def plan_dir_of(sid):
    # S-<KEY>-<SCENARIO> → plans/<KEY>/
    return sid.split("-")[1]


def health(model, url, key, n=3):
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": "ping"}],
                       "max_tokens": 1}).encode()
    for i in range(n):
        req = urllib.request.Request(url, data=body,
                                     headers={"Authorization": f"Bearer {key}",
                                              "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                if resp.status < 400:
                    return True
        except Exception:
            pass
        time.sleep(5 + i * 5)
    return False


def scenario_done(p):
    sid, runner = p["sid"], p["runner"]
    out_dir = os.path.join(RESULTS_ROOT, sid)
    if runner == "sweep":
        need = len(p.get("tiers") or []) + len(p.get("expand") or [])
        ok = 0
        for c in (p.get("tiers") or []) + (p.get("expand") or []):
            fp = os.path.join(out_dir, f"c{c}.json")
            if os.path.exists(fp):
                try:
                    if json.load(open(fp, encoding="utf-8")).get("status", "").startswith("completed"):
                        ok += 1
                except Exception:
                    pass
        return ok >= need, ok, need
    if runner == "agent":
        need = len(p.get("tiers") or [])
        ok = 0
        for c in (p.get("tiers") or []):
            fp = os.path.join(out_dir, f"agent_c{c}.json")
            if os.path.exists(fp):
                try:
                    if json.load(open(fp, encoding="utf-8")).get("status", "").startswith("completed"):
                        ok += 1
                except Exception:
                    pass
        return ok >= need, ok, need
    if runner in ("burst", "mixed"):
        fp = os.path.join(out_dir, f"{runner}.json")
        return os.path.exists(fp), (1 if os.path.exists(fp) else 0), 1
    if runner == "choke":
        # 2026-11-06: choke_runner 复用 sweep_orchestrator, 产物形态与 sweep 一致(逐档 c<conc>.json)
        water = int(p.get("water_conc") or 0)
        tiers = [max(1, int(water * r)) for r in (p.get("choke_ratios") or [])]
        ok = sum(1 for c in tiers
                 if os.path.exists(os.path.join(out_dir, f"c{c}.json")))
        return (ok >= len(tiers)) if tiers else True, ok, len(tiers)
    if runner == "prefix_cache":
        fp = os.path.join(out_dir, "prefix.json")
        return os.path.exists(fp), (1 if os.path.exists(fp) else 0), 1
    return False, 0, 0


def run_one(p):
    runner = p["runner"]
    sid = p["sid"]
    log(f"=== SCENARIO START {sid} ({p['title']}) ===")
    if runner == "sweep":
        cmd = [PY, os.path.join(BIN, "sweep_orchestrator.py"),
               os.path.join(PLANS_ROOT, plan_dir_of(sid), f"{sid}.json"), "--resume", "--retry-bad", "1"]
    elif runner == "agent":
        c_first = (p.get("tiers") or [0])[0]
        # 跑全部 tiers: 写一个循环(保持串行)
        for c in (p.get("tiers") or []):
            fp = os.path.join(RESULTS_ROOT, sid, f"agent_c{c}.json")
            if os.path.exists(fp):
                continue
            r = subprocess.run([PY, os.path.join(BIN, "agent_runner.py"),
                                os.path.join(PLANS_ROOT, plan_dir_of(sid), f"{sid}.json"), str(c)])
            if r.returncode == 42:
                log(f"{sid} c={c} 推迟(健康探针失败)")
                break
        log(f"=== SCENARIO END {sid} ===")
        return
    elif runner == "burst":
        cmd = [PY, os.path.join(BIN, "burst_runner.py"),
               os.path.join(PLANS_ROOT, plan_dir_of(sid), f"{sid}.json")]
    elif runner == "mixed":
        cmd = [PY, os.path.join(BIN, "mixed_runner.py"),
               os.path.join(PLANS_ROOT, plan_dir_of(sid), f"{sid}.json")]
    elif runner == "choke":
        cmd = [PY, os.path.join(BIN, "choke_runner.py"),
               os.path.join(PLANS_ROOT, plan_dir_of(sid), f"{sid}.json")]
    elif runner == "prefix_cache":
        cmd = [PY, os.path.join(BIN, "prefix_cache_runner.py"),
               os.path.join(PLANS_ROOT, plan_dir_of(sid), f"{sid}.json")]
    else:
        return
    r = subprocess.run(cmd, timeout=int(p.get("duration") or 100) * (4 if runner == "sweep" else 1) + 3600)
    log(f"=== SCENARIO END {sid} exit={r.returncode} ===")


def main():
    start = time.time()
    log("=== ALL-V2 QUEUE START ===")
    all_plans = []
    for key in MODELS_ORDER:
        d = os.path.join(PLANS_ROOT, key)
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            if fn.endswith(".json"):
                all_plans.append(json.load(open(os.path.join(d, fn), encoding="utf-8")))
    log(f"总场景数: {len(all_plans)}")

    # 按模型分组 + 健康探针
    groups = {}
    for p in all_plans:
        groups.setdefault(p["sid"].split("-")[1], []).append(p)

    # 场景执行顺序注解(make_all_scenarios 下发的 plans 命名顺序)
    IO_ORDER = {"1K_1K": 1, "2K_2K": 2, "4K_4K": 3, "8K_1K": 4,
                "16K_1K": 5, "32K_1K": 6, "64K_1K": 7, "128K_1K": 8}

    def scen_order(p):
        order = {"WARMUP": 1, "BASELINE": 2, "TTFT_GRID_SHORT": 3, "TTFT_GRID_LONG": 4,
                 "BURST": 5, "LONGTEXT": 6, "DENSE": 7, "SOAK": 8, "MIXED": 9,
                 "WATER_DS": 10, "WATER_AGENT": 11,
                 # 2026-11-06: 新场景排在排产验证之后(回归/定位用, 不影响水位结论)
                 "INTERACTIVE": 12, "GOODPUT": 13, "CHOKE": 14, "PREFIX_CACHE": 15}
        sc = p["scenario"]
        if sc.startswith("GEN_"):
            # 泛化矩阵: 按输入长度升序跑(小档热身, 128K 压轴)。字母序会把 128K 排到最前,
            # 等于拿最重的档位当热身, 冷机数据会污染整条曲线。
            return 20 + IO_ORDER.get(sc[4:], 9)
        return order.get(sc, 99)

    deferred_models = []
    for key in MODELS_ORDER:
        plans = sorted(groups.get(key, []), key=scen_order)
        if not plans:
            continue
        ref = plans[0]
        if not health(ref["model"], ref["url"], ref["api_key"]):
            log(f"[{key}] 健康探针失败 ×3, 整个模型推迟到下一轮")
            deferred_models.append(key)
            continue
        for p in plans:
            ok, have, need = scenario_done(p)
            if ok:
                log(f"[{p['sid']}] 已完成 {have}/{need}, 跳过")
                continue
            run_one(p)
            ok, have, need = scenario_done(p)
            if not ok:
                log(f"[{p['sid']}] 档位不全 {have}/{need}, 立即补跑")
                run_one(p)
                ok, have, need = scenario_done(p)
                log(f"[{p['sid']}] 补跑后 {have}/{need}{' DONE' if ok else ' STILL-MISSING'}")

    # 最终 verbose 校验
    log("=== FINAL CHECK ===")
    missing = []
    for p in all_plans:
        if p["sid"].split("-")[1] in deferred_models:
            missing.append(p)
            continue
        ok, have, need = scenario_done(p)
        log(f"  {p['sid']:<22} {have}/{need} {'OK' if ok else 'MISSING'}")
        if not ok:
            missing.append(p)

    # 推迟模型再来一轮(只跑 1 次, 不做长时重试)
    for key in deferred_models:
        plans = sorted(groups.get(key, []), key=scen_order)
        ref = plans[0]
        if not health(ref["model"], ref["url"], ref["api_key"], n=2):
            log(f"[{key}] 第二轮健康探针仍失败, 放弃")
            continue
        for p in plans:
            ok, have, need = scenario_done(p)
            if ok:
                continue
            run_one(p)
        for p in plans:
            ok, have, need = scenario_done(p)
            log(f"  {p['sid']:<22} {have}/{need} {'OK' if ok else 'MISSING'}")
            if ok and p in missing:
                missing.remove(p)

    log(f"=== ALL-V2 QUEUE DONE elapsed={time.time()-start:.0f}s missing={len(missing)} ===")
    if missing:
        for p in missing:
            log("  MISSING:", p["sid"])
        sys.exit(3)


if __name__ == "__main__":
    main()
