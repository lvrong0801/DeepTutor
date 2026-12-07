#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""2026-11-10 复测 plan 生成器（KIMI + DS 双模型 · 差量档位）

输入:
    bundle_gen_plans/plans/<KEY>/S-<KEY>-GEN_<IO>.json   （老 plan,含 url/api_key 等)
输出:
    bundle_night2/plans/<KEY>/S-<KEY>-GEN_<IO>.json     （新 plan,只含差量档位)
    bundle_night2/plans/<KEY>/S-<KEY>-GEN_<IO>.rerun.json  元数据:新档 vs 老档
    bundle_night2/night2_summary.json

档位来源（io_profiles.night2_ladder）:
    rerun = NIGHT2_RERUN_LOW[key].get(io)  重跑老档（离群）
    add   = NIGHT2_LADDER[io][0|1]         爬到的高档

另：若 rerun/add 均空 → 跳过这个 plan（不生成)。
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import io_profiles as IO  # noqa: E402

OLD_PLANS = os.path.join(HERE, "bundle_gen_plans", "plans")
OUT_ROOT_DEFAULT = os.path.join(HERE, "bundle_night2")

MODEL_KEYS = ["KIMI", "DS"]     # 今晚只跑这两个
IO_IDS = [p["id"] for p in IO.IO_PROFILES]


def night2_tiers(key, io_id, existing):
    """老 plan 已有档位 + night2 新增 + 重跑合并去重.返回 (tiers, rerun, add)"""
    rerun, add = IO.night2_ladder(key, io_id)
    new = sorted((set(rerun) | set(add)) - set())  # 全部由 night2 控制
    return sorted(new), rerun, add


def build(out_root):
    rows = []
    for key in MODEL_KEYS:
        src_dir = os.path.join(OLD_PLANS, key)
        dst_dir = os.path.join(out_root, "plans", key)
        os.makedirs(dst_dir, exist_ok=True)
        if not os.path.isdir(src_dir):
            print(f"!! 缺老 plan 目录 {src_dir}")
            continue
        for io_id in IO_IDS:
            src_fp = os.path.join(src_dir, f"S-{key}-GEN_{io_id}.json")
            if not os.path.exists(src_fp):
                continue
            old = json.load(open(src_fp, encoding="utf-8"))
            tiers, rerun, add = night2_tiers(key, io_id, old.get("tiers") or [])
            if not tiers:
                continue
            plan = copy.deepcopy(old)
            plan["tiers"] = tiers
            # 2026-11-10 输出到独立目录,不与 11-07 老结果混(老 c2/c10/c11 离群档保留作对照)
            plan["outputs_dir"] = "/root/perftest/all_v2/results_night2_20261110"
            # 138K duration 长一些(沿用 make_gen_matrix.py 的 window_for 规则)
            new_sid_suffix = f"night2_{time.strftime('%Y%m%d')}"
            # 关键:保留 sid,让 tier_runner 落地时跟老数据并到同一目录
            # 但 plan.json 文件名加 _night2 后缀,避免覆盖老 plan
            plan["night2"] = {
                "generated_at": time.strftime("%F %T"),
                "date_suffix": new_sid_suffix,
                "rerun_low": rerun,
                "add_high": add,
                "orig_tiers": old.get("tiers"),
            }
            dst_fp = os.path.join(dst_dir, f"S-{key}-GEN_{io_id}_night2.json")
            json.dump(plan, open(dst_fp, "w", encoding="utf-8"),
                      ensure_ascii=False, indent=1)
            rows.append({"key": key, "io": io_id, "tiers": tiers,
                         "rerun": rerun, "add": add, "plan": dst_fp})

    summary = {"generated_at": time.strftime("%F %T"),
               "models": MODEL_KEYS,
               "rows": rows,
               "total_plans": len(rows),
               "total_points": sum(len(r["tiers"]) for r in rows)}
    json.dump(summary, open(os.path.join(out_root, "night2_summary.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    return summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=OUT_ROOT_DEFAULT)
    args = ap.parse_args()
    out_root = os.path.abspath(args.out)
    os.makedirs(out_root, exist_ok=True)
    s = build(out_root)
    print(f"共生成 {s['total_plans']} 个 night2 plan,合计 {s['total_points']} 个数据点")
    for r in s["rows"]:
        print(f"  [{r['key']:>4}] {r['io']:>9}  tiers={r['tiers']}  rerun={r['rerun']} add={r['add']}")


if __name__ == "__main__":
    main()
