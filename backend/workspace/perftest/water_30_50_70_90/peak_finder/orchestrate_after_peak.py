#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""peak_finder 完工 후 后续闭环驱动(由看门狗 COMPLETED 调用)

步骤:
1. 拉回 results_ds_glm_peak 整棵子树到本地 peak_finder/results_ds_glm_peak/
2. 跑 make_water_v2_plans.py 生成 6 个 v2 plan + anchors_summary.json
3. 把 6 个 plan 推到远端 /root/perftest/all_v2/plans_water_v2/<MODEL>/
4. 触发远端 start_water_v2.sh(等 KIMI 队列完工后才跑 WATER v2)
5. 打印决定出的 anchor 摘要

调用:
    cd backend/workspace/perftest
    python water_30_50_70_90/peak_finder/orchestrate_after_peak.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent  # perftest/
sys.path.insert(0, str(ROOT))

from creds import ssh_client  # noqa: E402

LOCAL_PEAK_RESULTS = HERE / "results_ds_glm_peak"
LOCAL_V2_PLANS = HERE / "plans_water_v2"
REMOTE_ROOT = "/root/perftest/all_v2"


def step1_pull_peak_results() -> None:
    """从远端拉回 results_ds_glm_peak 整棵子树"""
    print("[1/4] 拉回 results_ds_glm_peak ...")
    LOCAL_PEAK_RESULTS.mkdir(parents=True, exist_ok=True)
    cli = ssh_client()
    sftp = cli.open_sftp()

    def _walk(remote_dir: str):
        try:
            for entry in sftp.listdir_attr(remote_dir):
                rp = f"{remote_dir}/{entry.filename}"
                lp = LOCAL_PEAK_RESULTS / os.path.relpath(rp, f"{REMOTE_ROOT}/results_ds_glm_peak")
                if entry.longname.startswith("d"):
                    lp.mkdir(parents=True, exist_ok=True)
                    _walk(rp)
                else:
                    lp.parent.mkdir(parents=True, exist_ok=True)
                    sftp.get(rp, str(lp))
        except IOError:
            return

    _walk(f"{REMOTE_ROOT}/results_ds_glm_peak")
    sftp.close()
    cli.close()
    n = sum(1 for _ in LOCAL_PEAK_RESULTS.rglob("*.json"))
    print(f"  pulled {n} json files")


def step2_make_v2_plans() -> None:
    """跑 make_water_v2_plans.py 生成 6 个 plan"""
    print("[2/4] 生成 water_v2 plans (按 peak_finder 真实拐 anchor) ...")
    cmd = [sys.executable, str(HERE / "make_water_v2_plans.py"), str(LOCAL_PEAK_RESULTS)]
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=str(HERE))
    print(r.stdout)
    if r.returncode != 0:
        print("STDERR:", r.stderr)
        raise SystemExit(f"make_water_v2_plans.py rc={r.returncode}")

    summary_f = LOCAL_V2_PLANS / "anchors_summary.json"
    if summary_f.exists():
        summary = json.loads(summary_f.read_text(encoding="utf-8"))
        print("  anchors 决定:")
        for s in summary:
            print(f"    {s['model']:5s}/{s['scenario']:12s} anchor=c{s['anchor']:3d} tiers={s['tiers']} ({s['trigger']})")


def step3_push_v2_plans() -> None:
    """推 6 个 plan 到远端"""
    print("[3/4] 推 6 个 water_v2 plan 到远端 ...")
    cli = ssh_client()
    sftp = cli.open_sftp()
    for model in ("DS", "GLM", "KIMI"):
        local_dir = LOCAL_V2_PLANS / model
        if not local_dir.exists():
            print(f"  skip {model} (no local plans)")
            continue
        for f in sorted(local_dir.glob("*.json")):
            remote = f"{REMOTE_ROOT}/plans_water_v2/{model}/{f.name}"
            sftp.put(str(f), remote)
            print(f"  push {f.name} -> {remote}")
    sftp.close()
    cli.close()


def step4_start_water_v2() -> None:
    """触发远端 start_water_v2.sh"""
    print("[4/4] 触发远端 start_water_v2.sh ...")
    cli = ssh_client()
    stdin, stdout, stderr = cli.exec_command("bash /root/perftest/all_v2/bin_peak/start_water_v2.sh")
    print(stdout.read().decode())
    err = stderr.read().decode()
    if err.strip():
        print("STDERR:", err)
    cli.close()


def step0_verify_and_repair() -> None:
    """在拉回之前先自检 21 档数据,有问题先重跑"""
    print("[0/4] 自检 peak_finder 21 档数据(verify_and_repair) ...")
    sys.path.insert(0, str(HERE))
    from verify_and_repair import verify_results, repair_missing

    res = verify_results("peak")
    print(f"  校验结果: ok={res['ok']}, bad_tiers={len(res['bad_tiers'])}")
    for d in res["details"]:
        print(f"  {d}")

    if res["ok"]:
        print("  全部通过,不需修复")
        return

    print(f"\n[0/4-repair] 发现 {len(res['bad_tiers'])} 处问题,触发同步重跑(等完成,不并发) ...")
    fix = repair_missing("peak", res["bad_tiers"])
    if fix["verify_after"]:
        print("[0/4-repair] 重跑后校验通过")
    else:
        print(f"[0/4-repair] 重跑后仍有 {len(fix['still_bad'])} 处不通过:")
        for b in fix["still_bad"]:
            print(f"  - {b['sid']} c{b.get('conc','?')}: {b['problem']}")
        print("  ⚠️ 部分档无法修复,仍继续走 main 流程(死角会在 anchors_summary.json 标出)")


def main() -> int:
    print(f"[orchestrate_after_peak] {os.getcwd()}")
    step0_verify_and_repair()
    step1_pull_peak_results()
    step2_make_v2_plans()
    step3_push_v2_plans()
    step4_start_water_v2()
    print("[orchestrate_after_peak] 全部完成,WATER v2 队列已起,KIMI 队列完工后会自动接 v2 队列")
    return 0


if __name__ == "__main__":
    sys.exit(main())
