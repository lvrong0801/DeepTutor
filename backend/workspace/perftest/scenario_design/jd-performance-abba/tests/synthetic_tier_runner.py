#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""无网络ABBA合成执行器，同时生成SQLite和响应头ID证据。"""
import hashlib
import json
import sqlite3
import sys
import time
from pathlib import Path


def main():
    plan_path, conc = Path(sys.argv[1]), int(sys.argv[2])
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    n = int(plan["requests"]); out_root = Path(plan["outputs_dir"]) / plan["sid"]
    db_dir = out_root / "evalscope" / f"{plan['sid']}-c{conc}"
    db_dir.mkdir(parents=True, exist_ok=False)
    con = sqlite3.connect(db_dir / "benchmark_data.db")
    con.execute("create table result (request text,start_time real,inter_token_latencies text,success integer,"
                "response_messages text,completed_time real,latency real,first_chunk_latency real,"
                "prompt_tokens integer,completion_tokens integer,max_gpu_memory_cost real,time_per_output_token real,"
                "request_id text,is_stream integer)")
    lines = [x for x in Path(plan["prompt_file"]).read_text(encoding="utf-8").splitlines() if x.strip()]
    t0 = time.time(); lat = plan["io_out_tok"] * 0.02
    header_path = plan_path.parent / "logs" / "response_headers.jsonl"
    with open(header_path, "w", encoding="utf-8") as headers:
        for i, prompt in enumerate(lines[:n]):
            body = {"messages": [{"role": "user", "content": prompt}], "model": plan["model"]}
            data = json.dumps(body, ensure_ascii=False)
            start = t0 + i * 0.05
            con.execute("insert into result values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (data, start, "[]", True, "[]", start + lat, lat, 0.5 + i * 0.01,
                         plan["io_in_tok_target"], plan["io_out_tok"], 0, 0.02, None, 1))
            digest = hashlib.sha256(data.encode("utf-8")).hexdigest()
            upstream = f"req-synth-{plan.get('arm', 'A')}-instance"
            headers.write(json.dumps({"request_sha256": digest, "response_status": 200,
                "headers": {"x-oneapi-request-id": f"gateway-{i}" if plan.get("arm") == "A" else None,
                            "x-request-id": upstream}}) + "\n")
    con.commit(); con.close(); duration = n * 0.05
    result = {"sid": plan["sid"], "concurrency": conc, "status": "completed", "number_planned": n,
        "metrics": {"Total Requests": n, "Failed Requests": 0, "Success Requests": n,
                    "Avg Latency (s)": lat, "Avg Output Tokens": plan["io_out_tok"],
                    "Test Duration (s)": duration, "Req Throughput (req/s)": n / duration,
                    "Output Throughput (tok/s)": n * plan["io_out_tok"] / duration,
                    "Avg TTFT (ms)": 500, "Avg TPOT (ms)": 20, "Avg ITL (ms)": 20,
                    "Total Throughput (tok/s)": n * (plan["io_in_tok_target"] + plan["io_out_tok"]) / duration,
                    "KV Cache Hit Rate (%)": 0.0},
        "percentiles": [{"Percentiles": f"{p}%", "Latency (s)": lat, "TTFT (ms)": 500} for p in (50, 95, 99)],
        "flat": {"total_requests": n, "failed_requests": 0, "error_rate": 0.0}}
    out_root.mkdir(parents=True, exist_ok=True)
    (out_root / f"c{conc}.json").write_text(json.dumps(result), encoding="utf-8")

if __name__ == "__main__":
    main()
