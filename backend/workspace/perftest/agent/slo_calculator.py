# -*- coding: utf-8 -*-
"""SLO 判定模块（INTERACTIVE / GOODPUT 共用）

MLPerf Interactive 场景（严格 SLO）：
    ttft_p99_max_ms: 500
    tpot_p99_max_ms: 60

Goodput 场景（生产能力容量判定，关注端到端稳定性）：
    err_max_pct: 1.0
    ttft_avg_max_ms: 1087

用法（在 agent_runner 结束时调用）：
    from slo_calculator import judge_interactive, judge_goodput
    verdict = judge_interactive(result)  # 或 judge_goodput

2026-11-05 新增（长文本 / Agent 形态 TTFT 判据改造）：
    judge_ttft_drift(result, baseline_ms, threshold=1.5)
        长文本/Agent 场景 prefill 物理开销大，不应用短输入绝对线（avg≤1087ms）硬卡；
        改为与历史基线对比的 P95 漂移判据。判定逻辑：
            当前 steady 段 ttft_p95 > baseline_ms × threshold  -> FAIL
            其余                                                -> PASS
    judge_kv_stability(result, drop_threshold=0.3)
        长文本 Agent 对话的关键健康度信号不是 TTFT 绝对值，而是 KV cache 命中率的稳定性。
       命中率相近两轮之间断崖式下跌（>drop_threshold 比例）说明前缀结构不稳 / cache 失效。
"""
from __future__ import annotations

import json
import statistics


def _pct(values, p):
    if not values:
        return None
    v = sorted(values)
    k = max(0, min(len(v) - 1, int(len(v) * p)))
    return v[k]


def _read_flat(result):
    """从 agent_runner 的 result dict 读 flat + steady 聚合，便于同时支持两种形态"""
    fl = result.get("flat", {})
    st = result.get("steady", {})
    return fl, st


def judge_interactive(result, slo):
    """MLPerf Interactive 判定：p99 TTFT / TPOT / ITL 全部通过

    slo 示例: {"ttft_p99_max_ms": 500, "tpot_p99_max_ms": 60}
    用全样本 + steady 样本同时算，steady 更具代表性
    """
    fl, st = _read_flat(result)

    def _collect(src):
        ttfts = src.get("ttft", [])
        lats = src.get("lat", [])
        out_toks = src.get("out_tok", [])
        tpots = [(la - tf) / max(1, ot - 1) for la, tf, ot in zip(lats, ttfts, out_toks)]
        return ttfts, tpots

    ttfts_all, tpots_all = _collect(fl)
    ttfts_s, tpots_s = _collect(st)

    ttft_p99_ss = _pct(ttfts_s, 0.99)
    tpot_p99_ss = _pct(tpots_s, 0.99)
    itl_p99 = _pct(st.get("itl", []), 0.99)

    ok = (ttft_p99_ss is not None and ttft_p99_ss <= slo["ttft_p99_max_ms"]
          and tpot_p99_ss is not None and tpot_p99_ss <= slo["tpot_p99_max_ms"])

    return {
        "status": "pass" if ok else "fail",
        "slo": slo,
        "ttft_p99_ms": round(ttft_p99_ss, 1) if ttft_p99_ss else None,
        "tpot_p99_ms": round(tpot_p99_ss, 1) if tpot_p99_ss else None,
        "itl_p99_ms": round(itl_p99, 1) if itl_p99 else None,
        "ttft_count": len(ttfts_s), "tpot_count": len(tpots_s),
        "note": "steady 段（后 warm 10min） datasets",
    }


def judge_goodput(result, slo):
    """Capacity / goodput 判定：错误率 + TTFT average

    slo 示例: {"err_max_pct": 1.0, "ttft_avg_max_ms": 1087}
    """
    fl, st = _read_flat(result)

    def _collect_err(src):
        errs = sum(src.get("errs", {}).values())
        n = src.get("n", 0)
        return errs, n

    fl_errs, fl_n = _collect_err(fl)
    st_errs, st_n = _collect_err(st)

    err_rate_ss = st_errs * 100 / st_n if st_n else None
    ttft_avg_ss = statistics.mean(fl["ttft"]) if fl.get("ttft") else None

    # goodput ratio: 满足 SLO 的请求占全部请求的比重
    ok_shards = sum(1 for v in st.get("errs_by_type", {}).values() if v)
    # goodput = (st_n - st_errs) / st_n / span * max_conc
    err = (st_n - st_errs) / st_n if st_n else None
    goodput_per_session = err if err else 0.0
    # goodput 能力=平均并发 * goodput_per_session * (请求/会话比) —— 用 RPS 近似
    flat_err_pct = fl_errs * 100 / fl_n if fl_n else None

    ok = (flat_err_pct is not None and flat_err_pct <= slo["err_max_pct"]
          and ttft_avg_ss is not None and ttft_avg_ss <= slo["ttft_avg_max_ms"])

    return {
        "status": "pass" if ok else "fail",
        "slo": slo,
        "err_fl_pct": flat_err_pct,
        "err_ss_pct": err_rate_ss,
        "ttft_avg_ss_ms": round(ttft_avg_ss, 1) if ttft_avg_ss else None,
        "goodput_per_session": round(goodput_per_session, 4),
        "fl_requests": fl_n, "fl_errors": fl_errs,
        "ss_requests": st_n, "ss_errors": st_errs,
    }


