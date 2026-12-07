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
from pathlib import Path, PurePosixPath
from datetime import datetime, timezone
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


def _stream_integrity_observed(value):
    """Nonauthentication/parse success must still have explicit finish and EOF/DONE."""
    chunks = _response_chunks(value)
    if not chunks:
        return False
    terminal = False
    finish = False
    for chunk in chunks:
        if chunk == "[DONE]" or chunk in (b"data: [DONE]", "data: [DONE]"):
            terminal = True
        if isinstance(chunk, dict):
            response = chunk.get("response")
            if response in ("[DONE]", "data: [DONE]") or chunk.get("data") == "[DONE]":
                terminal = True
            for choice in chunk.get("choices") or []:
                finish |= bool(choice.get("finish_reason"))
    return terminal and finish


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


def result_contract(plan):
    from validate_tier import result_contract as shared_contract
    return shared_contract(plan)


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
    """流式读取原 SQLite，原固定窗、SLO goodput 与缓存完整性合同不变。"""
    from db_metrics_stream import compute_db_metrics as compute_stream_metrics, observe_usage_and_cache
    return compute_stream_metrics(db_path, discard_s, measure_s, slo, wall_t0,
                                  observations=observe_usage_and_cache)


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
        from slo_profiles import get_slo
        slo_limits = get_slo(plan["slo_profile"])
    if plan.get("exploration_mode") == "capacity_scan":
        from capacity_scan_policy import validate_plan
        errors = validate_plan(plan, execution=True)
        if errors:
            raise RuntimeError("正式寻峰计划守卫失败: " + "; ".join(errors))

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

    # 多 key 分片按实际分发器标识命名；单实例即使原列表含多 key，也禁止误造 .k0。: plan 可带 api_keys 列表(网关按 key 限并发)。
    # evalscope 单进程只认一个 api_key, 无法按 worker 分 key —— 因此多 key 档位
    # 由 sweep_orchestrator 拆成多个子进程(每 key 一个)并发跑、结果合并, 见 orchestrator 的
    # multi-key 分支; 本 runner 按 env TIER_KEY_IDX 选 key(默认 0 = 老 plan 行为不变),
    # 且 name 加 key 后缀避免多 shard 同名目录撞 benchmark_data.db。
    keys = plan.get("api_keys") or []
    shard_index = int(os.environ.get("TIER_KEY_IDX") or 0)
    key_suffix = f".k{shard_index}" if os.environ.get("TIER_MULTI_WORKER") == "1" else ""
    if keys:
        idx = shard_index % len(keys)
        plan = dict(plan)
        plan["api_key"] = keys[idx]
        key_suffix = f".k{idx}" if os.environ.get("TIER_MULTI_WORKER") == "1" else ""
        print(f"[tier] key #{idx + 1}/{len(keys)}; isolated suffix={key_suffix or '(single-worker)'}", flush=True)

    # 归档重跑的同层次数据保护：只接受在结果根内的档案，且实际 SHA 与一次性授权必须一致。
    manifest_rel = str((plan.get("rerun_evidence") or {}).get("manifest") or "")
    manifest_path = Path(out_root, manifest_rel).resolve()
    if manifest_rel:
        if not manifest_rel.startswith("evidence_archive/"):
            raise RuntimeError("归档必须从 evidence_archive/ 下核对，禁止任意路径")
        try:
            manifest_path.relative_to(Path(out_root).resolve() / "evidence_archive")
            # 多 key 分片的 conc 是实际子并发（如 256），授权目标始终是原始
            # 归档档 c512。先解析分发器注入的子进程令牌，绝不猜测分片所属档。
            token_parts = os.environ.get("TIER_RERUN_OVERRIDE", "").split(":")
            if (len(token_parts) != 4 or token_parts[0] != str(plan.get("run_id") or "")
                    or token_parts[1] != sid or not token_parts[2].isdigit()):
                raise RuntimeError("重跑 worker 缺本轮 run_id、原档 SID 与并发绑定")
            original_conc = int(token_parts[2])
            override = plan.get("rerun_evidence") or {}
            from archive_interrupted_exact_tier import validate_archive
            if (override.get("authorized_concurrency") != original_conc
                    or not validate_archive(manifest_path, expected_sid=sid,
                                            expected_conc=original_conc)):
                raise RuntimeError("重跑归档身份、原档并发或路径核对失败")
        except Exception as exc:
            raise RuntimeError("重跑归档路径、文件身份或 SHA 校验失败") from exc
    # 不再对旧 SQLite 做任何删除；无论有没有授权，归档后仍有残留都停下。
    stale = os.path.join(tier_dir, "evalscope", f"{sid}-c{conc}" + key_suffix)
    if os.path.isdir(stale):
        os.environ.pop("TIER_RERUN_OVERRIDE", None)
        # 归档迁移是管理员持锁后的独立动作；执行器绝不删除、改名或覆盖
        # 旧目录。即使有计划授权，任何残留也说明前置步骤未完成。
        raise RuntimeError("本档仍有原始 SQLite/worker 残留，保留并停下核验，禁止覆盖或删除")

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

    if int(plan.get("duration") or 0) >= (
            int(plan.get("discard_s") or 0) + int(plan.get("measure_s") or 0)) > 0:
        t0 = time.time()
        iso = datetime.fromtimestamp(t0, timezone.utc).isoformat()
        print(f"[tier-context] event=start sid={sid} conc={conc} model={plan['model']} "
              f"worker_pid={os.getpid()} dispatcher_pid={int(os.environ['TIER_DISPATCHER_PID'])} "
              f"queue_pid={int(os.environ['TIER_QUEUE_PID'])} t_start_unix={t0!r} "
              f"t_start_iso={iso} t_start_monotonic={time.monotonic()!r}", flush=True)
        raw_sqlite = PurePosixPath(Path(
            kwargs['outputs_dir'], kwargs['name']).resolve().as_posix()) / "parallel_*" / "benchmark_data.db"
        print(f"raw_sqlite={raw_sqlite}", flush=True)
    else:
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
        "concurrency_contract": result_contract(plan),
        "model": plan["model"],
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
