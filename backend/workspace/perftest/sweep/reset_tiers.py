#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""清掉指定档位的结果, 让 --resume 重新执行(用于剔除被第三方压测污染的数据)

    python reset_tiers.py results_prod/SWEEP-DS-PROD/sweep_summary.json --all
    python reset_tiers.py .../sweep_summary.json --concs 160,192,288
    python reset_tiers.py .../sweep_summary.json --phase expand
"""
import argparse
import json
import os
import sys


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("summary")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--concs", default="")
    ap.add_argument("--phase", default="")
    args = ap.parse_args()

    path = args.summary
    d = json.load(open(path, encoding="utf-8"))
    tiers = d.get("tiers") or []
    concs = {int(x) for x in args.concs.split(",") if x.strip()}
    out_dir = os.path.dirname(path)

    keep, dropped = [], []
    for t in tiers:
        c = int(t["concurrency"])
        drop = args.all or (c in concs) or (args.phase and t.get("phase") == args.phase)
        (dropped if drop else keep).append(t)

    d["tiers"] = keep
    d.pop("deferred", None)
    d.pop("aborted", None)
    json.dump(d, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    for t in dropped:
        p = os.path.join(out_dir, f"c{int(t['concurrency'])}.json")
        if os.path.exists(p):
            os.remove(p)
    print(f"保留 {len(keep)} 档, 清掉 {len(dropped)} 档: {[int(t['concurrency']) for t in dropped]}")


if __name__ == "__main__":
    main()
