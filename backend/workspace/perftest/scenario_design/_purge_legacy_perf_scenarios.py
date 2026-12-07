#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""删除 KIMI/GLM/DS 三模型文件夹下的全部老 perf_scenarios (11×3=33 条).

边界:
- 只动 folder_id 属于 [kimi-k3, glm-5.3, deepseek-v4.1-flash] 三个 folder 的场景
- LIMIT_BREAK (8 条), REPLAY (3 条), kimi-k3.1-pro (20 条) 一律不动
- 幂等, 重复跑同集合返回 0 deleted

跑法:
  python _purge_legacy_perf_scenarios.py               # 干跑, 只列要删
  python _purge_legacy_perf_scenarios.py --yes         # 真删
"""
from __future__ import annotations
import json
import sys
import urllib.error
import urllib.request

API = "http://127.0.0.1:8200/api/v2"
PROJECT = "PR-1"
LEGACY_FOLDERS = {
    "kimi-k3": "7558f6c0-65a9-4920-b959-7bef452a6af9",
    "glm-5.3": "4d66a26d-3461-4495-b0b1-60fd9d5e378c",
    "deepseek-v4.1-flash": "e170c44d-6232-4569-872e-cc75d4f68f43",
}
DO_IT = "--yes" in sys.argv


def http_json(method: str, url: str) -> dict:
    req = urllib.request.Request(
        url, method=method,
        headers={"Content-Type": "application/json", "X-User-Id": "admin"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode()
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        raise RuntimeError(f"{method} {url} → {e.code}: {body}") from e


def main() -> None:
    items = http_json("GET", f"{API}/projects/{PROJECT}/perf-scenarios?limit=500").get("items", [])
    legacy = [s for s in items if s.get("folder_id") in LEGACY_FOLDERS.values()]
    legacy.sort(key=lambda x: x.get("identifier", ""))

    print(f"准备 {'' if DO_IT else '(干跑) '}删除 {len(legacy)} 条老 perf_scenarios:")
    by_folder = {}
    for s in legacy:
        fid = s.get("folder_id")
        name = next((n for n, u in LEGACY_FOLDERS.items() if u == fid), "?")
        by_folder.setdefault(name, []).append(s)
    for name, ss in by_folder.items():
        print(f"  {name:25s}  n={len(ss)}")
        for s in ss:
            print(f"    -DEL {s['identifier']:7s}  {s['name'][:60]}")

    if not DO_IT:
        print("\n加 --yes 才真删")
        return

    n_del, n_fail = 0, 0
    for s in legacy:
        try:
            http_json("DELETE", f"{API}/projects/{PROJECT}/perf-scenarios/{s['id']}")
            n_del += 1
        except Exception as e:
            n_fail += 1
            print(f"  FAIL {s['identifier']}: {e}", file=sys.stderr)
    print(f"\n已删除 {n_del} 条, 失败 {n_fail} 条")


if __name__ == "__main__":
    main()
