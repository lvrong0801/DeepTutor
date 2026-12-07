#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Standalone water_v2 pull (不依赖 orchestrate_after_v2)"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

# perftest/ 目录加入 path
HERE = Path(__file__).resolve().parent       # peak_finder/
ROOT = HERE.parent.parent                     # perftest/
WATER = HERE.parent                           # water_30_50_70_90/
sys.path.insert(0, str(ROOT))
from creds import ssh_client  # noqa: E402

REMOTE_ROOT = "/root/perftest/all_v2"
LOCAL_V2_RESULTS = WATER / "results_water_v2"
LOCAL_V2_PLANS_SRC = HERE / "plans_water_v2"
LOCAL_V2_PLANS_DST = WATER / "plans_water_v2"


def step1_pull():
    print("[1] 拉回 results_water_v2 ...")
    LOCAL_V2_RESULTS.mkdir(parents=True, exist_ok=True)
    cli = ssh_client()
    sftp = cli.open_sftp()

    def _walk(rdir, depth=0):
        # 只拉浓缩件: c*.json / agent_c*.json / sweep_summary.json; 跳过 evalscope/ 和 logs/
        if depth > 2:
            return
        try:
            entries = sftp.listdir_attr(rdir)
        except IOError as e:
            print(f"  [err] listdir {rdir}: {e}")
            return
        for entry in entries:
            name = entry.filename
            rp = f"{rdir}/{name}"
            if entry.longname.startswith("d"):
                # 跳过 evalscope 和 logs
                if name in ("evalscope", "logs"):
                    print(f"  skip dir {name}")
                    continue
                lp = LOCAL_V2_RESULTS / os.path.relpath(rp, f"{REMOTE_ROOT}/results_water_v2")
                lp.mkdir(parents=True, exist_ok=True)
                _walk(rp, depth + 1)
            else:
                # 只保浓缩件
                keep = (
                    (name.startswith("c") or name.startswith("agent_c")) and name.endswith(".json")
                ) or name == "sweep_summary.json"
                if not keep:
                    continue
                lp = LOCAL_V2_RESULTS / os.path.relpath(rp, f"{REMOTE_ROOT}/results_water_v2")
                lp.parent.mkdir(parents=True, exist_ok=True)
                sftp.get(rp, str(lp))
                print(f"  get {rp} -> {lp.name}")

    _walk(f"{REMOTE_ROOT}/results_water_v2")
    sftp.close()
    cli.close()
    n = sum(1 for _ in LOCAL_V2_RESULTS.rglob("*.json"))
    print(f"  pulled {n} json files")


def step2_copy_plans():
    print("[2] 拷 water_v2 plans 到 water_30_50_70_90/ ...")
    LOCAL_V2_PLANS_DST.mkdir(parents=True, exist_ok=True)
    for model in ("DS", "GLM", "KIMI"):
        src = LOCAL_V2_PLANS_SRC / model
        dst = LOCAL_V2_PLANS_DST / model
        if not src.exists():
            continue
        dst.mkdir(parents=True, exist_ok=True)
        for f in src.glob("*.json"):
            shutil.copy2(f, dst / f.name)
            print(f"  copy {f.name}")
    summary = LOCAL_V2_PLANS_SRC / "anchors_summary.json"
    if summary.exists():
        shutil.copy2(summary, LOCAL_V2_PLANS_DST / summary.name)


if __name__ == "__main__":
    step1_pull()
    step2_copy_plans()
    print("[done]")