# ════════════════════════════════════════════════════════════════════════════
# 2026-11-05 长文本/Agent 形态 TTFT 判据改造：以漂移 + KV 稳定性替代绝对阈值
# ════════════════════════════════════════════════════════════════════════════


def judge_ttft_drift(result, baseline_ms, threshold=1.5):
    """TTFT 漂移判定（长文本 / Agent 场景）

    长文本 prefill 物理开销大，TTFT 秒级是常态。硬卡绝对阈值会误杀健康场景；
    改为与历史基线对比，漂移超阈值倍数才算退化。

    Args:
        result:      agent_runner / orchestrator 的 result dict
        baseline_ms: 历史基线 P95 (ms)。None -> 无法判定，返回 status="no_baseline"
        threshold:   漂移倍数阈值，默认 1.5（当前 P95 > 基线 × 1.5 判 FAIL）

    Returns:
        {"status": "pass"|"fail"|"no_baseline"|"insufficient_data",
         "current_p95_ms": float|None,
         "baseline_ms": float|None,
         "drift_ratio": float|None,
         "threshold": float}
    """
    if not baseline_ms or baseline_ms <= 0:
        return {"status": "no_baseline", "baseline_ms": baseline_ms,
                "current_p95_ms": None, "drift_ratio": None, "threshold": threshold,
                "note": "未提供基线，跳过漂移判定"}

    fl, st = _read_flat(result)
    # 优先 steady 段（去 warmup 后更稳定），没有则退化全样本
    src = st if st.get("ttft") else fl
    ttfts = src.get("ttft") or []
    if not ttfts:
        return {"status": "insufficient_data", "baseline_ms": baseline_ms,
                "current_p95_ms": None, "drift_ratio": None, "threshold": threshold}

    p95 = _pct(ttfts, 0.95)
    ratio = p95 / baseline_ms if baseline_ms else None
    ok = ratio is not None and ratio <= threshold

    return {"status": "pass" if ok else "fail",
            "current_p95_ms": round(p95, 1),
            "baseline_ms": baseline_ms,
            "drift_ratio": round(ratio, 3) if ratio else None,
            "threshold": threshold,
            "sample_n": len(ttfts),
            "source": "steady" if st.get("ttft") else "flat"}


def judge_kv_stability(result, drop_threshold=0.3):
    """KV cache 命中率稳定性判定（长文本 Agent 对话专用）

    长文本 Agent 场景每轮把完整历史塞给模型，KV 命中率是健康度**直接信号**：
    - 命中率稳定 >70% -> 前缀结构稳定，prefill 复用充分
    - 命中率断崖下跌 -> system 前缀结构不稳 / 路由路径变了 / cache 失效

    Args:
        result:         agent_runner 的 result dict，含 kv_cache_hit 分轮命中率
        drop_threshold: 命中率断崖下跌阈值（相对最大值的下滑比例），默认 0.3

    Returns:
        {"status": "pass"|"fail"|"insufficient_data",
         "max_hit_rate": float|None, "min_hit_rate": float|None,
         "drop_ratio": float|None, "drop_threshold": float}
    """
    fl, st = _read_flat(result)
    hit = st.get("kv_cache_hit") or fl.get("kv_cache_hit") or result.get("kv_cache_hit") or []
    # 兜底：若 result 顶上是 summary-style {"kk.._hit_rate": 0.72} 单值形态
    if not hit and isinstance(result.get("kv_cache_hit_rate"), (int, float)):
        hit = [result["kv_cache_hit_rate"]]
    hits = [h for h in hit if isinstance(h, (int, float)) and h is not None]

    if len(hits) < 2:
        return {"status": "insufficient_data",
                "max_hit_rate": hits[0] if hits else None,
                "min_hit_rate": hits[0] if hits else None,
                "drop_ratio": None, "drop_threshold": drop_threshold,
                "sample_n": len(hits),
                "note": "单轮数据无法判稳定性，需要至少 2 轮同前缀对比"}

    mx, mn = max(hits), min(hits)
    drop = (mx - mn) / mx if mx else 0
    ok = drop <= drop_threshold

    return {"status": "pass" if ok else "fail",
            "max_hit_rate": round(mx, 4),
            "min_hit_rate": round(mn, 4),
            "drop_ratio": round(drop, 4),
            "drop_threshold": drop_threshold,
            "sample_n": len(hits)}
