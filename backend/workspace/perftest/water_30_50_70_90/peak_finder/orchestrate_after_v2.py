#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WATER v2 完工后继(由看门狗 WATER_V2_DONE 调用)

步骤:
1. 拉回 results_water_v2 整棵子树到本地 water_30_50_70_90/results_water_v2/
2. 把 water_v2 plans 从 peak_finder/plans_water_v2/ 复制到 water_30_50_70_90/plans_water_v2/
   (供 patch_report_v2.py 用)
3. 跑 patch_report_v2.py 生成新报告(覆盖 desktop 的三个模型 HTML)
4. 打印产出路径

调用:
    cd backend/workspace/perftest
    python water_30_50_70_90/peak_finder/orchestrate_after_v2.py
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent      # peak_finder/
WATER = HERE.parent                          # water_30_50_70_90/
ROOT = WATER.parent                          # perftest/
sys.path.insert(0, str(ROOT))

from creds import ssh_client  # noqa: E402

REMOTE_ROOT = "/root/perftest/all_v2"
LOCAL_V2_RESULTS = WATER / "results_water_v2"
LOCAL_V2_PLANS_SRC = HERE / "plans_water_v2"
LOCAL_V2_PLANS_DST = WATER / "plans_water_v2"   # patch_report_v2.py 读这里


def step1_pull_v2_results() -> None:
    print("[1/3] 拉回 results_water_v2 ...")
    LOCAL_V2_RESULTS.mkdir(parents=True, exist_ok=True)
    cli = ssh_client()
    sftp = cli.open_sftp()

    def _walk(remote_dir: str):
        try:
            for entry in sftp.listdir_attr(remote_dir):
                rp = f"{remote_dir}/{entry.filename}"
                lp = LOCAL_V2_RESULTS / os.path.relpath(rp, f"{REMOTE_ROOT}/results_water_v2")
                if entry.longname.startswith("d"):
                    lp.mkdir(parents=True, exist_ok=True)
                    _walk(rp)
                else:
                    lp.parent.mkdir(parents=True, exist_ok=True)
                    sftp.get(rp, str(lp))
        except IOError:
            return

    _walk(f"{REMOTE_ROOT}/results_water_v2")
    sftp.close()
    cli.close()
    n = sum(1 for _ in LOCAL_V2_RESULTS.rglob("*.json"))
    print(f"  pulled {n} json files")


def step2_copy_v2_plans() -> None:
    print("[2/3] 拷 water_v2 plans 到 water_30_50_70_90/ ...")
    LOCAL_V2_PLANS_DST.mkdir(parents=True, exist_ok=True)
    for model in ("DS", "GLM", "KIMI"):
        src = LOCAL_V2_PLANS_SRC / model
        dst = LOCAL_V2_PLANS_DST / model
        if not src.exists():
            continue
        dst.mkdir(parents=True, exist_ok=True)
        for f in src.glob("*.json"):
            shutil.copy2(f, dst / f.name)
            print(f"  copy {f.name} -> {dst}")
    summary = LOCAL_V2_PLANS_SRC / "anchors_summary.json"
    if summary.exists():
        shutil.copy2(summary, LOCAL_V2_PLANS_DST / summary.name)


def step3_run_patch_report() -> None:
    print("[3/3] 跑 patch_report_v2.py 覆盖桌面三份报告 ...")
    cmd = [sys.executable, str(WATER / "patch_report_v2.py")]
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=str(WATER))
    print(r.stdout)
    if r.returncode != 0:
        print("STDERR:", r.stderr)
        raise SystemExit(f"patch_report_v2 rc={r.returncode}")


def step0_verify_and_repair() -> None:
    """v2 数据回填之前先自检 24 档"""
    print("[0/3] 自检 water_v2 24 档数据(verify_and_repair) ...")
    PEAK_FINDER = HERE
    sys.path.insert(0, str(PEAK_FINDER))
    from verify_and_repair import verify_results, repair_missing

    res = verify_results("v2")
    print(f"  校验结果: ok={res['ok']}, bad_tiers={len(res['bad_tiers'])}")
    for d in res["details"]:
        print(f"  {d}")

    if res["ok"]:
        print("  全部通过,不需修复")
        return

    print(f"\n[0/3-repair] 发现 {len(res['bad_tiers'])} 处问题,触发同步重跑 ...")
    fix = repair_missing("v2", res["bad_tiers"])
    if fix["verify_after"]:
        print("[0/3-repair] 重跑后校验通过")
    else:
        print(f"[0/3-repair] 重跑后仍有 {len(fix['still_bad'])} 处不通过,仍继续生成报告(死角会在 patch_report 标 数据缺失)")
        for b in fix["still_bad"]:
            print(f"  - {b['sid']} c{b.get('conc','?')}: {b['problem']}")


def main() -> int:
    step0_verify_and_repair()
    step1_pull_v2_results()
    step2_copy_v2_plans()
    step3_run_patch_report()
    print("[orchestrate_after_v2] 全部完成,桌面报告已覆盖")
    return 0


if __name__ == "__main__":
    sys.exit(main())
