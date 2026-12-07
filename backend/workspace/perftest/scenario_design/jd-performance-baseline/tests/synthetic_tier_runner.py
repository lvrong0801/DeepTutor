#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""无网络合成执行器：仅用于隔离恢复测试，不得用于生产性能结论。"""
import json
import os
import sqlite3
import sys
import time
from pathlib import Path


def main():
    plan_path, conc = Path(sys.argv[1]), int(sys.argv[2])
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    n = int(plan["requests"])
    out_root = Path(plan["outputs_dir"]) / plan["sid"]
    name = f"{plan['sid']}-c{conc}"
    db_dir = out_root / "evalscope" / name
    db_dir.mkdir(parents=True, exist_ok=False)
    db_path = db_dir / "benchmark_data.db"
    con = sqlite3.connect(db_path)
    con.execute("create table result (start_time real, completed_time real, first_chunk_latency real, "
                "latency real, prompt_tokens integer, completion_tokens integer, success boolean)")
    t0 = time.time()
    lat = plan["io_out_tok"] * 0.02
    for i in range(n):
        start = t0 + i * 0.05
        con.execute("insert into result values (?,?,?,?,?,?,?)",
                    (start, start + lat, 0.5 + i * 0.01, lat,
                     plan["io_in_tok_target"], plan["io_out_tok"], True))
    con.commit()
    con.close()
    duration = max(0.001, n * 0.05)
    result = {
        "sid": plan["sid"], "concurrency": conc, "status": "completed",
        "number_planned": n, "wall_s": duration,
        "metrics": {"Total Requests": n, "Failed Requests": 0, "Success Requests": n,
                    "Avg Latency (s)": lat, "Avg Output Tokens": plan["io_out_tok"],
                    "Test Duration (s)": duration, "Req Throughput (req/s)": n / duration,
                    "Output Throughput (tok/s)": n * plan["io_out_tok"] / duration,
                    "Avg TTFT (ms)": 500.0, "Avg TPOT (ms)": 20.0, "Avg ITL (ms)": 20.0,
                    "Total Throughput (tok/s)": n * (plan["io_in_tok_target"] + plan["io_out_tok"]) / duration,
                    "KV Cache Hit Rate (%)": 0.0},
        "percentiles": [
            {"Percentiles": "50%", "Latency (s)": lat, "TTFT (ms)": 500.0},
            {"Percentiles": "95%", "Latency (s)": lat, "TTFT (ms)": 500.0},
            {"Percentiles": "99%", "Latency (s)": lat, "TTFT (ms)": 500.0},
            {"Percentiles": "min", "Latency (s)": lat, "TTFT (ms)": 500.0},
            {"Percentiles": "max", "Latency (s)": lat, "TTFT (ms)": 500.0}],
        "flat": {"total_requests": n, "failed_requests": 0, "error_rate": 0.0,
                 "rps": n / duration, "tok_s": n * plan["io_out_tok"] / duration,
                 "total_tok_s": n * (plan["io_in_tok_target"] + plan["io_out_tok"]) / duration,
                 "tpot_avg_ms": 20.0, "ttft_avg_ms": 500.0},
    }
    out_root.mkdir(parents=True, exist_ok=True)
    (out_root / f"c{conc}.json").write_text(json.dumps(result), encoding="utf-8")


if __name__ == "__main__":
    main()
