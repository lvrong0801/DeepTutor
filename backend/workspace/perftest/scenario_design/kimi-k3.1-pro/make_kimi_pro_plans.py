#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Kimi-K3.1-Pro 全场景复测计划生成器
   —— 从 sweep/plans/KIMI/ 19 份计划逐字复制 + 5 处定向改写 + 3 处手工补档

改写规则(与 KIMI 复测的差异点):
  1. sid/scenario/model_key 前缀            KIMI      -> KIMI_PRO
  2. 网关模型ID  model                      Kimi-K3   -> Kimi-K3.1-Pro
  3. outputs_dir                            /root/perftest/all_v2/results
                                            -> /root/perftest/all_v2/results_kimi_pro_v2
  4. prompt_file(GEN 8 档用到)              KIMI_<IO>.txt -> KIMI_PRO_<IO>.txt
  5. title 前缀                             泛化矩阵 ...  (内容体保留以与 K3 报告对版)

这 4 处之外 JSON 里其余字段 (tiers/duration/max_tokens/prompt/think_time/水位档
30/70/90%/per_key_limit=64/单池3key 池) 全部逐字保留——
**先与 Kimi-K3 同池假设跑一轮**, 是 2026-11-12 用户钦定口径;
等 limit_break 撞线回填 CONC_LIMITS["KIMI_PRO"] 后, 再按实测水位重排档位。

以下 3 项需要**手工补写**, 本脚本生成后由人工补进同目录 plans/:
  * S-KIMI_PRO-CHOKE.json           仅 DS/GLM 在 v2 阶段生成过, KIMI v2 未生成;
                                    本轮按用户复核要求生成, plan 内 needs_review_after_limit_break=True
  * S-KIMI_PRO-TTFT_GRID_SHORT.json / *-TTFT_GRID_LONG.json  tiers=[16,64,128] 沿用,
                                    但 96/128 两档可能触线: 档位守卫由 run_queue_all_v2 的
                                    guard_tiers(cap_of(KIMI_PRO)) 决定, 本文档不预置。

用法:
  python make_kimi_pro_plans.py
  # 输入:  ../sweep/plans/KIMI/*.json
  # 输出:  ./plans/S-KIMI_PRO-*.json  (19 份)
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.normpath(os.path.join(HERE, "..", "..", "sweep", "plans", "KIMI"))
DST = os.path.join(HERE, "plans")

MAP = [
    ("KIMI_", "KIMI_PRO_"),
    ("Kimi-K3", "Kimi-K3.1-Pro"),
    ('"model_key": "KIMI"', '"model_key": "KIMI_PRO"'),
    ("/root/perftest/all_v2/results", "/root/perftest/all_v2/results_kimi_pro_v2"),
]

# GEN_x_K 输入文件压测机部署根 (sweep/make_gen_matrix.py:PROMPTS_DEPLOY_ROOT 同款)
PROMPTS_DEPLOY_ROOT = "/root/perftest/all_v2/bundle_gen/prompts"


def rewrite(plan: dict) -> dict:
    plan["sid"] = plan["sid"].replace("S-KIMI-", "S-KIMI_PRO-", 1)
    plan["model"] = "Kimi-K3.1-Pro"
    plan["model_key"] = "KIMI_PRO"
    plan["outputs_dir"] = "/root/perftest/all_v2/results_kimi_pro_v2"
    if "prompt_file" in plan:
        # KIMI_1K_1K.txt -> KIMI_PRO_1K_1K.txt
        base = os.path.basename(plan["prompt_file"])
        base = base.replace("KIMI_", "KIMI_PRO_", 1)
        plan["prompt_file"] = f"{PROMPTS_DEPLOY_ROOT}/{base}"
    return plan


def main():
    os.makedirs(DST, exist_ok=True)
    n = 0
    for fn in sorted(os.listdir(SRC)):
        if not fn.endswith(".json"):
            continue
        src_fp = os.path.join(SRC, fn)
        plan = json.load(open(src_fp, encoding="utf-8"))
        plan = rewrite(plan)
        new_fn = fn.replace("S-KIMI-", "S-KIMI_PRO-", 1)
        dst_fp = os.path.join(DST, new_fn)
        with open(dst_fp, "w", encoding="utf-8") as fh:
            json.dump(plan, fh, ensure_ascii=False, indent=1)
        n += 1
        print(f"{fn}  ->  {new_fn}   tiers={plan.get('tiers')}  model={plan['model']}")
    print(f"\n共 {n} 份计划. 输出目录: {DST}")
    print("手工补档清单(本脚本不生成, 见 README §6):")
    print("  S-KIMI_PRO-CHOKE.json          生成但 needs_review_after_limit_break=True")
    print("  S-KIMI_PRO-TTFT_GRID_*.json    tiers 沿用 [16,64,128], 96/128 过守卫再砍")
    print("  S-KIMI_PRO-BURST.json          burst_conc=min(spike, CONC_LIMITS[KIMI_PRO][1]), 当前沿 K3 的 256")


if __name__ == "__main__":
    main()
