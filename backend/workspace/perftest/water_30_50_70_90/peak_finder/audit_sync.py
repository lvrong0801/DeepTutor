#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地↔远端脚本+plan 一致性审计

用途: 对比 peak_finder 所有活跃脚本/ plan 在本地和远端的 SHA256,
     任何不一致立刻列出来,供修。
调用:
    python water_30_50_70_90/peak_finder/audit_sync.py
"""
from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT))

from creds import ssh_client  # noqa: E402

REMOTE_ROOT = "/root/perftest/all_v2"

PAIRS = [
    # 本地路径 (相对 perftest/) | 远端路径 (绝对) | 归一化方式
    ("water_30_50_70_90/peak_finder/run_queue_peak.py",
     "bin_peak/run_queue_peak.py", "text"),
    ("water_30_50_70_90/peak_finder/run_queue_peak_kimi.py",
     "bin_peak/run_queue_peak_kimi.py", "text"),
    ("water_30_50_70_90/peak_finder/run_queue_water_v2.py",
     "bin_peak/run_queue_water_v2.py", "text"),
    ("water_30_50_70_90/peak_finder/start_peak.sh",
     "bin_peak/start_peak.sh", "text"),
    ("water_30_50_70_90/peak_finder/start_peak_kimi.sh",
     "bin_peak/start_peak_kimi.sh", "text"),
    ("water_30_50_70_90/peak_finder/start_water_v2.sh",
     "bin_peak/start_water_v2.sh", "text"),
    # peak plan 6 个
    ("water_30_50_70_90/peak_finder/plans/DS/S-DS-WATER_DS-PEAK.json",
     "plans_peak/DS/S-DS-WATER_DS-PEAK.json", "json"),
    ("water_30_50_70_90/peak_finder/plans/DS/S-DS-WATER_AGENT-PEAK.json",
     "plans_peak/DS/S-DS-WATER_AGENT-PEAK.json", "json"),
    ("water_30_50_70_90/peak_finder/plans/GLM/S-GLM-WATER_DS-PEAK.json",
     "plans_peak/GLM/S-GLM-WATER_DS-PEAK.json", "json"),
    ("water_30_50_70_90/peak_finder/plans/GLM/S-GLM-WATER_AGENT-PEAK.json",
     "plans_peak/GLM/S-GLM-WATER_AGENT-PEAK.json", "json"),
    ("water_30_50_70_90/peak_finder/plans/KIMI/S-KIMI-WATER_DS-PEAK.json",
     "plans_peak/KIMI/S-KIMI-WATER_DS-PEAK.json", "json"),
    ("water_30_50_70_90/peak_finder/plans/KIMI/S-KIMI-WATER_AGENT-PEAK.json",
     "plans_peak/KIMI/S-KIMI-WATER_AGENT-PEAK.json", "json"),
    # 共享 runner: agent_runner.py 修复项业务上需严格一致
    ("sweep/bundle_v2/bin/agent_runner.py",
     "bin/agent_runner.py", "text"),
    # sweep_orchestrator/tier_runner: 远端历史版本带更多 resume/retry 逻辑,允许行数差异(仅校验多 key 分片特征存在)
    ("sweep/bundle_v2/bin/sweep_orchestrator.py",
     "bin/sweep_orchestrator.py", "feature:sweep"),
    ("sweep/bundle_v2/bin/tier_runner.py",
     "bin/tier_runner.py", "feature:tier"),
]

SWEEP_FEATURES = ["TIER_KEY_IDX", "per_key_limit", "api_keys", "multi-key split"]
TIER_FEATURES = ["TIER_KEY_IDX", "api_keys"]


def sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:16]


def sha256_normalized(content: str, mode: str) -> str:
    """按 mode 归一化后取哈希:
    - text: 去掉 CRLF → LF, 略去除首尾空白外保持原样
    - json: parse 后 dump 为规范化 JSON
    - feature:xxx: 不哈希,模式直接走 features 检查
    """
    if mode == "json":
        import json
        try:
            d = json.loads(content)
            return sha256_text(json.dumps(d, sort_keys=True, ensure_ascii=False))
        except Exception:
            return sha256_text(content)
    # text 模式: 规范化换行 + 去 BOM + 去尾部空白行
    s = content.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿")
    s = "\n".join(line.rstrip() for line in s.splitlines())
    return sha256_text(s)


def sha256_file(path: Path, mode: str) -> str:
    return sha256_normalized(path.read_text(encoding="utf-8"), mode)


def sha256_remote(cli, remote_path: str, mode: str) -> str | None:
    if mode.startswith("feature:"):
        kind = mode.split(":", 1)[1]
        feats = SWEEP_FEATURES if kind == "sweep" else TIER_FEATURES
        for feat in feats:
            stdin, stdout, _ = cli.exec_command(
                f"grep -c '{feat}' {remote_path} 2>/dev/null || echo 0")
            n = stdout.read().decode().strip()
            if not n.isdigit() or int(n) == 0:
                return f"MISSING:{feat}"
        return "FEATURES_OK"
    stdin, stdout, _ = cli.exec_command(f"cat {remote_path} 2>/dev/null || echo NO_FILE_7ac1a1b2")
    out = stdout.read().decode("utf-8", errors="replace")
    if not out or "NO_FILE_7ac1a1b2" in out:
        return None
    return sha256_normalized(out, mode)


def main() -> int:
    cli = ssh_client()
    bad = []
    ok = 0
    missing_local = []
    missing_remote = []

    # pass 1: hash 对比(带归一化)
    for local_rel, remote_rel, mode in PAIRS:
        local_path = ROOT / local_rel
        remote_path = f"{REMOTE_ROOT}/{remote_rel}"
        if not local_path.exists():
            missing_local.append(local_rel)
            print(f"LOCAL_MISSING   {local_rel}")
            continue
        local_h = sha256_file(local_path, mode) if not mode.startswith("feature:") else "FEATURES_OK"
        remote_h = sha256_remote(cli, remote_path, mode)
        if remote_h is None:
            missing_remote.append(remote_rel)
            print(f"REMOTE_MISSING  {remote_rel}")
            continue
        if local_h != remote_h:
            bad.append((local_rel, remote_rel, local_h, remote_h))
            print(f"DIFF[{mode}]    {local_rel}")
            print(f"    local  {local_h}  {local_path}")
            print(f"    remote {remote_h}  {remote_path}")
        else:
            ok += 1
            print(f"OK[{mode}]      {local_rel} ({local_h})")
    cli.close()

    print(f"\nsummary: {ok} ok, {len(bad)} diff, "
          f"{len(missing_local)} only_local, {len(missing_remote)} only_remote")

    if bad or missing_local or missing_remote:
        print("\n=== 需要跟明细 ===")
        for lb, rb, lh, rh in bad:
            print(f"  DIFF {lb} vs {rb}")
        for f in missing_local:
            print(f"  ONLY_LOCAL {f}")
        for f in missing_remote:
            print(f"  ONLY_REMOTE {f}")
        return 1
    print("\n[pass] 本地↔远端 全部脚本+plan SHA256 一致")
    return 0


if __name__ == "__main__":
    sys.exit(main())
