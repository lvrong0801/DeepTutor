#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""单档位压测执行器(拐点扫荡专用)

用法:
    python tier_runner.py <plan.json> <concurrency> [--tag 备注]

与平台生成的 perf_test.py 的差异(均是踩过的坑):
1. **number 不再截断时间窗口**: 旧模板 number=120 让高档位只跑几十秒就收工,
   evalscope 语义是 "number 与 duration 谁先到谁停", 导致高档位样本严重不足。
   这里按 conc×duration×3 给足请求量, 由 duration 决定窗口长度。
2. **不设 total_timeout**: 旧模板 total_timeout=120 被 evalscope 映射为单请求
   全生命周期超时(http_client), 会把正常排队的长请求记成失败, 污染错误率。
   这里只保留 read_timeout(单次读流空闲超时), 且默认放宽到 600s。
3. **产物按档位隔离**: outputs/<sid>/c<conc>/, 不会被下一档 rmtree 掉。
4. **代理变量进程内清空**: evalscope 的 aiohttp 会读 trust_env, 沙箱代理会导致内网
   地址 403(本机/服务器通用)。
"""
import json
import os
import shutil
import sys
import time
import traceback
import base64
import pickle


def _response_chunks(value):
    if not value:
        return []
    if not isinstance(value, str):
        return value if isinstance(value, list) else []
    try:
        chunks = json.loads(value)
    except (ValueError, TypeError):
        try:
            chunks = pickle.loads(base64.b64decode(value))
        except Exception:
            return []
    return chunks if isinstance(chunks, list) else [chunks]


def _usage_observed(value):
    return any(isinstance(chunk, dict) and isinstance(chunk.get("usage"), dict)
               for chunk in _response_chunks(value))


def _cached_tokens(value):
    usage = None
    for chunk in _response_chunks(value):
        if isinstance(chunk, dict) and isinstance(chunk.get("usage"), dict):
            usage = chunk["usage"]
    if usage is None:
        return None
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
    if cached is None:
        cached = usage.get("cached_tokens")
    if cached is None:
        cached = usage.get("prompt_cache_hit_tokens")
    return max(0, int(cached)) if cached is not None else None

for _k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy"):
    os.environ.pop(_k, None)
os.environ["NO_PROXY"] = "*"
os.environ["no_proxy"] = "*"

RESULT_PREFIX = "PERF_RESULT_JSON::"


def _find_db(outputs_dir, name):
    """定位本次运行的 evalscope 逐请求库（benchmark_data.db）。"""
    import glob
    cands = glob.glob(os.path.join(outputs_dir, name, "*/benchmark_data.db"))
    cands += glob.glob(os.path.join(outputs_dir, name, "benchmark_data.db"))
    cands = [c for c in cands if os.path.getsize(c) > 0]
    if not cands:
        return None
    return max(cands, key=os.path.getmtime)


def compute_db_metrics(db_path, discard_s=0, measure_s=None, slo=None, wall_t0=None):
    """从同一逐请求库计算全窗或稳态指标；多 shard 共用这个算法."""
    """从逐请求库重算"稳态窗"指标: 丢弃前 discard_s 秒(冷 KV cache/队列填充),
    只统计其后 measure_s 秒。

    依据(2026-11-06 用 30min 水位档实测): 首个 5min 的 TTFT p95 比稳态高 3%~67%
    (GLM c259: 1068ms → 638ms), 5min 之后各 5min 窗极差 ≤6.6%。所以先弃用再统计,
    否则报告里的 P95 是被冷启动污染过的。
    """
    import sqlite3
    import statistics
    con = sqlite3.connect(db_path)
    try:
        rows = [dict(zip(
            ("start", "completed", "ttft", "lat", "out", "ok", "inp", "tpot", "response", "itls"), r))
            for r in con.execute(
                "select start_time, completed_time, first_chunk_latency, latency, "
                "completion_tokens, success, prompt_tokens, time_per_output_token, "
                "response_messages, inter_token_latencies from result")]
    finally:
        con.close()
    rows = [r for r in rows if r["start"] is not None and r["completed"] is not None]
    if not rows:
        return None
    t0 = min(r["start"] for r in rows)
    lo = t0 + discard_s
    hi = lo + float(measure_s) if measure_s else None
    sel = [r for r in rows if lo <= r["completed"] < (hi if hi is not None else float("inf"))]
    actual_hi = max(r["completed"] for r in sel) if sel else lo
    if measure_s:
        # Keep the published steady window fixed; wall-clock drift is recorded separately.
        if actual_hi < hi - 5:
            return {"window_s": 0, "discard_s": discard_s, "measure_s": measure_s,
                    "requests": 0, "insufficient_window": True,
                    "window_end_short_s": round(hi - actual_hi, 1)}
    span = float(measure_s or max(1, actual_hi - lo))
    if not sel:
        return {"window_s": 0.0, "discard_s": discard_s, "requests": 0,
                "insufficient_window": True}
    ok = [r for r in sel if r["ok"]]
    ttft = sorted(r["ttft"] * 1000 for r in ok if r["ttft"] is not None)
    lat = sorted(r["lat"] * 1000 for r in ok if r["lat"] is not None)
    tpot = []
    for r in ok:
        if r["tpot"] is not None:
            tpot.append(float(r["tpot"]) * 1000)
        elif r["lat"] is not None and r["ttft"] is not None and (r["out"] or 0) > 1:
            tpot.append((r["lat"] - r["ttft"]) * 1000 / (r["out"] - 1))
    tpot.sort()
    tok = sum(r["out"] or 0 for r in ok)
    in_tok = sum(r["inp"] or 0 for r in ok)
    cached_values = [_cached_tokens(r["response"]) for r in ok]
    cached = sum(value for value in cached_values if value is not None)
    usage_rows = [r for r in ok if _usage_observed(r["response"])]
    throughput = [r for r in ok if r["lat"] is not None and (r["out"] or 0) > 0]
    itls = []
    itl_source = "逐请求 inter_token_latencies"
    for r in ok:
        try:
            samples = json.loads(r["itls"]) if isinstance(r["itls"], str) else (r["itls"] or [])
            itls.extend(float(x) * 1000 for x in samples)
        except (ValueError, TypeError):
            pass
    if not itls:
        itls = [(r["lat"] * 1000) / r["out"] for r in throughput if r["out"] > 0]
        itl_source = "E2E latency/output_tokens 复算，非原始 ITL 序列"
    slo = slo or {}
    def row_tpot(r):
        return (float(r["tpot"]) if r["tpot"] is not None
                else ((r["lat"] - r["ttft"]) / (r["out"] - 1)
                      if r["lat"] is not None and r["ttft"] is not None and (r["out"] or 0) > 1
                      else None))

    goodput_rows = [r for r in ok if r["ttft"] is not None and r["lat"] is not None
                    and r["ttft"] * 1000 <= (slo.get("ttft_p99_ms") or float("inf"))
                    and (slo.get("e2e_p95_ms") is None
                         or r["lat"] * 1000 <= slo["e2e_p95_ms"])
                    and row_tpot(r) is not None
                    and row_tpot(r) * 1000 <= (slo.get("tpot_p99_ms") or float("inf"))]

    def pct(v, p):
        return v[min(len(v) - 1, int(round(p * (len(v) - 1))))] if v else None

    # EvalScope 当前用 monotonic 秒入库，JSON t_start 用 epoch 秒。
    # 速率/窗口选择必须用原时间轴；对外/Grafana 仅映射时间字段，不拼接或改写原始库。
    epoch_t0 = float(t0 if wall_t0 is None else wall_t0)
    epoch_delta = epoch_t0 - t0
    return {
        "window_s": round(span, 1), "t_start": epoch_t0, "t_steady_start": lo + epoch_delta,
        "t_steady_end": hi + epoch_delta if hi is not None else None,
        "t_end": actual_hi + epoch_delta,
        "raw_t_start": t0, "raw_t_steady_start": lo,
        "raw_t_steady_end": hi, "raw_t_end": actual_hi,
        "time_origin": "runner_wall_t0_aligned_to_sqlite_min_start",
        "discard_s": discard_s,
        "measure_s": measure_s, "selection": "completed_in_steady_window",
        "requests": len(sel), "success": len(ok), "failed_requests": len(sel) - len(ok),
        "errors": len(sel) - len(ok),
        "error_rate": round((len(sel) - len(ok)) * 100 / len(sel), 2),
        "rps": round(len(sel) / span, 2), "out_tok_per_s": round(tok / span, 1),
        "in_tok_per_s": round(in_tok / span, 1), "input_tok_s": round(in_tok / span, 1),
        "tok_s": round(tok / span, 1), "total_tok_s": round((tok + in_tok) / span, 1),
        "total_tok_per_s": round((tok + in_tok) / span, 1),
        "out_tok_total": tok, "in_tok_total": in_tok,
        "avg_lat_ms": round(statistics.mean(lat), 1) if lat else None,
        "lat_min_ms": round(min(lat), 1) if lat else None,
        "lat_max_ms": round(max(lat), 1) if lat else None,
        "p50_ms": round(pct(lat, 0.50), 1) if lat else None,
        "p95_ms": round(pct(lat, 0.95), 1) if lat else None,
        "p99_ms": round(pct(lat, 0.99), 1) if lat else None,
        "ttft_avg_ms": round(statistics.mean(ttft), 1) if ttft else None,
        "ttft_p95_ms": round(pct(ttft, 0.95), 1) if ttft else None,
        "ttft_p99_ms": round(pct(ttft, 0.99), 1) if ttft else None,
        "lat_p95_ms": round(pct(lat, 0.95), 1) if lat else None,
        "lat_p99_ms": round(pct(lat, 0.99), 1) if lat else None,
        "e2e_p95_ms": round(pct(lat, 0.95), 1) if lat else None,
        "e2e_p99_ms": round(pct(lat, 0.99), 1) if lat else None,
        "tpot_avg_ms": round(statistics.mean(tpot), 2) if tpot else None,
        "itl_avg_ms": round(statistics.mean(itls), 2) if itls else None,
        "tpot_samples": len(tpot),
        "tpot_source": ("逐请求 time_per_output_token"
                        if sum(r["tpot"] is not None for r in ok) == len(ok)
                        else "混合：直采 TPOT + 可复算的 (latency-TTFT)/(output_tokens-1) 补充"),
        "itl_source": itl_source,
        "itl_samples": len(itls),
        "cache_usage_observed": bool(ok) and all(
            _usage_observed(r["response"])
            or r["inp"] is not None and r["out"] is not None for r in ok),
        "usage_observed_success": len([r for r in ok if _usage_observed(r["response"])
                                       or r["inp"] is not None and r["out"] is not None]),
        "usage_missing_success": len([r for r in ok if not _usage_observed(r["response"])
                                      and (r["inp"] is None or r["out"] is None)]),
        "cache_usage_observed_success": sum(value is not None for value in cached_values),
        "cache_usage_missing_success": sum(value is None for value in cached_values),
        "tpot_p95_ms": round(pct(tpot, 0.95), 2) if tpot else None,
        "tpot_p99_ms": round(pct(tpot, 0.99), 2) if tpot else None,
        "avg_in_tokens": round(in_tok / len(ok), 1) if ok else None,
        "avg_out_tokens": round(tok / len(ok), 1) if ok else None,
        "avg_out_tok": round(tok / len(ok), 1) if ok else None,
        "gen_rate_tok_s": round(statistics.mean(
            [(r["out"] or 0) / r["lat"] for r in throughput]), 2) if throughput else None,
        "kv_cache_hit_pct": round(cached * 100 / in_tok, 4) if in_tok else None,
        "cached_tok_total": cached, "cache_measurement": "真实嵌套 usage；与全窗面板口径可能不同",
        "errors_by_type": {"request_failed": len(sel) - len(ok)},
        "goodput_slo_requests": len(goodput_rows),
        "goodput_slo_input_tokens": sum(r["inp"] or 0 for r in goodput_rows),
        "goodput_slo_output_tokens": sum(r["out"] or 0 for r in goodput_rows),
        "goodput_slo_dimensions": ["ttft", "e2e", "tpot"],
        "goodput_output_tok_s": round(sum(r["out"] or 0 for r in goodput_rows) / span, 2),
        "goodput_input_tok_s": round(sum(r["inp"] or 0 for r in goodput_rows) / span, 2),
        "goodput_total_tok_s": round(sum((r["inp"] or 0) + (r["out"] or 0) for r in goodput_rows) / span, 2),
    }


def steady_metrics(db_path, discard_s, measure_s=None, slo=None, wall_t0=None):
    return compute_db_metrics(db_path, discard_s, measure_s, slo, wall_t0=wall_t0)


def ser(obj):
    if obj is None or isinstance(obj, (dict, list)):
        return obj
    if hasattr(obj, "to_dict"):
        return obj.to_dict()
    if hasattr(obj, "model_dump"):
        return obj.model_dump(by_alias=True)
    try:
        return dict(obj)
    except Exception:
        return str(obj)


def main():
    plan_path = sys.argv[1]
    conc = int(sys.argv[2])
    tag = sys.argv[3] if len(sys.argv) > 3 else ""
    plan = json.load(open(plan_path, encoding="utf-8"))
    slo_limits = {}
    if plan.get("slo_profile"):
        try:
            from slo_profiles import get_slo
            slo_limits = get_slo(plan["slo_profile"])
        except ImportError:
            pass

    from evalscope.perf.arguments import Arguments
    from evalscope.perf.main import run_perf_benchmark

    sid = plan["sid"]
    duration = int(plan.get("duration") or 100)
    max_tokens = int(plan.get("max_tokens") or 512)
    # 请求量口径（2026-11-06 泛化矩阵）:
    #   plan.requests 存在 → 请求数驱动（固定 IO 矩阵必须这样: 64K 输入单请求几十秒，
    #   按时长定窗永远等不到完成，点与点之间也不可比）；
    #   否则沿用闭环保底 conc×duration×3，保证 duration 是唯一窗口边界。
    if plan.get("requests_policy") == "duration":
        # 保证供给管足够跑满定窗且文件可反复循环取行；不能用短输入采样封顶提前退出。
        duration_floor = int(plan.get("discard_s") or 0) + int(plan.get("measure_s") or 0)
        duration = max(duration, duration_floor) if duration_floor else duration
        number = max(1000, conc * duration * 3)
    elif plan.get("requests_policy") == "io":
        # 固定 IO 矩阵: 每档请求数随输入长度与并发变化（短档 3×conc，长档 2×conc 且封顶 48），
        # 且 c≤16 的档位再按"单点时长预算"裁剪样本（长输出串行档否则会跑到 20+ 分钟），
        # 见 io_profiles.requests_for 的口径说明。
        from io_profiles import requests_for
        mk = plan.get("model_key")
        if not mk:
            parts = str(plan.get("sid") or "").split("-")
            mk = parts[1] if len(parts) >= 2 else None   # S-<KEY>-GEN_xxx
        number = requests_for(int(plan.get("io_in_tok") or 1024), conc,
                              out_tok=int(plan.get("io_out_tok") or 0) or None, model=mk)
    elif plan.get("requests"):
        number = int(plan["requests"])
    else:
        number = max(1000, conc * duration * 3)

    out_root = plan["outputs_dir"]
    tier_dir = os.path.join(out_root, sid)
    os.makedirs(tier_dir, exist_ok=True)

    # 2026-11-04 多 key 分片: plan 可带 api_keys 列表(网关按 key 限并发)。
    # evalscope 单进程只认一个 api_key, 无法按 worker 分 key —— 因此多 key 档位
    # 由 sweep_orchestrator 拆成多个子进程(每 key 一个)并发跑、结果合并, 见 orchestrator 的
    # multi-key 分支; 本 runner 按 env TIER_KEY_IDX 选 key(默认 0 = 老 plan 行为不变),
    # 且 name 加 key 后缀避免多 shard 同名目录撞 benchmark_data.db。
    keys = plan.get("api_keys") or []
    key_suffix = ""
    if keys:
        idx = int(os.environ.get("TIER_KEY_IDX") or 0) % len(keys)
        plan = dict(plan)
        plan["api_key"] = keys[idx]
        key_suffix = f".k{idx}"
        print(f"[tier] multi-key: use key #{idx + 1}/{len(keys)}", flush=True)

    # 重测同一档位时必须清掉上次的 evalscope 产物: 同名目录里的 benchmark_data.db
    # 已存在会让 evalscope 直接 FileExistsError 退出(实测 2026-11-03 复测即撞)。
    # 只删本档自己的目录, 不影响其它档位 —— 这正是旧模板 rmtree(outputs) 的修正点。
    stale = os.path.join(tier_dir, "evalscope", f"{sid}-c{conc}" + key_suffix)
    if os.path.isdir(stale):
        shutil.rmtree(stale, ignore_errors=True)

    kwargs = dict(
        model=plan["model"],
        url=plan["url"],
        api="openai",
        api_key=plan.get("api_key") or None,
        parallel=conc,
        number=number,
        duration=duration,
        max_tokens=max_tokens,
        # 固定 IO 矩阵: min_tokens 拉到与 max_tokens 一致，逼后端出满长度，
        # 否则模型自己提前收尾会让"1K/1K"变成"1K/300"，吞吐与 TPOT 全部失真
        min_tokens=int(plan.get("io_out_tok") or 1) if plan.get("io_profile") else 1,
        # 2026-11-06 DS 实测: 它的上游服务不认 min_tokens（GLM 认），输出提前 EOS 只到 830/1024。
        # ignore_eos 是 vLLM/SGLang 通用开关，两个入口同时给，保证"输出严格 1K"跨模型可比。
        extra_args={"ignore_eos": True} if plan.get("io_profile") else None,
        stream=True,
        read_timeout=int(plan.get("read_timeout") or 600),
        connect_timeout=30,
        num_workers=0,
        name=f"{sid}-c{conc}" + key_suffix,
        outputs_dir=os.path.join(tier_dir, "evalscope"),
        no_timestamp=True,
    )
    if plan.get("tokenizer_path"):
        kwargs.update(
            dataset="random",
            tokenizer_path=plan["tokenizer_path"],
            min_prompt_length=int(plan.get("min_prompt_length") or 512),
            max_prompt_length=int(plan.get("max_prompt_length") or 1024),
        )
    elif plan.get("prompt_file"):
        # 2026-11-06 泛化矩阵: 每行一条互异 prompt（防前缀缓存全命中），行数 ≥ 本档请求数
        # 2026-11-07 修复: evalscope 默认 max_prompt_length=131072(在 line_by_line 无
        # tokenizer 时按"字符数"过滤)。64K/128K 行长 24 万/56 万字符 > 13.1 万,整批被
        # skip → "Dataset is empty!"。按 io_in_tok 放 16x 字符冗余上限(英文长文档
        # 每 tok 约 3~4 字符, 16x 有 4 倍冗余), min=0。
        io_in = int(plan.get("io_in_tok") or 1024)
        kwargs.update(dataset="line_by_line", dataset_path=plan["prompt_file"],
                      min_prompt_length=int(plan.get("min_prompt_length") or 0),
                      max_prompt_length=int(plan.get("max_prompt_length") or io_in * 16))
    else:
        kwargs.update(dataset="line_by_line", prompt=plan.get("prompt") or "用三句话解释什么是性能测试")

    print(f"[tier] sid={sid} conc={conc} number={number} duration={duration}s "
          f"max_tokens={max_tokens} tag={tag}"
          + (f" io={plan['io_profile']}({plan.get('io_in_tok')}/{plan.get('io_out_tok')})"
             if plan.get("io_profile") else ""), flush=True)

    t0 = time.time()
    try:
        results = run_perf_benchmark(Arguments(**kwargs))
    except Exception:
        err = traceback.format_exc(limit=3)
        print(err, flush=True)
        payload = {"concurrency": conc, "status": "failed", "error": err[-2000:],
                   "wall_s": round(time.time() - t0, 1),
                   "t_start": round(t0, 1), "t_end": round(time.time(), 1)}
        print(RESULT_PREFIX + json.dumps(payload, ensure_ascii=False), flush=True)
        sys.exit(1)

    run = next(iter((results or {}).values()), {})
    metrics = ser(run.get("metrics")) or {}
    pct = run.get("percentiles")
    rows = getattr(pct, "rows", None)
    if rows is None:
        rows = pct if isinstance(pct, list) else []

    pct_rows = [ser(r) for r in rows]

    def _p95(key):
        for r in pct_rows:
            if r.get("Percentiles") == "95%":
                return r.get(key)
        return None

    def _pct(key, label):
        for r in pct_rows:
            if r.get("Percentiles") == label:
                return r.get(key)
        return None

    def _p99(key):
        return _pct(key, "99%")

    def _ms(v):
        return round(v * 1000, 1) if isinstance(v, (int, float)) else None

    total = metrics.get("Total Requests") or 0
    failed = metrics.get("Failed Requests") or 0
    payload = {
        "sid": sid,
        "concurrency": conc,
        "concurrency_contract": "goodput-v1",
        "status": "completed",
        "wall_s": round(time.time() - t0, 1),
        # 起止 epoch 秒（2026-11-06 加）: 供 monitor/join_tiers.py 把服务端 Grafana 指标
        # 按同一时间窗对齐到这一档，出"客户端时延 vs 服务端排队/KV/吞吐"的对照表
        "t_start": round(t0, 1),
        "t_end": round(time.time(), 1),
        "duration_planned": duration,
        "number_planned": number,
        "max_tokens": max_tokens,
        "slo_profile": plan.get("slo_profile"),
        "cache_state": plan.get("cache_state"),
        "form": plan.get("form"),
        "capacity_unit": plan.get("capacity_unit"),
        "io_profile": plan.get("io_profile"),
        "metrics": metrics,
        "percentiles": pct_rows,
        # 归一后的关键指标, 便于汇总/报告直接取用(与平台 metrics 映射同口径)
        "flat": {
            "total_requests": total,
            "failed_requests": failed,
            "error_rate": round(failed * 100 / total, 2) if total else None,
            "rps": metrics.get("Req Throughput (req/s)"),
            "tok_s": metrics.get("Output Throughput (tok/s)"),
            # 客户报告用的口径（2026-11-06 补）: 总吞吐=输入+输出、TPOT、ITL、p99
            "total_tok_s": metrics.get("Total Throughput (tok/s)"),
            "tpot_avg_ms": metrics.get("Avg TPOT (ms)"),
            "tpot_p95_ms": _p95("TPOT (ms)") or _p95("TPOT(ms)"),
            "tpot_p99_ms": _p99("TPOT (ms)") or _p99("TPOT(ms)"),
            "itl_avg_ms": metrics.get("Avg ITL (ms)"),
            "ttft_avg_ms": metrics.get("Avg TTFT (ms)"),
            "ttft_p95_ms": _p95("TTFT (ms)"),
            "ttft_p99_ms": _p99("TTFT (ms)"),
            "p95_ms": _ms(_p95("Latency (s)")),
            "p99_ms": _ms(_p99("Latency (s)")),
            "e2e_p95_ms": _ms(_p95("Latency (s)")),
            "e2e_p99_ms": _ms(_p99("Latency (s)")),
            "cache_hit_pct": next((v for k, v in metrics.items()
                                   if "cache" in k.lower() and "hit" in k.lower()), None),
            "avg_in_tokens": metrics.get("Avg Input Tokens"),
            "avg_out_tokens": metrics.get("Avg Output Tokens"),
            "test_duration_s": metrics.get("Test Duration (s)"),
        },
    }
    # ── 低样本标注（2026-11-06）: 矩阵场景同样适用 ──
    #   矩阵按请求数驱动，低并发档样本本就少；样本不足时 p95/p99 只是"几个数里的最大值"，
    #   报告里必须显式标注，不能让客户把它当成稳定分位数。
    fl0 = payload.setdefault("flat", {})
    succ0 = max(0, (total or 0) - (failed or 0))
    ratio = float(plan.get("min_success_ratio") or 0)
    if ratio and succ0 < int(number * ratio):
        fl0["sample_flag"] = (f"成功 {succ0}/{number} < 下限 {int(number * ratio)}（按 {ratio:.0%} 计）, "
                              f"该档 p95/p99 按低置信度引用")
        print("[tier] !!! " + fl0["sample_flag"], flush=True)
    if not fl0.get("sample_flag") and 0 < succ0 < 20:
        # 低并发长输出档按时间预算裁到 4~8 个样本（见 io_profiles.requests_for），
        # 这些点只说明"单流基线有多快"，分位数没有统计意义
        fl0["sample_flag"] = f"成功 {succ0} 个 < 20, 仅作单流基线, 不参与 p95/p99 横比"
        print("[tier] !!! " + fl0["sample_flag"], flush=True)

    # ── 稳态窗重算（2026-11-06）: 有 discard_s 的计划才有, 老 plan 行为不变 ──
    discard_s = int(plan.get("discard_s") or 0)
    if discard_s > 0:
        try:
            db = _find_db(kwargs["outputs_dir"], kwargs["name"])
            st = steady_metrics(db, discard_s, plan.get("measure_s"), slo_limits,
                                wall_t0=t0) if db else None
        except Exception as e:
            print(f"[tier] steady 重算失败(不影响主指标): {e}", flush=True)
            st = None
        if st:
            payload["steady"] = st
            fl = payload["flat"]
            fl["steady_discard_s"] = st.get("discard_s")
            fl["steady_window_s"] = st.get("window_s")
            fl["steady_requests"] = st.get("requests")
            fl["steady_error_rate"] = st.get("error_rate")
            fl["steady_rps"] = st.get("rps")
            fl["steady_tok_s"] = st.get("tok_s")
            fl["steady_ttft_avg_ms"] = st.get("ttft_avg_ms")
            fl["steady_ttft_p95_ms"] = st.get("ttft_p95_ms")
            fl["steady_lat_p95_ms"] = st.get("lat_p95_ms")
            fl["steady_total_tok_s"] = st.get("total_tok_s")
            fl["steady_cached_tok_total"] = st.get("cached_tok_total")
            mins = int(plan.get("min_success_requests") or 0)
            if mins and (st.get("success") or 0) < mins:
                fl["sample_flag"] = (f"有效窗成功请求 {(st.get('success') or 0)} < 下限 {mins}, "
                                     f"p99 样本不足, 该档结论请按低置信度引用")
                print("[tier] !!! " + fl["sample_flag"], flush=True)

    # ── Grafana 服务端实测嵌入 (V2 架构修订 2026-11-09 15:10) ───────
    # 压测机 101.201.72.11 访问不到 10.99.134.3 (公司内网) Grafana, 因此
    # 不在压测机进程内嵌 Grafana. 改为:
    #   - 压测机: 只产 c{n}.json (已含 t_start/t_end), 不内嵌 Grafana
    #   - 本地侧: limit_break/grafana_watcher.py 轮询 results_limit_break,
    #     发现新档就调 grafana_embed 采集, 把 flat.grafana 字段写回该 json
    #     并 sftp 推回压测机 (同步副本)
    # 产物文件物理位置: /root/perftest/all_v2/results_limit_break/<SID>/c{n}.json

    os.makedirs(tier_dir, exist_ok=True)
    out_name = f"c{conc}{key_suffix}.json"
    with open(os.path.join(tier_dir, out_name), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    print(RESULT_PREFIX + json.dumps(payload, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
