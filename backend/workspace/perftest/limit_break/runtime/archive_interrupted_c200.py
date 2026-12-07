#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""中断档保留式归档；快照验证通过后可按同身份完整重跑，不复用中断片段。"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
from repair_token_evidence import consistent_copy

OUT = Path(os.environ.get("LIMIT_RESULTS_ROOT",
                         "/root/perftest/all_v2/results_limit_break_20261117"))
TIERS = OUT / "S-KIMI_PRO-WATER_DS-LIMIT"
ARCHIVE = OUT / "_interrupted_KIMI_PRO_c200_20261118"


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


manifest = {"scope": "KIMI_PRO", "sid": TIERS.name, "concurrency": 200,
            "reason": "USER_DIRECT_STOP_20261118_MORNING",
            "replacement_requires_full_window_seconds": 1980, "sources": []}
queue_pid = os.popen("ps -C python -C python3 -C bash -o args= -ww").read()
assert "run_tier.py" not in queue_pid and "tier_runner.py" not in queue_pid, "活动执行器存在"
assert TIERS.is_dir() and not ARCHIVE.exists(), "源目录缺失或归档已存在，拒绝覆盖"


def retain(path):
    dest = ARCHIVE / path.relative_to(TIERS)
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.link(path, dest)
    manifest["sources"].append({"path": path.relative_to(TIERS).as_posix(),
                                "sha256": sha(path), "size": path.stat().st_size})


def main():
    retain(TIERS / "USER_INTERRUPTED_c200.json")
    roots = sorted((TIERS / "evalscope").glob("*c200*"))
    assert len(roots) == 1
    for path in roots[0].rglob("*"):
        if path.is_file():
            retain(path)
    snapshots = []
    for item in list(manifest["sources"]):
        if item["path"].endswith("/benchmark_data.db"):
            path = TIERS / item["path"]
            dest = ARCHIVE / "sqlite_snapshot" / item["path"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            snapshots.append(consistent_copy(path, dest))
    manifest["sqlite_snapshots"] = snapshots
    assert snapshots, "缺原始数据库快照"
    manifest_path = ARCHIVE / "archive_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=1, ensure_ascii=False), encoding="utf-8")
    # 这里是已显式指定的单档重跑归档，不是清理任何已验收档。
    for item in manifest["sources"]:
        (TIERS / item["path"]).unlink()
    for directory in sorted(roots[0].rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if directory.is_dir():
            directory.rmdir()
    roots[0].rmdir()
    print(json.dumps({"archive": str(ARCHIVE), "sources": len(manifest["sources"]),
                      "snapshots": snapshots}, ensure_ascii=False))


if __name__ == "__main__":
    main()
