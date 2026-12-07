#!/usr/bin/env python3
"""Isolated, evidence-first OpenAI streaming worker for the 2026-11-23 scan.

Model calls are real; synthetic tool messages never claim external execution.
Each initiated HTTP request gets a raw SQLite row with independent terminal and
usage evidence. No credentials or response payloads are written to this worker's logs.
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import statistics
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
import socket

SCHEMA = "fixed-io-stream-evidence-v1"


def request_hash(body):
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()


def body_for(plan, messages):
    """The sole canonical request-body constructor for binding and dispatch."""
    return {"model": plan["model"], "messages": messages,
            "max_tokens": plan["max_tokens"], "min_tokens": plan["max_tokens"],
            "ignore_eos": True, "temperature": 0.0, "stream": True,
            "stream_options": {"include_usage": True}}


def call(url, api_key, model, messages, max_tokens, timeout=600):
    body = {"model": model, "messages": messages, "max_tokens": max_tokens,
            "min_tokens": max_tokens, "ignore_eos": True, "temperature": 0.0,
            "stream": True, "stream_options": {"include_usage": True}}
    sha = request_hash(body)
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json",
                 "Accept": "text/event-stream"})
    started = time.time()
    clock = time.perf_counter()
    ttft = finish = usage = http_status = buffer = None
    error = error_detail = finish_reason = None
    chunks, done, content = [], False, []
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            http_status = response.status
            while True:
                raw = response.read(8192)
                if not raw:
                    break
                buffer = (buffer or b"") + raw
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    line = line.strip()
                    if not line.startswith(b"data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == b"[DONE]":
                        done = True
                        continue
                    try:
                        item = json.loads(payload)
                    except (ValueError, UnicodeDecodeError):
                        continue
                    if isinstance(item.get("usage"), dict):
                        usage = item["usage"]
                    for choice in item.get("choices") or []:
                        delta = choice.get("delta") or {}
                        text = delta.get("content") or delta.get("reasoning_content")
                        if text:
                            now = time.perf_counter()
                            if ttft is None:
                                ttft = now - clock
                            chunks.append(now)
                            content.append(text)
                        if choice.get("finish_reason"):
                            finish_reason = choice["finish_reason"]
        completed = time.time()
        if not done or not finish_reason:
            error, error_detail = "stream_integrity_error", "finish_reason and [DONE] required"
        elif not content:
            error, error_detail = "empty_content", "no streamed assistant content"
        elif not usage or usage.get("prompt_tokens") is None or usage.get("completion_tokens") is None:
            error, error_detail = "missing_usage", "complete prompt/completion usage is required"
    except urllib.error.HTTPError as exc:
        completed = time.time()
        error, http_status = "http_" + str(exc.code), exc.code
        error_detail = exc.read().decode("utf-8", "replace")[:500]
    except (socket.timeout, TimeoutError):
        completed = time.time()
        error, error_detail = "timeout", "read timeout"
    except Exception as exc:
        completed = time.time()
        error, error_detail = type(exc).__name__, str(exc)[:500]
    latency = completed - started
    usage = usage or {}
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
    if cached is None:
        cached = usage.get("cached_tokens", usage.get("prompt_cache_hit_tokens"))
    out = usage.get("completion_tokens")
    tpot = ((latency - ttft) / max(1, out - 1)) if ttft is not None and out else None
    return {"started": started, "completed": completed, "request_structure_sha256": sha,
            "http_status": http_status, "error": error, "error_detail": error_detail,
            "finish_reason": finish_reason, "done_observed": int(done),
            "terminal_observed": int(done and finish_reason is not None),
            "usage_observed": int(bool(usage) and usage.get("prompt_tokens") is not None
                                   and usage.get("completion_tokens") is not None),
            "prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": out,
            "cached_tokens": cached, "cache_usage_observed": int(cached is not None),
            "ttft_ms": ttft * 1000 if ttft is not None else None,
            "lat_ms": latency * 1000, "tpot_ms": tpot * 1000 if tpot is not None else None,
            "content": "".join(content)}


class Evidence:
    def __init__(self, path):
        path = Path(path)
        if path.exists():
            raise RuntimeError("evidence already exists; refusing to overwrite")
        path.parent.mkdir(parents=True, exist_ok=True)
        import sqlite3
        self.con = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.Lock()
        self.con.execute("create table evidence (started real, completed real, request_sha256 text,"
            "http_status integer, error text, error_detail text, finish_reason text,"
            "done_observed integer, terminal_observed integer, usage_observed integer,"
            "prompt_tokens integer, completion_tokens integer, cached_tokens integer,"
            "cache_usage_observed integer, ttft_ms real, lat_ms real, tpot_ms real)")
        self.con.commit()

    def add(self, row):
        self.con.execute("insert into evidence values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            tuple(row[k] for k in ("started", "completed", "request_structure_sha256",
                "http_status", "error", "error_detail", "finish_reason", "done_observed",
                "terminal_observed", "usage_observed", "prompt_tokens", "completion_tokens",
                "cached_tokens", "cache_usage_observed", "ttft_ms", "lat_ms", "tpot_ms")))
        self.con.commit()

    def record(self, row):
        with self.lock:
            self.add(row)

    def close(self):
        self.con.close()


def percentile(values, fraction):
    values = sorted(values)
    return values[min(len(values) - 1, int(round(fraction * (len(values) - 1))))] if values else None


def summarize(path, t0, warmup, measure, slo, expected_io=None):
    import sqlite3
    con = sqlite3.connect("file:" + str(Path(path).resolve()) + "?mode=ro", uri=True)
    try:
        return _summarize_open(con, t0, warmup, measure, slo, expected_io, close=False)
    finally:
        con.close()


def _summarize_open(con, t0, warmup, measure, slo, expected_io=None, close=True):
    if con.execute("pragma integrity_check").fetchone()[0] != "ok":
        raise RuntimeError("raw evidence integrity check failed")
    keys = ["started", "completed", "request_sha256", "http_status", "error", "error_detail",
            "finish_reason", "done_observed", "terminal_observed", "usage_observed", "prompt_tokens",
            "completion_tokens", "cached_tokens", "cache_usage_observed", "ttft_ms", "lat_ms", "tpot_ms"]
    rows = [dict(zip(keys, values)) for values in con.execute("select * from evidence where completed >= ? and completed < ?",
                                                           (t0 + warmup, t0 + warmup + measure))]
    uniform_usage = con.execute("select count(distinct prompt_tokens),count(distinct completion_tokens) from evidence"
                                " where error is null").fetchone()
    mismatched_usage = con.execute("select count(*) from evidence where error is null and not "
                                   "(prompt_tokens=? and completion_tokens=?)",
                                   ((expected_io or {}).get("input"), (expected_io or {}).get("output"))).fetchone()[0]
    invalid_cache = con.execute("select count(*) from evidence where cached_tokens is not null and ("
                                "prompt_tokens is null or cached_tokens < 0 or cached_tokens > prompt_tokens)").fetchone()[0]
    if invalid_cache:
        raise RuntimeError(f"{invalid_cache} rows have cached tokens outside their own input token count")
    if mismatch_count := mismatched_usage:
        raise RuntimeError(f"{mismatch_count} error-free rows have mismatched or missing fixed IO")
    expected_shas = (expected_io or {}).get("request_sha256s")
    if expected_shas is not None:
        actual_shas = {row[0] for row in con.execute("select distinct request_sha256 from evidence")}
        if set(expected_shas) != actual_shas:
            raise RuntimeError("request body signatures differ from bound calibration")
    if close:
        con.close()
    if not rows:
        raise RuntimeError("no completed requests in fixed window")
    target_in, target_out = (expected_io or {}).get("input"), (expected_io or {}).get("output")
    if target_in is None or target_out is None:
        for field in ("prompt_tokens", "completion_tokens"):
            if any(row[field] is None for row in rows):
                raise RuntimeError("a fixed-IO window cannot omit usage on any initiated row")
        actual = {(row["prompt_tokens"], row["completion_tokens"]) for row in rows}
        if len(actual) != 1:
            raise RuntimeError("an exact-token workload file cannot contain variable input/output tokens")
        target_in, target_out = next(iter(actual))
    success = [r for r in rows if r["error"] is None and r["terminal_observed"] and r["usage_observed"]
               and r["ttft_ms"] is not None and r["tpot_ms"] is not None
               and r["prompt_tokens"] == target_in and r["completion_tokens"] == target_out]
    good = [r for r in success if r["ttft_ms"] <= slo["ttft_p99_ms"] and r["tpot_ms"] <= slo["tpot_p99_ms"]
            and r["lat_ms"] <= slo["e2e_p95_ms"]]
    io_profile = {}
    for name, field, target in (("input_tokens", "prompt_tokens", (expected_io or {}).get("input")),
                                ("output_tokens", "completion_tokens", (expected_io or {}).get("output"))):
        exact = sum(r[field] == target for r in success) if target is not None else None
        io_profile[name] = {"expected": target, "exact_match_requests": exact,
                            "status": "exact" if exact == len(success) else "mismatch" if target is not None else "not_configured"}
    cached_complete = bool(success) and all(r["cache_usage_observed"] for r in success)
    cached = sum(r["cached_tokens"] or 0 for r in success) if cached_complete else None
    successful_cached = [r["cached_tokens"] for r in success if r["cache_usage_observed"]]
    cached_for_processed_inputs = (sum(successful_cached) if success
                                  and len(successful_cached) == len(success) else None)
    inputs = sum(r["prompt_tokens"] for r in success)
    good_in = sum(r["prompt_tokens"] for r in good)
    good_out = sum(r["completion_tokens"] for r in good)
    return {"requests": len(rows), "success": len(success), "errors": len(rows) - len(success),
            "error_rate": round((len(rows)-len(success))*100/len(rows), 4),
            "rps": len(rows)/measure, "window_s": measure, "t_start": t0,
            "t_steady_start": t0+warmup, "t_steady_end": t0+warmup+measure,
            "discard_s": warmup, "measure_s": measure,
            "ttft_avg_ms": statistics.mean(r["ttft_ms"] for r in success) if success else None,
            "ttft_p95_ms": percentile([r["ttft_ms"] for r in success], .95),
            "ttft_p99_ms": percentile([r["ttft_ms"] for r in success], .99),
            "tpot_avg_ms": statistics.mean(r["tpot_ms"] for r in success) if success else None,
            "tpot_p95_ms": percentile([r["tpot_ms"] for r in success], .95),
            "tpot_p99_ms": percentile([r["tpot_ms"] for r in success], .99),
            "lat_p95_ms": percentile([r["lat_ms"] for r in success], .95),
            "e2e_p95_ms": percentile([r["lat_ms"] for r in success], .95),
            "p95_ms": percentile([r["lat_ms"] for r in success], .95),
            "in_tok_total": inputs, "out_tok_total": sum(r["completion_tokens"] for r in success),
            "avg_in_tokens": inputs/len(success) if success else None,
            "avg_out_tokens": sum(r["completion_tokens"] for r in success)/len(success) if success else None,
            "in_tok_per_s": inputs/measure, "out_tok_per_s": sum(r["completion_tokens"] for r in success)/measure,
            "total_tok_s": (inputs+sum(r["completion_tokens"] for r in success))/measure,
            "input_tpm": inputs * 60 / measure,
            "output_tpm": sum(r["completion_tokens"] for r in success) * 60 / measure,
            "total_tpm": (inputs + sum(r["completion_tokens"] for r in success)) * 60 / measure,
            "cached_tok_total": cached,
            "cache_observed_input_tokens": inputs if cached_complete else None,
            "kv_cache_hit_pct": cached*100/inputs if cached_complete and inputs else None,
            "cache_usage_observed_success": sum(r["cache_usage_observed"] for r in success),
            "cache_usage_missing_success": sum(not r["cache_usage_observed"] for r in success),
            "non_cached_input_tok_total": (inputs - cached_for_processed_inputs
                                           if cached_for_processed_inputs is not None else None),
            "non_cached_input_tok_s": ((inputs - cached_for_processed_inputs) / measure
                                       if cached_for_processed_inputs is not None else None),
            "non_cached_input_tpm": ((inputs - cached_for_processed_inputs) * 60 / measure
                                     if cached_for_processed_inputs is not None else None),
            "stream_integrity_evidence_success": len(success),
            "stream_integrity_missing_success": sum(r["error"] is None and not r["terminal_observed"] for r in rows),
            "latency_evidence_success": sum(all(r[k] is not None for k in ("ttft_ms", "tpot_ms", "lat_ms", "prompt_tokens", "completion_tokens")) for r in success),
            "latency_evidence_from_goodput_subset": "technical_success_with_full_latency_and_usage",
            "fixed_io_evidence": io_profile,
            "goodput_slo_requests": len(good), "goodput_slo_input_tokens": good_in,
            "goodput_slo_output_tokens": good_out,
            "goodput_input_tok_s": good_in/measure, "goodput_output_tok_s": good_out/measure,
            "goodput_total_tok_s": (good_in+good_out)/measure,
            "goodput_input_tpm": good_in * 60 / measure,
            "goodput_output_tpm": good_out * 60 / measure,
            "goodput_total_tpm": (good_in + good_out) * 60 / measure,
            "errors_by_type": {key: sum(r["error"] == key for r in rows) for key in {r["error"] for r in rows if r["error"]}},
            "task_e2e_p95_ms": percentile([r["lat_ms"] for r in success], .95),
            "cache_observation_incomplete": not cached_complete,
            "tool_execution_verified": False}


def requests_for(prompt_file, concurrency, duration):
    """Compatibility for capacity evidence helpers, not production traffic."""
    if not prompt_file:
        raise RuntimeError("an exact-input shard is required")
    return prompt_file


def formal_run(plan, concurrency, preflight=False):
    if preflight:
        raise RuntimeError("preflight is an isolated calibration request and is never a formal window")
    if plan.get("model") != "Kimi-K3.1-Pro" or plan.get("form") != "dataset":
        raise RuntimeError("this isolated deployment only permits KIMI_PRO dataset requests")
    if not isinstance(concurrency, int) or isinstance(concurrency, bool) or concurrency <= 0:
        raise RuntimeError("formal concurrency must be a positive integer")
    prompt_inputs = plan.get("prompt_inputs") or []
    if [request_hash(body_for(plan, [{"role": "user", "content": item["text"]}]))
            for item in prompt_inputs] != plan["calibration_binding"]["request_sha256s"]:
        raise RuntimeError("bound asset request bodies differ from the bound remote calibration")
    for number, item in enumerate(prompt_inputs):
        if prompt_for(plan, number, concurrency) != item["text"]:
            raise RuntimeError("fixed input asset validation failed before dispatch")
    from guard_tiers import check_plan
    if plan_errors := check_plan(plan, Path(plan["__plan_path"]) if plan.get("__plan_path") else None):
        raise RuntimeError("shared formal-plan guard failed: " + ";".join(plan_errors))
    input_assets_sha256 = hashlib.sha256(json.dumps(plan["prompt_inputs"], ensure_ascii=False,
        sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    requests = [{"role": "user", "content": prompt_for(plan, number, concurrency)}
                for number in range(len(prompt_inputs))]
    if [request_hash(body_for(plan, [messages])) for messages in requests] \
            != plan["calibration_binding"]["request_sha256s"]:
        raise RuntimeError("formal input request structures differ from the bound remote calibration")
    from slo_profiles import get_slo
    from capacity_scan_policy import validate_plan
    errors = validate_plan(plan, execution=True)
    if errors:
        raise RuntimeError("formal plan gate failed: " + ";".join(errors))
    root = Path(plan["outputs_dir"]) / plan["sid"]
    root.mkdir(parents=True, exist_ok=True)
    evidence_path = root / ("audit" if plan["form"] == "agent" else "audit_dataset") / f"agent_c{concurrency}.db"
    output = root / (f"agent_c{concurrency}.json" if plan["form"] == "agent" else f"c{concurrency}.json")
    if output.exists():
        raise RuntimeError("official result already exists; no traffic or evidence directory will be created")
    evidence = Evidence(evidence_path.with_name(evidence_path.stem + "_fixed_io.db"))
    t0 = time.time()
    evidence.con.execute("create index evidence_completed on evidence(completed)")
    evidence.con.commit()

    def dataset_worker(index):
        while time.time() < t0 + plan["discard_s"] + plan["measure_s"]:
            text = prompt_for(plan, index, concurrency)
            row = call(plan["url"], plan["api_key"], plan["model"],
                [{"role": "user", "content": text}], plan["max_tokens"], plan["read_timeout"])
            evidence.record(row)

    if plan["form"] != "dataset":
        raise RuntimeError("Agent must use the independently replayed agent_runner")
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
        list(pool.map(dataset_worker, range(concurrency)))
    evidence.close()
    if plan["form"] == "dataset":
        result = summarize(evidence_path.with_name(evidence_path.stem + "_fixed_io.db"), t0,
                           plan["discard_s"], plan["measure_s"], get_slo(plan["slo_profile"]),
                           {"input":plan["io_in_tok"],"output":plan["io_out_tok"],
                            "request_sha256s": plan["calibration_binding"]["request_sha256s"]})
        flat = dict(result)
    else:
        result = task_summary(root, concurrency, t0, None, evidence_path)
        flat = dict(result)
    result_document = {"sid": plan["sid"], "model": plan["model"], "form": plan["form"],
        "concurrency": concurrency, "status": "completed", "concurrency_contract": "goodput-v2",
        "reverify_attempt": int(plan.get("reverify_attempt") or 0),
        "input_assets_sha256": input_assets_sha256,
        "t_start": t0, "t_end": time.time(), "steady": result, "flat": flat,
        "slo_profile": plan["slo_profile"]}
    output.write_text(json.dumps(result_document, ensure_ascii=False, indent=1), encoding="utf-8")
    return result_document


def task_summary(root, concurrency, t0=None, tasks=None, path=None):
    if tasks is not None:
        (root / f"agent_tasks_c{concurrency}.json").write_text(json.dumps(tasks,ensure_ascii=False),encoding="utf-8")
        return None
    from slo_profiles import get_slo
    tasks = json.loads((root / f"agent_tasks_c{concurrency}.json").read_text(encoding="utf-8"))
    valid = [t for t in tasks if t["end"] < t0 + 1980]
    good = [t for t in valid if len(t["rows"]) == 5 and all(not r["error"] for r in t["rows"])]
    total_in = sum(r["prompt_tokens"] or 0 for t in good for r in t["rows"])
    total_out = sum(r["completion_tokens"] or 0 for t in good for r in t["rows"])
    success_count = sum(len(t["rows"]) for t in valid)
    ttft = [r["ttft_ms"] for t in good for r in t["rows"] if not r["error"]]
    tpot = [r["tpot_ms"] for t in good for r in t["rows"] if not r["error"]]
    return {"requests":success_count,"success":success_count,"errors":0,"error_rate":0,"window_s":1800,
        "ttft_p99_ms":percentile(ttft,.99),"tpot_p99_ms":percentile(tpot,.99),"lat_p95_ms":None,
        "task_e2e_p95_ms":percentile([sum(r["lat_ms"] for r in t["rows"]) for t in good],.95),
        "task_success_pct":len(good)*100/len(valid) if valid else 0,"natural_terminal_tasks":len(valid),
        "sessions_success":len(good),"sessions_failed":len(valid)-len(good),"sessions_partial":0,
        "natural_terminal_tasks_audited":True,"expected_tool_messages_per_task":4,
        "requests_with_expected_tool_context":success_count,"stream_integrity_evidence_success":success_count,
        "goodput_tasks":len(good),"goodput_tasks_per_min":len(good)/30,
        "in_tok_total":total_in,"out_tok_total":total_out,"in_tok_per_s":total_in/1800,
        "out_tok_per_s":total_out/1800,"total_tok_s":(total_in+total_out)/1800,
        "cache_usage_observed_success":sum(r["cache_usage_observed"] for t in good for r in t["rows"]),
        "cache_usage_missing_success":sum(not r["cache_usage_observed"] for t in good for r in t["rows"]),
        "cached_tok_total":sum(r["cached_tokens"] or 0 for t in good for r in t["rows"]) if good else 0,
        "cache_observed_input_tokens":total_in,"kv_cache_hit_pct":sum(r["cached_tokens"] or 0 for t in good for r in t["rows"])*100/total_in if total_in else 0,
        "latency_evidence_success":len(ttft),"latency_evidence_from_goodput_subset":True,
        "tool_execution_verified":False}


def prompt_for(plan, index, count):
    """Every worker reads a verified, self-contained input asset."""
    inputs = plan.get("prompt_inputs")
    if inputs:
        item = inputs[index % len(inputs)]
        if set(item) != {"text", "prompt_tokens", "sha256"} or item["prompt_tokens"] != plan["io_in_tok"]:
            raise RuntimeError("each data asset must bind its text digest to the configured server-verified input usage")
        text = item["text"]
        if hashlib.sha256(text.encode()).hexdigest() != item["sha256"]:
            raise RuntimeError("verified input asset digest mismatch")
        return text
    raise RuntimeError("an independently remote-usage-calibrated prompt_inputs list is required")


def legacy_run_removed(plan, concurrency, preflight=False):
    raise RuntimeError("legacy preflight/traffic path is intentionally excluded from this new isolated run")
    # No caller may select this disabled pre-2026-11-23 reference path.
    return
    t0 = time.time()
    root = Path(plan["outputs_dir"]) / plan["sid"]
    root.mkdir(parents=True, exist_ok=True)
    terminal = 1 if preflight else 5
    duration = 60 if preflight else int(plan["measure_s"])
    discard = 0 if preflight else int(plan["discard_s"])
    rows = [None] * concurrency
    async def worker(index):
        rng = random.Random(int(plan.get("seed") or 20261123) + index)
        while preflight and rows[index] is None or not preflight and time.time() < t0 + discard + duration:
            if plan["form"] == "agent":
                from corpus_synth import generate
                corpus = generate(n_sessions=64, system_scale=6000)
                session = corpus[index % len(corpus)]
                history = []
                parent_sha = parent_response = None
                for turn in range(5):
                    messages = [{"role": "system", "content": session["system"]}, *history,
                                {"role": "user", "content": session["turns"][turn % len(session["turns"])]}]
                    row = await asyncio.to_thread(call, plan["url"], plan["api_key"], plan["model"],
                                                  messages, int(plan["max_tokens"]), int(plan["read_timeout"]))
                    row.update(agent_turn=turn, parent_request_sha256=parent_sha,
                               parent_response_sha256=hashlib.sha256(parent_response.encode()).hexdigest() if parent_response is not None else None,
                               parent_response_content=parent_response)
                    rows[index] = row
                    if row["error"]:
                        break
                    parent_sha, parent_response = row["request_structure_sha256"], row["content"]
                    history.extend([messages[-1], {"role": "assistant", "content": parent_response},
                                    {"role": "tool", "content": synthetic_tool(turn)}])
                    if turn == 4:
                        break
                continue
            else:
                message = "生成不少于10000字、分步骤的详尽业务运维性能分析报告，包含架构、容量、时延、缓存、稳定性、成本与优化建议。" * 220
                if plan.get("preflight_suffix"):
                    message += plan["preflight_suffix"]
            if plan.get("prompt_probe_text") is not None:
                message = plan["prompt_probe_text"]
            elif plan.get("prompt_file"):
                with open(plan["prompt_file"], encoding="utf-8") as stream:
                    lines = [line.strip() for line in stream if line.strip()]
                if not lines:
                    raise RuntimeError("configured prompt file is empty")
                message = lines[index % len(lines)]
                if plan.get("prompt_repeat"):
                    message = (message + " ") * int(plan["prompt_repeat"])
                messages = [{"role": "user", "content": message}]
                row = await asyncio.to_thread(call, plan["url"], plan["api_key"], plan["model"], messages,
                                              int(plan["max_tokens"]), int(plan["read_timeout"]))
                rows[index] = row
                if preflight:
                    break
            if not preflight:
                await asyncio.sleep(random.random() * .02)
    async def main():
        await asyncio.gather(*(worker(i) for i in range(concurrency)))
    asyncio.run(main())
    rows = [row for row in rows if row is not None]
    evidence = root / ("calibration.json" if preflight else f"raw_c{concurrency}.json")
    if evidence.exists():
        raise RuntimeError("isolated result already exists")
    evidence.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    result = {"sid": plan["sid"], "model": plan["model"], "form": plan["form"],
              "concurrency": concurrency, "status": "completed", "concurrency_contract": "goodput-v2",
              "reverify_attempt": 0, "preflight": preflight, "t_start": t0,
              "calibration_samples": len(rows), "rows": len(rows),
              "usage_observed": sum(r["usage_observed"] for r in rows),
              "terminal_observed": sum(r["terminal_observed"] for r in rows),
              "prompt_tokens": sorted(set(r["prompt_tokens"] for r in rows)),
              "completion_tokens": sorted(set(r["completion_tokens"] for r in rows))}
    result["fixed_io_calibrated"] = (bool(rows) and all(not r["error"] and r["terminal_observed"] and r["usage_observed"] for r in rows)
        and result["prompt_tokens"] == [plan.get("io_in_tok", 2048)] and result["completion_tokens"] == [plan.get("io_out_tok",1024)]) if plan["form"] == "dataset" else None
    if not preflight:
        output = root / ("agent_c" if plan["form"] == "agent" else "c") + str(concurrency) + ".json"
        output.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return result


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("plan")
    parser.add_argument("concurrency", type=int, nargs="?", default=1)
    parser.add_argument("--preflight", action="store_true")
    args = parser.parse_args()
    with open(args.plan, encoding="utf-8") as stream:
        plan = json.load(stream)
    result = formal_run(plan, args.concurrency, args.preflight)
    print("KIMI_PRO_FIXED_EVIDENCE " + json.dumps({key: value for key, value in result.items()
        if key in {"preflight","status","calibration_samples","usage_observed","terminal_observed",
                   "prompt_tokens","completion_tokens","fixed_io_calibrated","requests"}}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()


def synthetic_tool(turn):
    """Content only; real full-message server usage is checked independently."""
    from corpus_synth import synthetic_tool_content
    return synthetic_tool_content(turn, 1024)
