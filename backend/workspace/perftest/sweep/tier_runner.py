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

for _k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy"):
    os.environ.pop(_k, None)
os.environ["NO_PROXY"] = "*"
os.environ["no_proxy"] = "*"

RESULT_PREFIX = "PERF_RESULT_JSON::"


def prompt_length_cap(plan):
    """按evalscope真实过滤语义给预校准prompt_file设置长度上限。

    无tokenizer时evalscope 1.14.1按字符数而非token数过滤；必须读取本场景
    数据的最大行字符数，否则196K中文prompt即使max>196608仍会被全部过滤。
    """
    explicit = int(plan.get("max_prompt_length") or 0)
    if explicit:
        return explicit
    prompt_file = plan.get("prompt_file")
    if prompt_file and os.path.isfile(prompt_file):
        with open(prompt_file, encoding="utf-8") as f:
            max_chars = max((len(line.rstrip("\r\n")) for line in f if line.strip()), default=0)
        return max(131072, max_chars + 1)
    target = int(plan.get("io_in_tok_target") or plan.get("io_in_tok") or 0)
    return max(131072, int(target * 1.10) + 1)


def _find_db(outputs_dir, name):
    """定位本次运行的 evalscope 逐请求库（benchmark_data.db）。"""
    import glob
    cands = glob.glob(os.path.join(outputs_dir, name, "*/benchmark_data.db"))
    cands += glob.glob(os.path.join(outputs_dir, name, "benchmark_data.db"))
    cands = [c for c in cands if os.path.getsize(c) > 0]
    if not cands:
        return None
    return max(cands, key=os.path.getmtime)


def steady_metrics(db_path, discard_s, measure_s=None):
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
        rows = list(con.execute(
            "select start_time, completed_time, first_chunk_latency, latency, "
            "completion_tokens, success from result"))
    finally:
        con.close()
    rows = [r for r in rows if r[0] and r[1]]
    if not rows:
        return None
    t0 = min(r[0] for r in rows)
    lo = t0 + discard_s
    hi = lo + measure_s if measure_s else None
    sel = [r for r in rows if r[1] >= lo and (hi is None or r[1] <= hi)]
    if not sel:
        return {"window_s": 0.0, "discard_s": discard_s, "requests": 0,
                "insufficient_window": True}
    ok = [r for r in sel if r[5]]
    ttft = sorted(r[2] * 1000 for r in ok if r[2] is not None)
    lat = sorted(r[3] * 1000 for r in ok if r[3] is not None)
    tpot = [r[3] * 1000 / r[4] for r in ok if r[3] and r[4]]
    tok = sum(r[4] or 0 for r in sel)
    span = max(r[1] for r in sel) - lo
    span = span if span > 0 else (measure_s or 1)

    def pct(v, p):
        return v[min(len(v) - 1, int(round(p * (len(v) - 1))))] if v else None

    return {
        "window_s": round(span, 1),
        "discard_s": discard_s,
        "requests": len(sel),
        "success": len(ok),
        "error_rate": round((len(sel) - len(ok)) * 100 / len(sel), 2),
        "rps": round(len(sel) / span, 2),
        "tok_s": round(tok / span, 1),
        "ttft_avg_ms": round(statistics.mean(ttft), 1) if ttft else None,
        "ttft_p95_ms": round(pct(ttft, 0.95), 1) if ttft else None,
        "ttft_p99_ms": round(pct(ttft, 0.99), 1) if ttft else None,
        "lat_p95_ms": round(pct(lat, 0.95), 1) if lat else None,
        "lat_p99_ms": round(pct(lat, 0.99), 1) if lat else None,
        "tpot_avg_ms": round(statistics.mean(tpot), 2) if tpot else None,
    }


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

    from evalscope.perf.arguments import Arguments
    from evalscope.perf.main import run_perf_benchmark

    sid = plan["sid"]
    duration = int(plan.get("duration") or 100)
    max_tokens = int(plan.get("max_tokens") or 512)
    # 请求量口径（2026-11-06 泛化矩阵）:
    #   plan.requests 存在 → 请求数驱动（固定 IO 矩阵必须这样: 64K 输入单请求几十秒，
    #   按时长定窗永远等不到完成，点与点之间也不可比）；
    #   否则沿用闭环保底 conc×duration×3，保证 duration 是唯一窗口边界。
    if plan.get("requests_policy") == "io":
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
        kwargs.update(dataset="line_by_line", dataset_path=plan["prompt_file"],
                      max_prompt_length=prompt_length_cap(plan))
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
        "status": "completed",
        "wall_s": round(time.time() - t0, 1),
        # 起止 epoch 秒（2026-11-06 加）: 供 monitor/join_tiers.py 把服务端 Grafana 指标
        # 按同一时间窗对齐到这一档，出"客户端时延 vs 服务端排队/KV/吞吐"的对照表
        "t_start": round(t0, 1),
        "t_end": round(time.time(), 1),
        "duration_planned": duration,
        "number_planned": number,
        "max_tokens": max_tokens,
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
            "itl_avg_ms": metrics.get("Avg ITL (ms)"),
            "ttft_avg_ms": metrics.get("Avg TTFT (ms)"),
            "ttft_p95_ms": _p95("TTFT (ms)"),
            "ttft_p99_ms": _p99("TTFT (ms)"),
            "p95_ms": _ms(_p95("Latency (s)")),
            "p99_ms": _ms(_p99("Latency (s)")),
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
            st = steady_metrics(db, discard_s, plan.get("measure_s")) if db else None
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
            mins = int(plan.get("min_success_requests") or 0)
            if mins and (st.get("success") or 0) < mins:
                fl["sample_flag"] = (f"有效窗成功请求 {(st.get('success') or 0)} < 下限 {mins}, "
                                     f"p99 样本不足, 该档结论请按低置信度引用")
                print("[tier] !!! " + fl["sample_flag"], flush=True)

    os.makedirs(tier_dir, exist_ok=True)
    with open(os.path.join(tier_dir, f"c{conc}.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    print(RESULT_PREFIX + json.dumps(payload, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
