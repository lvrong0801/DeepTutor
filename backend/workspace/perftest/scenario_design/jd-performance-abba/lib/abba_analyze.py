#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从evalscope原始SQLite重算京东P50/P90、D值、OTPS与证据完整性。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import statistics
from pathlib import Path

from jd_baseline import compare_scene, degradation, grade, percentile, sha256_file


def atomic_json(path: Path, data) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def read_rows(db_path: Path):
    uri = db_path.resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    con.row_factory = sqlite3.Row
    try:
        integrity = con.execute("pragma integrity_check").fetchone()[0]
        columns = {r[1] for r in con.execute("pragma table_info(result)")}
        request_field = "request, " if "request" in columns else ""
        rows = [dict(r) for r in con.execute(
            f"select {request_field}start_time, completed_time, first_chunk_latency, latency, "
            "prompt_tokens, completion_tokens, success from result")]
    finally:
        con.close()
    return integrity, rows


def metric_values(rows):
    ok = [r for r in rows if r.get("success")]
    ttft = [float(r["first_chunk_latency"]) * 1000.0 for r in ok
            if r.get("first_chunk_latency") is not None]
    tpot = [float(r["latency"]) * 1000.0 / int(r["completion_tokens"]) for r in ok
            if r.get("latency") is not None and r.get("completion_tokens")]
    latencies = [float(r["latency"]) * 1000.0 for r in ok if r.get("latency") is not None]
    decode_tpot = [(float(r["latency"]) - float(r["first_chunk_latency"])) * 1000.0 /
                   max(1, int(r["completion_tokens"]) - 1) for r in ok
                   if r.get("latency") is not None and r.get("first_chunk_latency") is not None
                   and r.get("completion_tokens")]
    request_otps = [1000.0 / value for value in tpot if value > 0]
    starts = [float(r["start_time"]) for r in rows if r.get("start_time") is not None]
    ends = [float(r["completed_time"]) for r in rows if r.get("completed_time") is not None]
    window_s = max(ends) - min(starts) if starts and ends and max(ends) > min(starts) else None
    output_tokens = sum(int(r.get("completion_tokens") or 0) for r in ok)
    input_tokens = sum(int(r.get("prompt_tokens") or 0) for r in ok)
    return {
        "requests": len(rows), "success": len(ok), "failed": len(rows) - len(ok),
        "success_rate_pct": len(ok) * 100.0 / len(rows) if rows else None,
        "ttft_ms": {"p50": percentile(ttft, 0.50), "p90": percentile(ttft, 0.90),
                    "avg": statistics.mean(ttft) if ttft else None},
        "tpot_ms": {"p50": percentile(tpot, 0.50), "p90": percentile(tpot, 0.90),
                    "avg": statistics.mean(tpot) if tpot else None},
        "decode_tpot_ms": {"p50": percentile(decode_tpot, 0.50), "p90": percentile(decode_tpot, 0.90),
                            "avg": statistics.mean(decode_tpot) if decode_tpot else None},
        "latency_ms": {"p50": percentile(latencies, 0.50), "p90": percentile(latencies, 0.90),
                       "p95": percentile(latencies, 0.95), "p99": percentile(latencies, 0.99),
                       "min": min(latencies) if latencies else None,
                       "max": max(latencies) if latencies else None,
                       "avg": statistics.mean(latencies) if latencies else None},
        "request_otps": {"p50": percentile(request_otps, 0.50), "p90": percentile(request_otps, 0.90),
                         "avg": statistics.mean(request_otps) if request_otps else None},
        "output_tokens": output_tokens, "input_tokens": input_tokens,
        "window_s": window_s,
        "aggregate_otps": output_tokens / window_s if window_s else None,
        "aggregate_total_tokens_per_s": (input_tokens + output_tokens) / window_s if window_s else None,
        "rps": len(ok) / window_s if window_s else None,
    }


