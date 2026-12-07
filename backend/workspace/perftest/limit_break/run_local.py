"""LIMIT_BREAK 本地压测驱动 (Windows/Linux 通用, 直连网关).

什么叫 "本地": 在当前这台机器上拉起 evalscope TierRunner 直连 plan.url.
  - Windows 本机: .venv/Scripts/python.exe run_local.py S-KIMI-WATER_DS-LIMIT
  - 任何 Linux 服务器: python3 run_local.py S-KIMI-WATER_DS-LIMIT --key-idx 0..4
    (配合 bootstrap_migrate.sh 一键装依赖)

与压测机执行的差异:
  ┌──────────┬──────────────────────┬──────────────────────────────┐
  │          │ 压测机 101.201.72.11  │ 本地 (这套 run_local.py)      │
  ├──────────┼──────────────────────┼──────────────────────────────┤
  │ 路径     │ /root/perftest/...    │ backend/workspace/perftest/  │
  │ outputs_dir 来源 │ plan 里的硬路径 │ driver 覆盖成 ./results_limit_break_local │
  │ 入口     │ limit_break_run.sh    │ run_local.py                 │
  │ 网络     │ 阿里云内网 → 生产     │ 直连生产 (本地网络影响数据)   │
  │ 多 key   │ sweep orchestrator    │ --key-idx 显式选 key          │
  │          │ 拆 TIER_KEY_IDX 子进程 │ (单进程串行,  ℕ 次跑合并)     │
  └──────────┴──────────────────────┴──────────────────────────────┘

跑完一档产物: ./results_limit_break_local/<SID>/c{conc}.json + evalscope/<SID>-c{conc}.k{i}/
  (跟远端同构, 后续 pull_limit_results / make_limit_panels 可以无差别消费)

用法:
  .venv/Scripts/python.exe run_local.py S-KIMI-WATER_DS-LIMIT                  # 跑全部 3 档, c144/c160/c192, 单 key=K1
  .venv/Scripts/python.exe run_local.py S-KIMI-WATER_DS-LIMIT --key-idx 0      # K1 shard
  .venv/Scripts/python.exe run_local.py S-KIMI-WATER_DS-LIMIT --key-idx 4      # K5 shard
  .venv/Scripts/python.exe run_local.py S-KIMI-WATER_DS-LIMIT --only 144       # 只跑 c144 一档
  .venv/Scripts/python.exe run_local.py S-KIMI-WATER_DS-LIMIT --dry-run        # 只列档位和命令, 不真正跑
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent          # limit_break/
ROOT = HERE.parent                               # perftest/
WORKSPACE = ROOT.parent                          # workspace/
BACKEND = WORKSPACE.parent                       # backend/

# 本地 evalscope 自供依赖目录 (PERFTEST_HANDOVER 提到的 PYTHONPATH 路径)
EVALSCOPE_DEPS = WORKSPACE / "evalscope-deps"
if not EVALSCOPE_DEPS.is_dir():
    print(f"[fatal] evalscope-deps 目录不存在: {EVALSCOPE_DEPS}", file=sys.stderr)
    sys.exit(2)

# 本地结果根目录 (与远端 /root/perftest/all_v2/results_limit_break 区分开)
LOCAL_RESULTS = HERE / "results_limit_break_local"
LOCAL_RESULTS.mkdir(exist_ok=True)

# 从同目录 runtime/ 里拿到的 tier_runner.py (从远端 101.201.72.11 拉回)
TIER_RUNNER = HERE / "runtime" / "tier_runner.py"
if not TIER_RUNNER.is_file():
    print(f"[fatal] tier_runner.py 不在 {TIER_RUNNER}", file=sys.stderr)
    sys.exit(2)


def find_plan(sid: str) -> Path:
    """按 sid 在 plans/ 各模型子目录下找 plan 文件。"""
    for fp in (HERE / "plans").glob(f"*/{sid}.json"):
        return fp
    print(f"[fatal] plan not found: plans/*/{sid}.json", file=sys.stderr)
    sys.exit(2)


def build_local_plan(orig_plan_path: Path) -> Path:
    """读出 plan, 改 outputs_dir 到本地路径, 写到一个临时副本返回路径.
    原 plan 文件不动 (远端推送用的还是它)."""
    plan = json.loads(orig_plan_path.read_text(encoding="utf-8"))
    orig_out = plan.get("outputs_dir", "")
    plan["outputs_dir"] = str(LOCAL_RESULTS)
    plan["limit_break_origin_outputs_dir"] = orig_out  # 留个痕
    # timeouts 本地可能更短
    # but limit_break 钦定 min_success_ratio=0.0 失败也跑满, timeout 不动免得改物理特征
    tmp = LOCAL_RESULTS / "_plan_local" / orig_plan_path.name
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    return tmp


def run_one_tier(plan_path: Path, conc: int, key_idx: int, dry: bool) -> int:
    """跑一档, 返回 exit code."""
    env = dict(os.environ)
    # PYTHONPATH 同时挂 evalscope-deps + tier_runner 所在目录 (io_profiles 也在那)
    runtime_dir = str(TIER_RUNNER.parent)
    extra = [str(EVALSCOPE_DEPS), runtime_dir]
    if env.get("PYTHONPATH"):
        extra.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(extra)
    env["TIER_KEY_IDX"] = str(key_idx)
    # 防代理污染 (沙箱代理会让网关 403)
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy"):
        env.pop(k, None)
    env["NO_PROXY"] = "*"
    env["no_proxy"] = "*"

    cmd = [sys.executable, str(TIER_RUNNER), str(plan_path), str(conc)]
    if dry:
        print(f"[dry] PYTHONPATH={env['PYTHONPATH']} TIER_KEY_IDX={key_idx}")
        print(f"[dry] {' '.join(cmd)}")
        return 0

    print(f"\n[tier] {'=' * 60}")
    print(f"[tier] sid={json.loads(plan_path.read_text())['sid']}  conc={conc}  key_idx={key_idx}")
    print(f"[tier] cmd: {' '.join(cmd)}")
    print(f"[tier] {'=' * 60}\n")
    t0 = time.time()
    proc = subprocess.run(cmd, env=env)
    dt = time.time() - t0
    print(f"\n[tier] rc={proc.returncode}  wall={dt:.1f}s")
    return proc.returncode


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("sid", help="场景 sid, 如 S-KIMI-WATER_DS-LIMIT")
    ap.add_argument("--key-idx", type=int, default=0,
                    help="multi-key 分片索引 (默认 0=K1, KIMI plan 有 5 keys 即 0..4)")
    ap.add_argument("--only", type=int, default=None,
                    help="只跑这一个并发档 (例如 --only 144)")
    ap.add_argument("--dry-run", action="store_true", help="只列命令不跑")
    args = ap.parse_args()

    orig_plan = find_plan(args.sid)
    plan = json.loads(orig_plan.read_text(encoding="utf-8"))
    tiers = plan["tiers"]
    keys = plan.get("api_keys") or [plan.get("api_key")]
    if args.key_idx >= len(keys):
        print(f"[fatal] --key-idx {args.key_idx} 越界 (plan 只有 {len(keys)} keys)",
              file=sys.stderr)
        sys.exit(2)

    # 过滤档位
    if args.only is not None:
        if args.only not in tiers:
            print(f"[fatal] --only {args.only} 不在 plan tiers {tiers}", file=sys.stderr)
            sys.exit(2)
        tiers_to_run = [args.only]
    else:
        tiers_to_run = tiers

    # 写出本地化 plan
    local_plan = build_local_plan(orig_plan)
    print(f"[setup] plan={orig_plan}")
    print(f"[setup] local_plan={local_plan}")
    print(f"[setup] sid={args.sid}  tiers={tiers_to_run}  key_idx={args.key_idx}")
    print(f"[setup] evalscope_deps={EVALSCOPE_DEPS}")
    print(f"[setup] local_results={LOCAL_RESULTS}")

    # 逐档串行跑
    rc_all = 0
    for conc in tiers_to_run:
        rc = run_one_tier(local_plan, conc, args.key_idx, args.dry_run)
        if rc != 0:
            rc_all = rc
            if not args.dry_run:
                # 钦定: 失败不提前截断, 继续下一档
                print(f"[tier] c{conc} rc={rc} (记录, 继续下一档)")
        # cooldown
        if not args.dry_run and conc != tiers_to_run[-1]:
            cd = int(plan.get("cooldown") or 30)
            print(f"[tier] cooldown {cd}s before next tier...")
            time.sleep(cd)

    print(f"\n[done] {args.sid} key_idx={args.key_idx}  rc_final={rc_all}")
    print(f"[done] 结果在 {LOCAL_RESULTS}/{args.sid}/")
    sys.exit(rc_all)


if __name__ == "__main__":
    main()
