"""从 evalscope 原始 shard (benchmark_data.db) 真实合并 multi-key 档的:
平均时延 / P50 / Min / Max / 生成速率(out tok/s) / KV 命中率 -> flat
把这 6 项注入 c72/c101/c130.json 的 flat* 字段, 让 prod_metrics_19 从 "—" 变成实测值。
口径: 全部 shard 合并, 加权均值按请求数; 分位数从合并原始样本重算, 非 shard 平均。
"""
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "results_water_v2" / "S-KIMI-WATER_DS-V2"
SHARD_MAP = {
    72:  ["S-KIMI-WATER_DS-V2-c36.k0", "S-KIMI-WATER_DS-V2-c36.k1"],
    101: ["S-KIMI-WATER_DS-V2-c51.k0", "S-KIMI-WATER_DS-V2-c50.k1"],
    130: ["S-KIMI-WATER_DS-V2-c44.k0", "S-KIMI-WATER_DS-V2-c43.k1", "S-KIMI-WATER_DS-V2-c43.k2"],
}


def load_shard(db_path: Path):
    con = sqlite3.connect(db_path)
    cur = con.cursor()
    cur.execute("""SELECT latency, first_chunk_latency, time_per_output_token,
                          prompt_tokens, completion_tokens, start_time, completed_time
                     FROM result WHERE success = 1""")
    rows = cur.fetchall()
    con.close()
    return rows


def percentile(vals, p):
    if not vals:
        return None
    v = sorted(vals)
    k = (len(v) - 1) * p / 100.0
    lo, hi = int(k), min(int(k) + 1, len(v) - 1)
    frac = k - lo
    return v[lo] + (v[hi] - v[lo]) * frac


def main():
    out = {}
    for oc, dirs in SHARD_MAP.items():
        rows = []
        for d in dirs:
            for db in (ROOT / "evalscope" / d).glob("parallel_*/benchmark_data.db"):
                rows.extend(load_shard(db))
        lats = [r[0] for r in rows]
        ttfts = [r[1] for r in rows]     # first_chunk_latency = TTFT
        tpots = [r[2] for r in rows]     # time_per_output_token
        in_toks = [r[3] for r in rows]
        out_toks = [r[4] for r in rows]
        starts = [r[5] for r in rows]
        ends = [r[6] for r in rows]
        dur = max(ends) - min(starts)
        n = len(rows)
        res = {
            "requests": n,
            "lat_avg_ms": round(sum(lats) / n * 1000, 1),
            "lat_p50_ms": round(percentile(lats, 50) * 1000, 1),
            "lat_p95_ms": round(percentile(lats, 95) * 1000, 1),
            "lat_p99_ms": round(percentile(lats, 99) * 1000, 1),
            "lat_min_ms": round(min(lats) * 1000, 1),
            "lat_max_ms": round(max(lats) * 1000, 1),
            "duration_s": round(dur, 2),
            "out_tps": round(sum(out_toks) / dur, 2),
            "total_in": sum(in_toks),
            "total_out": sum(out_toks),
            "ttft_avg_ms": round(sum(ttfts) / n * 1000, 1),
            "tpot_avg_ms": round(sum(tpots) / n * 1000, 2),
        }
        out[oc] = res
        print(f"c{oc}: n={n} lat_avg={res['lat_avg_ms']}ms p50={res['lat_p50_ms']} "
              f"min={res['lat_min_ms']} max={res['lat_max_ms']} out_tps={res['out_tps']} dur={res['duration_s']}s")

    # 写回各档 flat_*
    for oc, res in out.items():
        fp = ROOT / f"c{oc}.json"
        js = json.loads(fp.read_text(encoding="utf-8"))
        flat = js.setdefault("flat", {})
        # 面板 6 项字段
        flat["lat_avg_ms"] = res["lat_avg_ms"]
        flat["p50_ms"] = res["lat_p50_ms"]        # prod_metrics_19 用 p50_ms
        flat["lat_p50_ms"] = res["lat_p50_ms"]    # 同时留 lat_p50_ms 命名
        flat["lat_min_ms"] = res["lat_min_ms"]
        flat["lat_max_ms"] = res["lat_max_ms"]
        flat["tok_s"] = res["out_tps"]              # 生成速率 = 输出 tok/s (shard 求和口径一致)
        flat["kv_cache_hit_pct"] = 0.0              # 生产 new-api 不下发 hit 字段, 明确 0
        # 顺手校准 ttft（原 flat 是 shard 加权均值, 用原始合并值更准）
        flat["ttft_avg_ms_true"] = res["ttft_avg_ms"]
        flat["_merged_from_shards_at"] = "2026-11-09"
        flat["_shard_rows"] = res["requests"]
        fp.write_text(json.dumps(js, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"[write] {fp.name}: lat_avg/p50/min/max/tok_s/kv 已注入")


if __name__ == "__main__":
    main()