def correlate_requests(attempt_dir: Path, plan: dict, rows: list):
    log_path = attempt_dir / "logs" / "response_headers.jsonl"
    header_map = {}
    duplicates = set()
    if log_path.exists():
        for line in log_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            record = json.loads(line)
            digest = record["request_sha256"]
            if digest in header_map:
                duplicates.add(digest)
            header_map.setdefault(digest, []).append(record)
    instance_map = {}
    instance_file = plan.get("instance_map_file")
    if instance_file and Path(instance_file).exists():
        for line in Path(instance_file).read_text(encoding="utf-8").splitlines():
            if line.strip():
                item = json.loads(line)
                instance_map[item["upstream_request_id"]] = item
    prompt_lines = [line for line in Path(plan["prompt_file"]).read_text(encoding="utf-8").splitlines() if line.strip()]
    prompt_indices = {text: index for index, text in enumerate(prompt_lines)}
    evidence_path = attempt_dir / "request_evidence.jsonl"
    evidence_rows = []
    mapped = ambiguous = missing = 0
    for index, row in enumerate(rows):
        raw_request = row.get("request") or ""
        digest = hashlib.sha256(raw_request.encode("utf-8")).hexdigest()
        records = header_map.get(digest) or []
        if not records:
            missing += 1
            status = "unresolved_header"
        elif len(records) > 1 or digest in duplicates:
            ambiguous += 1
            status = "ambiguous_header"
        else:
            mapped += 1
            status = "mapped"
        record = records[-1] if records else {}
        headers = record.get("headers") or {}
        try:
            prompt = json.loads(raw_request)["messages"][0]["content"]
            sample_index = prompt_indices[prompt]
        except Exception:
            sample_index = None
        upstream_id = headers.get("x-request-id") or headers.get("x-upstream-request-id")
        instance = instance_map.get(upstream_id) or {}
        evidence_rows.append({
            "run_id": plan["run_id"], "scenario_id": plan["sid"], "round_id": plan.get("round_id"),
            "arm": plan.get("arm"), "attempt_id": attempt_dir.name,
            "pair_id": f"{plan.get('round_id')}/{plan['sid']}/{sample_index:04d}" if sample_index is not None else None,
            "sample_index": sample_index, "request_sha256": digest,
            "response_status": record.get("response_status"), "transport_error": record.get("transport_error"),
            "gateway_request_id": headers.get("x-oneapi-request-id"),
            "upstream_request_id": upstream_id,
            "upstream_instance_id": instance.get("upstream_instance_id", "instance_unresolved"),
            "weight_version": instance.get("weight_version", "unresolved"),
            "gateway_timing_ms": {"req_arrive_time": headers.get("req-arrive-time"),
                                  "resp_start_time": headers.get("resp-start-time"),
                                  "req_cost_time": headers.get("req-cost-time"),
                                  "envoy_upstream_service_time": headers.get("x-envoy-upstream-service-time")},
            "correlation_status": status, "upstream_request": bool(upstream_id),
            "result_row_index": index,
        })
    temp = evidence_path.with_suffix(".tmp")
    with open(temp, "w", encoding="utf-8") as f:
        for item in evidence_rows:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")
    os.replace(temp, evidence_path)
    summary = {"requests": len(rows), "headers_mapped": mapped, "headers_missing": missing,
               "headers_ambiguous": ambiguous, "upstream_id_present": sum(x["upstream_request"] for x in evidence_rows),
               "instance_mapped": sum(x["upstream_instance_id"] != "instance_unresolved" for x in evidence_rows),
               "instance_unresolved": sum(x["upstream_instance_id"] == "instance_unresolved" for x in evidence_rows)}
    evidence = {"request_evidence": str(evidence_path), "request_evidence_sha256": sha256_file(evidence_path),
                "response_headers": str(log_path), "response_headers_sha256": sha256_file(log_path) if log_path.exists() else None}
    return summary, evidence


