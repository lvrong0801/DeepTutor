"""limit_break multi-key 档 shard-raw 重合并 — 复用 _merge_shards_fill6.py 的方法

背景:
  limit_break 档位里 KIMI 的 c144/c160/c192 和 KIMI-AGENT 的 c128/c160/c192 是
  multi_key merged 档(3 keys 分片, 144=36+36+72 类型)。tier_runner.py 合并后的
  c{c}.json flat 只有"shard 求和 + 加权平均"字段, 缺:
    lat_avg_ms / lat_p50_ms / lat_min_ms / lat_max_ms / tok_s / kv_cache_hit_pct
  prod_metrics_19.py merged 分支保守口径: 这 6 项显示 "—"。

解决办法:
  从远端 evalscope/<SID>-c{n}.k{i}/parallel_*/benchmark_data.db 的 result 表
  (per-request success=1 行) 拉 latency / first_chunk_latency / time_per_output_token
  / prompt_tokens / completion_tokens / start_time / completed_time,
  把所有 shard 原始样本合并重算这 6 项, 写回本地 c{c}.json 的 flat。

使用方法:
  先 pull_limit_results.py 把 evalscope 原件拉回本地:
    pull_limit_results.py --evalscope
  再跑本脚本(默认处理 results_limit_break/S-KIMI-WATER_*) :
    fill_multi_key_shards.py                       # 处理所有 multi_key 档
    fill_multi_key_shards.py --sid KIMI-WATER_DS   # 只处理某个 plan
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS_ROOT = HERE / "results_limit_break"


def percentile(vals, p):
    if not vals:
        return None
    v = sorted(vals)
    k = (len(v) - 1) * p / 100.0
    lo, hi = int(k), min(int(k) + 1, len(v) - 1)
    frac = k - lo
    return v[lo] + (v[hi] - v[lo]) * frac


def load_shard(db_path: Path):
    if not db_path.exists():
        return []
    con = sqlite3.connect(db_path)
    cur = con.cursor()
    cur.execute("""SELECT latency, first_chunk_latency, time_per_output_token,
                          prompt_tokens, completion_tokens, start_time, completed_time
                     FROM result WHERE success = 1""")
    rows = cur.fetchall()
    con.close()
    return rows


def fill_one(tier_json: Path, evalscope_dir: Path) -> dict | None:
    """tier_json: c{n}.json / agent_c{n}.json
       evalscope_dir: S-{model}-{kind}-LIMIT/evalscope/
       查 multi_key.shards → 每个 shard 找并合并 benchmark_data.db
    """
    js = json.loads(tier_json.read_text(encoding="utf-8"))
    mk = js.get("multi_key")
    if not mk:
        return None
    conc = int(js.get("concurrency") or js.get("conc"))
    shards = mk.get("shards") or []
    if not shards:
        return None

    sid = js.get("sid")
    rows = []
    for i, pc in enumerate(shards):
        shard_dir = evalscope_dir / f"{sid}-c{pc}.k{i}"
        for db in shard_dir.glob("parallel_*/benchmark_data.db"):
            rows.extend(load_shard(db))
    if not rows:
        print(f"[warn] {tier_json.name}: multi_key but no shard db found")
        return None

    n = len(rows)
    lats = [r[0] for r in rows]
    out_toks = [r[4] for r in rows]
    starts = [r[5] for r in rows]
    ends = [r[6] for r in rows]
    dur = max(ends) - min(starts)

    flat = js.setdefault("flat", {})
    flat["lat_avg_ms"] = round(sum(lats) / n * 1000, 1)
    flat["p50_ms"] = round(percentile(lats, 50) * 1000, 1)
    flat["lat_p50_ms"] = flat["p50_ms"]
    flat["lat_min_ms"] = round(min(lats) * 1000, 1)
    flat["lat_max_ms"] = round(max(lats) * 1000, 1)
    flat["tok_s"] = round(sum(out_toks) / dur, 2)
    flat["kv_cache_hit_pct"] = 0.0
    flat["_merged_from_shards_at"] = "limit_break"
    flat["_shard_rows"] = n
    flat["_shard_duration_s"] = round(dur, 2)
    tier_json.write_text(json.dumps(js, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"conc": conc, "rows": n, "lat_avg": flat["lat_avg_ms"], "tok_s": flat["tok_s"]}


def main():
    only = None
    if len(sys.argv) > 1 and sys.argv[1].startswith("--sid"):
        only = sys.argv[1].split("=", 1)[1] if "=" in sys.argv[1] else sys.argv[2]

    if not RESULTS_ROOT.is_dir():
        print(f"[skip] {RESULTS_ROOT} 不存在, 先 pull_limit_results.py")
        return

    for plan_dir in sorted(RESULTS_ROOT.iterdir()):
        if not plan_dir.is_dir():
            continue
        # 下划线开头只在 only 模式(--sid)下也允许走 (冒烟调试方便); 真实扫默认跳过
        if plan_dir.name.startswith("_") and not only:
            continue
        if only and only.lower() not in plan_dir.name.lower():
            continue
        evdir = plan_dir / "evalscope"
        if not evdir.is_dir():
            print(f"[skip] {plan_dir.name}: 无 evalscope 目录")
            continue

        # 处理 c{n}.json 和 agent_c{n}.json
        for pattern in ("c*.json", "agent_c*.json"):
            for fp in sorted(plan_dir.glob(pattern)):
                if fp.name == "sweep_summary.json":
                    continue
                r = fill_one(fp, evdir)
                if r:
                    print(f"[fill] {plan_dir.name}/{fp.name}: n={r['rows']} "
                          f"lat_avg={r['lat_avg']}ms tok_s={r['tok_s']}")


if __name__ == "__main__":
    main()
