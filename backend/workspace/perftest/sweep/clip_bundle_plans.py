#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""bundle_v2 计划按 2026-11-04 并发硬限制裁剪 + 注入多 key 支持

规则（用户 17:42 核定 + 18:04 增发 key 后的执行口径）:
  1. 各模型档位封顶: 超过总并发上限的档位直接删除;
  2. 所有计划注入 api_keys(3 key) + per_key_limit —— 超单 key 上限的档位由
     runner 自动多 key 分片(sweep: orchestrator 拆子进程; agent/burst/mixed: worker 按 wid 取模);
  3. 水位口径不动(WATER_DS/WATER_AGENT 的 30/70/90% 档按新上限重算):
       DS   water=160  → 48/112/144   (不变, 全合法)
       GLM  water=288  → 30%86/70%202/90%259 → 259 超 256, 90% 档改多 key 分片跑(保口径) 或封 256;
            本脚本选择: 档位不动, 靠 api_keys 分片(90% 档 259 = key1 87 + key2 87 + key3 85, 均不超 256)
       KIMI water=128  → 38/90/115 → 90/115 超 64, 靠分片(115 = 38+38+39 每路不超 64)
  4. BURST spike 超总上限的砍到总上限; SOAK/MIXED conc/tier 同规则。

用法: python clip_bundle_plans.py [--dry]
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from creds import KEY_LIST  # noqa: E402

BUNDLE = os.path.join(HERE, "bundle_v2")
KEYS = KEY_LIST

LIMITS = {  # (per_key, total)
    "DS": (256, 1024),
    "GLM": (256, 512),
    "KIMI": (64, 128),
}


def clip_list(vals, total, label):
    keep = [c for c in vals if c <= total]
    drop = [c for c in vals if c > total]
    if drop:
        print(f"  {label}: 砍档 {drop} (超总上限 {total})")
    return keep


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    args = ap.parse_args()

    for key in ["DS", "GLM", "KIMI"]:
        per, total = LIMITS[key]
        d = os.path.join(BUNDLE, "plans", key)
        for fn in sorted(os.listdir(d)):
            fp = os.path.join(d, fn)
            p = json.load(open(fp, encoding="utf-8"))
            changed = []

            # 注入多 key
            if "api_keys" not in p:
                p["api_keys"] = KEYS
                p["per_key_limit"] = per
                changed.append("+api_keys")

            # tiers / expand 封顶
            for fld in ("tiers", "expand"):
                vals = p.get(fld)
                if isinstance(vals, list) and vals:
                    kept = clip_list(vals, total, f"{fn} {fld}")
                    if kept != vals:
                        p[fld] = kept
                        changed.append(f"{fld} 封顶")

            # burst_conc 封顶
            bc = p.get("burst_conc")
            if bc and bc > total:
                p["burst_conc"] = total
                changed.append(f"burst_conc {bc}->{total}")

            # mixed conc 封顶
            mc = p.get("conc")
            if mc and mc > total:
                p["conc"] = total
                changed.append(f"conc {mc}->{total}")

            if changed:
                print(f"[{key}] {fn}: {', '.join(changed)}")
                if not args.dry:
                    with open(fp, "w", encoding="utf-8") as f:
                        json.dump(p, f, ensure_ascii=False, indent=1)
            else:
                print(f"[{key}] {fn}: 无需改动")
    if args.dry:
        print("\n(dry-run, 未写盘)")


if __name__ == "__main__":
    main()
