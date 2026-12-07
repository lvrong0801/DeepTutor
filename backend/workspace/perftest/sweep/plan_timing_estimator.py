#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跑批时长预算器（回答"这些档位时长会不会太长"，跑完再用实测 wall_s 回标）

用法:
    python plan_timing_estimator.py --plans bundle_gen_plans/plans
    python plan_timing_estimator.py --plans bundle_gen_plans/plans --budget 240

时长模型（2026-11-06 用 c=4 冒烟实测标定，见 CALIB）:
    L      = 单请求端到端时延 ≈ in/P_single + out/D_single          （低载，无争抢）
    t_run  = max(ceil(N/c) * L,  N * out / min(D_sat, c * D_single)) （后项是饱和吞吐下限）
    t_point= t_run + cooldown

为什么取 max:
    低并发时后端不饱和，请求串行排队占主导（前项）；高并发时后端见顶，
    再多的并发只是排队，时长由总 token 数 ÷ 饱和吞吐决定（后项）。
    早期的"按 1.5s/请求"估法把 1024 token 的输出当成 1.5 秒，低估 10 倍以上。

模型参数不在这里重复维护 —— 统一取 io_profiles.MODEL_SPEED（与 requests_for 的
预算裁剪同源，避免两处标定漂移）:
    DS : TTFT 241ms/4016tok → P≈16.6k tok/s；TPOT 3.05ms → D≈328 tok/s
    GLM: TTFT 312ms/1022tok → P≈3.3k  tok/s；TPOT 8.28ms → D≈121 tok/s
    KIMI: 无冒烟实测，按历史水位档反推（保守估计，误差可能 ±40%）
饱和吞吐 D_sat 取历史 WATER 档的最高输出吞吐: DS 8864 / GLM 5610 / KIMI 4627 tok/s。
"""
from __future__ import annotations

import argparse
import glob
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from io_profiles import MODEL_SPEED, POINT_BUDGET_S, est_single_s, requests_for  # noqa: E402

COOLDOWN_S = 15


def point_seconds(key, in_tok, out_tok, conc, n_req):
    P, D, D_sat = MODEL_SPEED[key]["p_single"], MODEL_SPEED[key]["d_single"], MODEL_SPEED[key]["d_sat"]
    L = est_single_s(key, in_tok, out_tok) or (in_tok / P + out_tok / D)
    by_queue = math.ceil(n_req / conc) * L
    d_eff = min(D_sat, conc * D)
    by_throughput = n_req * out_tok / d_eff
    return max(by_queue, by_throughput), L


def fmt(s):
    return f"{s / 60:.1f}min" if s >= 90 else f"{s:.0f}s"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plans", default="bundle_gen_plans/plans")
    ap.add_argument("--budget", type=float, default=240, help="单点时长预算(秒)，超过则标红")
    ap.add_argument("--json-out", default="")
    a = ap.parse_args()

    rows = []
    for pf in sorted(glob.glob(os.path.join(a.plans, "*", "*.json"))):
        key = os.path.basename(os.path.dirname(pf))
        plan = json.load(open(pf, encoding="utf-8"))
        in_tok = int(plan.get("io_in_tok") or plan.get("io_in_tok_target") or 1024)
        out_tok = int(plan.get("io_out_tok") or 1024)
        for c in plan["tiers"]:
            n = requests_for(in_tok, c, out_tok, key)
            sec, L = point_seconds(key, in_tok, out_tok, c, n)
            rows.append({"key": key, "io": plan["io_profile"], "conc": c, "n": n,
                         "single_s": round(L, 1), "run_s": round(sec, 1),
                         "point_s": round(sec + COOLDOWN_S, 1),
                         "over": (sec + COOLDOWN_S) > a.budget})

    # 明细
    print(f"{'模型':<5}{'IO档':>9}{'并发':>6}{'请求':>6}{'单请求':>8}{'本档':>8}")
    for r in rows:
        flag = "  ← 超预算" if r["over"] else ""
        if r["over"] or r["conc"] in (1, max(x["conc"] for x in rows if x["key"] == r["key"])):
            print(f"{r['key']:<5}{r['io']:>9}{r['conc']:>6}{r['n']:>6}"
                  f"{r['single_s']:>7.1f}s{fmt(r['point_s']):>9}{flag}")

    print("\n按模型 × IO 档汇总（点数 / 最长单点 / 该档合计）:")
    total_all = 0.0
    per_model = {}
    for key in ("DS", "GLM", "KIMI"):
        io_list = sorted({r["io"] for r in rows if r["key"] == key})
        subtotal = 0.0
        print(f"\n  [{key}]")
        for io in io_list:
            rs = [r for r in rows if r["key"] == key and r["io"] == io]
            s = sum(r["point_s"] for r in rs)
            mx = max(rs, key=lambda r: r["point_s"])
            subtotal += s
            print(f"    {io:<9} {len(rs):>2}点  最长 {fmt(mx['point_s']):>7} (c={mx['conc']})   "
                  f"合计 {fmt(s):>7}")
        per_model[key] = subtotal
        total_all += subtotal
        print(f"    {'小计':<9} {fmt(subtotal)}")

    over = [r for r in rows if r["over"]]
    print(f"\n合计 {len(rows)} 点，预估 {total_all / 3600:.1f} 小时 "
          f"（含每点 {COOLDOWN_S}s cooldown，不含进程启动/重试开销）")
    if over:
        print(f"超 {a.budget:.0f}s 预算的点 {len(over)} 个（占 {len(over) / len(rows):.0%}）:")
        for r in sorted(over, key=lambda x: -x["point_s"])[:12]:
            print(f"  {r['key']:<5}{r['io']:>9} c={r['conc']:<4} N={r['n']:<4} "
                  f"单请求 {r['single_s']}s → {fmt(r['point_s'])}")

    if a.json_out:
        json.dump({"rows": rows, "per_model_s": per_model, "total_s": round(total_all, 1),
                   "budget_s": a.budget},
                  open(a.json_out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("明细 →", a.json_out)


if __name__ == "__main__":
    main()
