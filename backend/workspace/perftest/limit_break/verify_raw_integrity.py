"""limit_break 原始数据完整性校验 — 拉回后跑一遍, 确保没漏文件

对每个 plan 检查:
  - c{n}.json / agent_c{n}.json 浓缩件在
  - evalscope/<shard>/benchmark.log + perf_report.html + performance_summary.txt
  - evalscope/<shard>/parallel_<n>_number_<m>/benchmark_{args,summary,percentile}.json
  	workload_{throughput,timeline}.json, benchmark_data.db

有缺块立即 FAIL 退出并打印清单, 由用户决定是否重跑 fill/重新 pull。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results_limit_break"

PLANS = [
    ("DS",  "WATER_DS",    [224, 256]),
    ("DS",  "WATER_AGENT", [160, 192, 224, 256]),
    ("GLM", "WATER_DS",    [224, 256]),
    ("GLM", "WATER_AGENT", [224, 256]),
    ("KIMI","WATER_DS",    [144, 160, 192]),
    ("KIMI","WATER_AGENT", [128, 160, 192]),
]
# 多 key 的 split: model_key → per_key_limit
PER_KEY = {"DS": 1024, "GLM": 512, "KIMI": 64}

EXPECTED_PER_TASK = {
    "benchmark_args.json",
    "benchmark_summary.json",
    "benchmark_percentile.json",   # 档位分位
    "workload_throughput.json",
    "workload_timeline.json",
    "benchmark_data.db",
}
EXPECTED_PER_SHARD = {"benchmark.log", "perf_report.html", "performance_summary.txt"}


def expected_shards(kind: str, conc: int, model_key: str):
    """预期 tier_runner 会拆出哪几个 shard"""
    per = PER_KEY[model_key]
    if conc <= per:
        return [conc]            # 单 shard
    n = (conc + per - 1) // per  # ceil
    base = conc // n
    rem = conc - base * n
    shards = [base] * n
    shards[-1] = base + rem
    return shards


def check_plan(model_key: str, kind: str, conc: int) -> list[str]:
    d = RESULTS / f"S-{model_key}-{kind}-LIMIT"
    fn = f"agent_c{conc}.json" if kind == "WATER_AGENT" else f"c{conc}.json"
    issues = []
    if not (d / fn).is_file():
        issues.append(f"{d.name}: 浓缩件 {fn} 缺失")
        return issues
    js = json.loads((d / fn).read_text(encoding="utf-8"))
    mk = js.get("multi_key")
    if mk:
        shards = mk.get("shards", [])
    else:
        shards = expected_shards(kind, conc, model_key)
    evdir = d / "evalscope"
    if not evdir.is_dir():
        issues.append(f"{d.name}: 无 evalscope 目录")
        return issues
    for i, pc in enumerate(shards):
        shard_dir = evdir / f"{js['sid']}-c{pc}.k{i}"
        if not shard_dir.is_dir():
            issues.append(f"{d.name}: shard {shard_dir.name} 缺失")
            continue
        have = {f.name for f in shard_dir.iterdir()}
        miss = EXPECTED_PER_SHARD - have
        for m in sorted(miss):
            issues.append(f"{d.name}/{shard_dir.name}: 缺 {m}")
        tasks = [d2 for d2 in shard_dir.iterdir() if d2.is_dir() and d2.name.startswith("parallel_")]
        if not tasks:
            issues.append(f"{d.name}/{shard_dir.name}: 无 parallel_* 子目录")
            continue
        for t in tasks:
            have = {f.name for f in t.iterdir()}
            miss = EXPECTED_PER_TASK - have
            for m in sorted(miss):
                issues.append(f"{t.relative_to(RESULTS)}: 缺 {m}")
    return issues


def main():
    if not RESULTS.is_dir():
        print(f"[skip] {RESULTS} 不存在, 先 pull_limit_results.py")
        return 0
    all_issues = []
    for m, k, tiers in PLANS:
        for c in tiers:
            for s in check_plan(m, k, c):
                all_issues.append(s)
    if not all_issues:
        print("OK: 15 档 × evalscope 全量原始 全部落位")
        return 0
    print(f"FAIL: 共 {len(all_issues)} 处缺失:")
    for s in all_issues:
        print(" -", s)
    return 1


if __name__ == "__main__":
    sys.exit(main())
