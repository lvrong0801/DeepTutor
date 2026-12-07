#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""K3.1-Pro 报告覆盖度自检
1. 用 K3 实跑结果跑一遍 client_report.collect/collect_ops, 看 client_report.py 能识别出哪些章节
2. 列出 K3.1-Pro 已注册的 20 条, _MAPPING 到 §4 GEN 矩阵 8 档 + §7 生产形态 5 场景,
   缺失/多余的立刻报出
"""
from __future__ import annotations
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SWEEP = os.path.join(HERE, "..", "..", "sweep")
sys.path.insert(0, SWEEP)
from client_report import collect, collect_ops  # noqa: E402

K3_RESULTS = os.path.join(SWEEP, "results_all_v2_20261107")
PRO_PLANS_DIR = os.path.join(HERE, "plans")

EXPECT_GEN = ["1K_1K", "2K_2K", "4K_4K", "8K_1K", "16K_1K", "32K_1K", "64K_1K", "128K_1K"]
EXPECT_OPS = ["SOAK", "MIXED", "WATER_DS", "WATER_AGENT", "LONGTEXT"]
EXPECT_AUX = ["WARMUP", "BASELINE", "TTFT_GRID_SHORT", "TTFT_GRID_LONG",
              "BURST", "LONGTEXT", "PREFIX_CACHE"]


def main():
    print("=" * 70)
    print("Step 1  K3 (实跑基线) 通过 client_report.collect/collect_ops 能识别哪些章节")
    print("=" * 70)
    data = collect(K3_RESULTS, "KIMI", extra_roots=[])
    ops_list = collect_ops(K3_RESULTS, "KIMI", extra_roots=[])
    ops_sids = sorted([o["sid"] for o in ops_list])
    print(f"  泛化矩阵 GEN  {len(data)} 档  {sorted(data.keys())}")
    print(f"  §7 生产形态   {len(ops_list)} 场景  {ops_sids}")
    print()
    miss_gen = [g for g in EXPECT_GEN if g not in data]
    miss_ops = [o for o in EXPECT_OPS if o not in ops_sids]
    print(f"  K3 缺 GEN 档: {miss_gen or '(无 ✔)'}")
    print(f"  K3 缺 §7 场景: {miss_ops or '(无 ✔)'}")

    print()
    print("=" * 70)
    print("Step 2  K3.1-Pro 已注册的 20 份 plan 是否覆盖 client_report 所需")
    print("=" * 70)
    plan_files = sorted(os.listdir(PRO_PLANS_DIR))
    plan_sids = []
    for fn in plan_files:
        if fn.endswith(".json"):
            d = json.load(open(os.path.join(PRO_PLANS_DIR, fn), encoding="utf-8"))
            plan_sids.append(d["sid"])
    print(f"  已注册 plan: {len(plan_sids)} 份")

    # 把 sid 转回 scenario key
    plans_by_scen = {}
    for fp, sid in zip(plan_files, plan_sids):
        d = json.load(open(os.path.join(PRO_PLANS_DIR, fp), encoding="utf-8"))
        plans_by_scen[d["scenario"]] = sid

    # GEN 8 档检查
    miss_gen_pro = []
    for io in EXPECT_GEN:
        key = f"GEN_{io}"
        if key not in plans_by_scen:
            miss_gen_pro.append(key)
    print(f"  K3.1-Pro 缺 GEN 档: {miss_gen_pro or '(无 ✔)'}")

    # §7 5 场景检查
    miss_ops_pro = [o for o in EXPECT_OPS if o not in plans_by_scen]
    print(f"  K3.1-Pro 缺 §7 场景: {miss_ops_pro or '(无 ✔)'}")

    # 辅助场景 (报告 §2 参照, 不在 §4/§7 主体)
    aux_all = ["WARMUP", "BASELINE", "TTFT_GRID_SHORT", "TTFT_GRID_LONG",
               "BURST", "PREFIX_CACHE"]
    miss_aux_pro = [o for o in aux_all if o not in plans_by_scen]
    print(f"  K3.1-Pro 缺辅助场景: {miss_aux_pro or '(无 ✔)'}")

    # 多余 (CHOKE 之类)
    used = set([f"GEN_{io}" for io in EXPECT_GEN]) | set(EXPECT_OPS) | set(aux_all)
    extra_pro = [s for s in plans_by_scen if s not in used]
    print(f"  K3.1-Pro 多出场景: {extra_pro or '(无)'}")

    print()
    print("=" * 70)
    print("Step 3  跑完后 client_report.py 扫描命令演示")
    print("=" * 70)
    print("""
    cd backend/workspace/perftest/sweep
    python client_report.py \\
        --models KIMI_PRO \\
        --results results_kimi_pro_v2 \\
        --meta report_meta_kimi_pro.json \\
        --out "C:\\\\Users\\\\huawei\\\\Desktop\\\\性能测试报告\\\\性能测试报告_KIMI_PRO_YYYYMMDD" \\
        --format both

    # 这一命令产出: report_KIMI_PRO.html / report_KIMI_PRO.docx
    # 章节结构 = report_KIMI.html (§1 对象环境 / §2 方法 / §4 矩阵 / §5 SLO / §6 承载 / §7 长稳 / §8 结论 / §9 附录)
    # 只要上面 Step 2 无 '缺', §4/§5/§6/§7 必然全套出现
    """)

    ok = not (miss_gen_pro or miss_ops_pro or miss_aux_pro)
    print(f"== 自检 == {'PASS ✔ K3.1-Pro 全集覆盖完整' if ok else 'FAIL ✘ 有缺漏'}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
