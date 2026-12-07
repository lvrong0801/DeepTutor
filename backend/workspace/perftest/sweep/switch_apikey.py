# -*- coding: utf-8 -*-
"""按 key 轮换重写计划里的 api_key / api_keys（幂等，先备份）。

背景：2026-11-06 19:43 发现 K1(sk-Ff82…) 被网关 ban（403 User has been banned），
而 59 份计划的 api_key 与 api_keys[0] 都是 K1 → 队列健康探针必失败、分片必有一部分 403。

用法:
  python sweep/switch_apikey.py --drop K1 --keep K2 K3        # 摘掉 K1
  python sweep/switch_apikey.py --keep K2 K3 --dry-run        # 只看会改什么
  python sweep/switch_apikey.py --restore 20261106_1945       # 从备份还原

改完必须推远端：python push_new_scenarios.py 不含计划，计划用 tar 推：
  tar 包见 sweep/plans_v2_multiskey.tar.gz 的历史做法，或按需 scp/base64 推送。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from creds import API_KEYS, CONC_LIMITS  # noqa: E402

PLANS = os.path.join(HERE, "plans")
BACKUPS = os.path.join(HERE, "_backups")


def plan_files():
    return sorted(glob.glob(os.path.join(PLANS, "*", "*.json")))


def top_tier(d):
    cand = []
    for k in ("tiers", "expand"):
        if isinstance(d.get(k), list):
            cand += d[k]
    for k in ("conc", "burst_conc", "prefix_concurrency", "water_conc"):
        if isinstance(d.get(k), int):
            cand.append(d[k])
    if isinstance(d.get("choke_ratios"), list) and isinstance(d.get("water_conc"), int):
        cand += [int(d["water_conc"] * r) for r in d["choke_ratios"]]
    return max(cand) if cand else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--drop", nargs="*", default=[])
    ap.add_argument("--keep", nargs="*", default=[])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--restore")
    a = ap.parse_args()

    if a.restore:
        src = os.path.join(BACKUPS, f"plans_apikey_{a.restore}")
        if not os.path.isdir(src):
            print(f"备份不存在: {src}")
            return 1
        n = 0
        for p in glob.glob(os.path.join(src, "*", "*.json")):
            rel = os.path.relpath(p, src)
            shutil.copy2(p, os.path.join(PLANS, rel))
            n += 1
        print(f"已从 {src} 还原 {n} 份计划")
        return 0

    if not a.keep:
        print("必须给 --keep（保留哪些 key 名）")
        return 1
    keep_names = a.keep
    keep_keys = [API_KEYS[k] for k in keep_names]
    stamp = time.strftime("%Y%m%d_%H%M")
    bak = os.path.join(BACKUPS, f"plans_apikey_{stamp}")

    changed = 0
    for p in plan_files():
        d = json.load(open(p, encoding="utf-8"))
        old_key, old_keys = d.get("api_key"), d.get("api_keys") or []
        if old_key in keep_keys and all(k in keep_keys for k in old_keys) and old_keys:
            continue
        if not a.dry_run:
            os.makedirs(os.path.join(bak, os.path.basename(os.path.dirname(p))), exist_ok=True)
            shutil.copy2(p, os.path.join(bak, os.path.relpath(p, PLANS)))
        d["api_key"] = keep_keys[0]
        d["api_keys"] = keep_keys
        if not a.dry_run:
            with open(p, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=2)
        changed += 1

    print(f"{'[DRY] ' if a.dry_run else ''}改写 {changed} 份计划, keep={keep_names}")
    if not a.dry_run and changed:
        print(f"备份 -> {bak}")

    # 承载力复核
    per_limit = None
    for m in ("DS", "GLM", "KIMI"):
        per_limit = json.load(open(os.path.join(PLANS, m, sorted(os.listdir(os.path.join(PLANS, m)))[0]),
                                   encoding="utf-8")).get("per_key_limit")
        per, tot = CONC_LIMITS[m]
        cap = min(tot, (per_limit or per) * len(keep_keys))
        worst = 0
        for p in glob.glob(os.path.join(PLANS, m, "*.json")):
            worst = max(worst, top_tier(json.load(open(p, encoding="utf-8"))))
        flag = "OK" if worst <= cap else "超限!"
        print(f"  {m}: 最高档 {worst} / {len(keep_keys)}key 上限 {cap}  {flag}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