def analyze_attempt(attempt_dir: Path) -> dict:
    attempt_dir = attempt_dir.resolve()
    plan = json.loads((attempt_dir / "plan.runtime.json").read_text(encoding="utf-8"))
    result_path = attempt_dir / "results" / plan["sid"] / f"c{plan['concurrency']}.json"
    result = json.loads(result_path.read_text(encoding="utf-8"))
    db_candidates = [p for p in (attempt_dir / "results").rglob("benchmark_data.db") if p.stat().st_size]
    if len(db_candidates) != 1:
        raise ValueError(f"期望唯一SQLite，实际{len(db_candidates)}个: {db_candidates}")
    db_path = db_candidates[0]
    integrity, rows = read_rows(db_path)
    metrics = metric_values(rows)
    metrics["kv_cache_hit_pct"] = (result.get("metrics") or {}).get("KV Cache Hit Rate (%)")
    comparison = compare_scene(plan["baseline"], metrics["ttft_ms"], metrics["tpot_ms"])
    errors = []
    if integrity != "ok":
        errors.append(f"SQLite integrity_check={integrity}")
    if not str(result.get("status", "")).startswith("completed"):
        errors.append(f"执行器状态={result.get('status')}")
    if int(result.get("number_planned") or 0) != int(plan["requests"]):
        errors.append("执行器请求分母与plan不符")
    if metrics["requests"] != int(plan["requests"]):
        errors.append(f"SQLite请求数{metrics['requests']} != plan {plan['requests']}，测量未完整闭合")
    if int(result.get("flat", {}).get("total_requests") or 0) != metrics["requests"]:
        errors.append("summary与SQLite请求分母不一致")
    if not metrics["success"]:
        errors.append("没有成功请求，无法计算性能基线")
    expected_input = int(plan["io_in_tok_target"])
    expected_output = int(plan["io_out_tok"])
    successful = [r for r in rows if r.get("success")]
    input_lengths = [int(r.get("prompt_tokens") or 0) for r in successful]
    output_lengths = [int(r.get("completion_tokens") or 0) for r in successful]
    if any(v <= 0 for v in input_lengths):
        errors.append("缺少逐请求prompt_tokens，不能证明输入负载")
    elif max(abs(v - expected_input) / expected_input for v in input_lengths) > 0.05:
        errors.append(f"输入Token偏差超过5%: min={min(input_lengths)} max={max(input_lengths)} target={expected_input}")
    if any(v != expected_output for v in output_lengths):
        errors.append(f"输出Token未精确达到目标{expected_output}: min={min(output_lengths)} max={max(output_lengths)}")
    d_ttft = [comparison["ttft"][s]["d"] for s in ("p50", "p90")]
    d_tpot = [comparison["tpot"][s]["d"] for s in ("p50", "p90")]
    worst = max(d_ttft + d_tpot)
    if expected_output <= 128 and worst > 1.5:
        suspicion = "short_output_amplification_ttft_or_decode_needs_server_timing"
    elif worst > 1.5 and max(d_ttft) > 1.5 and max(d_tpot) > 1.5:
        suspicion = "prefill_queue_and_decode"
    elif max(d_ttft) > 1.5:
        suspicion = "prefill_queue_or_access_path"
    elif max(d_tpot) > 1.5:
        suspicion = "decode_or_stream_read_path"
    else:
        suspicion = "no_redline_bottleneck_observed"
    otps_derived = {}
    for stat in ("p50", "p90"):
        measured_tpot = metrics["tpot_ms"][stat]
        official_tpot = plan["baseline"]["official"]["tpot_ms"][stat]
        measured_req_otps = 1000.0 / measured_tpot if measured_tpot else None
        official_req_otps = 1000.0 / official_tpot
        otps_derived[stat] = {
            "measured_request_otps": measured_req_otps,
            "official_request_otps_from_tpot": official_req_otps,
            "d_otps_reciprocal": degradation(official_req_otps, measured_req_otps),
            "note": "仅为TPOT倒数推导，不冒充京东未公布的独立OTPS基线",
        }
    correlation, correlation_evidence = ({}, {})
    if plan.get("capture_headers"):
        correlation, correlation_evidence = correlate_requests(attempt_dir, plan, rows)
        if correlation["headers_missing"] or correlation["headers_ambiguous"]:
            errors.append(f"响应头ID证据不完整: {correlation}")
    analysis = {
        "schema_version": 1,
        "analysis_status": "completed" if not errors else "evidence_error",
        "evidence_errors": errors,
        "run_id": plan["run_id"], "scenario_id": plan["sid"],
        "round_id": plan.get("round_id"), "arm": plan.get("arm"),
        "correlation": correlation,
        "attempt_id": attempt_dir.name, "model": plan["model"], "url": plan["url"],
        "input_tokens_target": expected_input, "output_tokens_target": expected_output,
        "concurrency": plan["concurrency"], "planned_requests": plan["requests"],
        "input_tokens_observed": {"min": min(input_lengths) if input_lengths else None,
                                  "max": max(input_lengths) if input_lengths else None,
                                  "avg": statistics.mean(input_lengths) if input_lengths else None},
        "output_tokens_observed": {"min": min(output_lengths) if output_lengths else None,
                                   "max": max(output_lengths) if output_lengths else None},
        "metrics": metrics, "comparison": comparison,
        "overall_grade": grade(worst), "bottleneck_suspicion": suspicion,
        "otps": {"aggregate_measured": metrics["aggregate_otps"],
                 "official_aggregate": None, "d_aggregate": None,
                 "official_baseline_available": False,
                 "reciprocal_of_tpot": otps_derived},
        "evidence": {
            "result_json": str(result_path), "result_json_sha256": sha256_file(result_path),
            "sqlite": str(db_path), "sqlite_sha256": sha256_file(db_path),
            "sqlite_integrity": integrity, "sqlite_rows": len(rows),
            "runtime_plan_sha256": sha256_file(attempt_dir / "plan.runtime.json"),
        },
    }
    analysis["evidence"].update(correlation_evidence)
    atomic_json(attempt_dir / "analysis.json", analysis)
    return analysis


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("attempt_dir")
    args = ap.parse_args()
    try:
        result = analyze_attempt(Path(args.attempt_dir))
    except Exception as exc:
        print(json.dumps({"analysis_status": "evidence_error", "error": f"{type(exc).__name__}: {exc}"},
                         ensure_ascii=False))
        raise SystemExit(2)
    print(json.dumps({"analysis_status": result["analysis_status"], "scenario_id": result["scenario_id"],
                      "overall_grade": result["overall_grade"],
                      "bottleneck_suspicion": result["bottleneck_suspicion"],
                      "aggregate_otps": result["metrics"]["aggregate_otps"]}, ensure_ascii=False))
    if result["analysis_status"] != "completed":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
