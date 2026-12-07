# -*- coding: utf-8 -*-
"""从 results_night2_20261110 提取每个 (sid, c) 档的关键指标 -> JSON digest."""
import json
import os
import re
import sys
import glob

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "results_night2_20261110")
OUT = os.path.join(HERE, "_night2_logs_20261110", "night2_digest.json")


def parse_scenario(sid, c_dir):
    """sid = 'S-KIMI-GEN_1K_1K', c_dir = 'S-KIMI-GEN_1K_1K-c2.k0' (abs path)"""
    # 找 benchmark_summary.json
    cand = glob.glob(os.path.join(c_dir, "parallel_*_number_*", "benchmark_summary.json"))
    if not cand:
        return None
    try:
        j = json.load(open(cand[0], "r", encoding="utf-8"))
    except Exception as e:
        return {"error": f"parse fail {e}"}
    out = {
        "ttft_avg_ms": j.get("Avg TTFT (ms)"),
        "ttft_p95_ms": None,  # 从 percentile 里取
        "ttft_p99_ms": None,
        "tpot_avg_ms": j.get("Avg TPOT (ms)"),
        "lat_avg_s": j.get("Avg Latency (s)"),
        "rps": j.get("Req Throughput (req/s)"),
        "tok_s": j.get("Output Throughput (tok/s)"),
        "total_tok_s": j.get("Total Throughput (tok/s)"),
        "total_requests": j.get("Total Requests"),
        "failed_requests": j.get("Failed Requests"),
        "success_requests": j.get("Success Requests"),
        "error_rate": (j.get("Failed Requests", 0) / max(j.get("Total Requests", 1), 1)),
        "avg_in_tokens": j.get("Avg Input Tokens"),
        "avg_out_tokens": j.get("Avg Output Tokens"),
        "duration_s": j.get("Test Duration (s)"),
        "kv_hit_rate_pct": j.get("KV Cache Hit Rate (%)"),
    }
    # 读 percentile
    pcand = glob.glob(os.path.join(c_dir, "parallel_*_number_*", "benchmark_percentile.json"))
    if pcand:
        try:
            pj = json.load(open(pcand[0], "r", encoding="utf-8"))
            if isinstance(pj, list):
                for row in pj:
                    p = row.get("Percentiles", "")
                    if p == "95%":
                        out["ttft_p95_ms"] = row.get("TTFT (ms)")
                    elif p == "99%":
                        out["ttft_p99_ms"] = row.get("TTFT (ms)")
        except Exception:
            pass
    return out


def main():
    digest = {}
    for sid in sorted(os.listdir(ROOT)):
        sd = os.path.join(ROOT, sid, "evalscope")
        if not os.path.isdir(sd):
            continue
        for d in sorted(os.listdir(sd)):
            m = re.match(rf"{re.escape(sid)}-c(\d+)\.k0", d)
            if not m:
                continue
            c = int(m.group(1))
            rec = parse_scenario(sid, os.path.join(sd, d))
            if rec:
                digest.setdefault(sid, {})[c] = rec

    json.dump(digest, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    total_cs = sum(len(v) for v in digest.values())
    total_fail = sum(1 for sid_v in digest.values() for c_v in sid_v.values()
                     if (c_v.get("failed_requests") or 0) > 0)
    print(f"[*] digest 写到 {OUT}")
    print(f"[*] scenarios = {len(digest)}, 总档数 = {total_cs}, 失败档 = {total_fail}")
    # 关键档位预览
    def show(sid, c):
        rec = digest.get(sid, {}).get(c)
        if rec is None:
            print(f"  {sid} c={c}: 缺")
            return
        print(f"  {sid} c={c}: ttft_avg={rec['ttft_avg_ms']:.1f}ms "
              f"p95={rec.get('ttft_p95_ms')} p99={rec.get('ttft_p99_ms')} "
              f"err={rec['error_rate']*100:.2f}% rps={rec['rps']:.2f} tok_s={rec['tok_s']:.1f} "
              f"reqs={rec['total_requests']}")

    print("\n== KIMI 1K_1K ==")
    for c in (2, 10, 11, 128, 192, 256):
        show("S-KIMI-GEN_1K_1K", c)
    print("\n== KIMI 2K_2K 离群 3 档 ==")
    for c in (16, 48, 64):
        show("S-KIMI-GEN_2K_2K", c)
    print("\n== KIMI 4K_4K c10 ==")
    show("S-KIMI-GEN_4K_4K", 10)
    print("\n== KIMI 128K_1K c256 ==")
    show("S-KIMI-GEN_128K_1K", 256)
    print("\n== DS 1K_1K 关键档 ==")
    for c in (256, 384, 512):
        show("S-DS-GEN_1K_1K", c)
    print("\n== DS 128K_1K c192 ==")
    show("S-DS-GEN_128K_1K", 192)
    print("\n== SOAK ==")
    show("S-KIMI-SOAK", 224)
    show("S-DS-SOAK", 320)


if __name__ == "__main__":
    main()
