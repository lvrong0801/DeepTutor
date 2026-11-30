"""sweep 扫荡拐点分析 + 驻点回填计算

2026-11-03 重定口径: 把「排队信号」和「产能拐点」拆开。
旧规则把 "TTFT p95 > 3×基线" 直接判成拐点, 结果 DeepSeek 在 128 并发时
(TTFT p95 1312ms / 基线 399ms) 被判拐点, 但同档错误率 0%、吞吐仍环比 +35% —
那只是"开始排队", 不是"产能见顶", 直接导致水位基线被低算。

新规则:
- **产能拐点(容量上界)**: 逐档扫描, 命中任一即拐点
    1. 掉请求: error_rate > 1%
    2. 吞吐回落: rps 较本组峰值回落 > 10%
    3. 吞吐饱和: rps 环比增长 < 5% 且 p95 环比增长 > 50%
- **体验拐点(可用上界)**: 逐档扫描, 命中任一即拐点
    1. 掉请求: error_rate > 1%
    2. 排队堆积: TTFT p95 > 3× 基线, 或显式传入 ttft_ms_max 时 TTFT avg 超 SLO
- **生产水位** = min(0.7 × 产能拐点, 体验拐点): 容量留 30% 余量, 且不越过体验红线;
  产能拐点缺失时退化为体验拐点。

产出: knee_concurrency(产能拐点, 兼容旧字段)、capacity_knee_concurrency、
experience_knee_concurrency、逐档判定明细(capacity_hits/experience_hits)、
峰值 tokens/s、生产水位。
"""

from __future__ import annotations

from typing import Any

GROWTH_SATURATION_LT = 0.05   # 吞吐环比增长低于此值视为饱和
LATENCY_SURGE_GT = 0.5        # p95 环比增长高于此值视为陡增
RPS_REGRESS_GT = 0.10         # 吞吐较峰值回落超过此比例视为越过产能
TTFT_QUEUE_FACTOR = 3.0       # TTFT p95 超过基线倍数视为排队堆积(体验侧)
ERROR_RATE_GT = 1.0           # 错误率阈值(百分数)
SLO_TOLERANCE = 1.05          # SLO 容差: 超过红线 5% 才算越线, 避免测量噪声翻转结论
WATERLINE_FACTOR = 0.7        # 生产水位 = 拐点并发 × 0.7


def _f(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def analyze_tiers(tiers: list[dict], baseline_ttft_p95_ms: float | None = None,
                  ttft_ms_max: float | None = None) -> dict[str, Any]:
    """tiers: [{"concurrency", "identifier", "status", "metrics"}](顺序任意,内部按并发升序)

    ttft_ms_max: 可选的 TTFT SLO(ms)。传入后体验拐点会增加"TTFT avg 超 SLO"判定,
                 不传则只靠 3× 基线这一相对信号。

    返回 {
      found, knee_concurrency, capacity_knee_concurrency, experience_knee_concurrency,
      waterline_concurrency, peak_tokens_per_sec, peak_rps, baseline_ttft_p95_ms, rules,
      tiers: [逐档 {并发/指标/命中规则/环比增量/capacity_hits/experience_hits}]
    }
    """
    rows: list[dict[str, Any]] = []
    for t in sorted(tiers, key=lambda x: x["concurrency"]):
        m = t.get("metrics") or {}
        rows.append({
            "concurrency": t["concurrency"],
            "identifier": t.get("identifier"),
            "status": t.get("status"),
            "rps": _f(m.get("rps")),
            "tokens_per_sec": _f(m.get("tokens_per_sec_avg")),
            "p95_ms": _f(m.get("p95_ms")),
            "ttft_p95_ms": _f(m.get("ttft_p95_ms") if m.get("ttft_p95_ms") is not None else m.get("ttft_avg_ms")),
            "ttft_avg_ms": _f(m.get("ttft_avg_ms")),
            "error_rate": _f(m.get("error_rate")),
        })
    usable = [r for r in rows if r["status"] in ("completed", "failed")]

    if baseline_ttft_p95_ms is None and usable:
        baseline_ttft_p95_ms = usable[0]["ttft_p95_ms"]

    capacity_knee: int | None = None
    experience_knee: int | None = None
    prev: dict[str, Any] | None = None

    for r in rows:
        if r["status"] not in ("completed", "failed"):
            r["hits"] = []
            r["capacity_hits"] = []
            r["experience_hits"] = []
            continue

        # 环比增量(与上一有效档)
        if prev is not None:
            prev_bw = prev["tokens_per_sec"] if prev["tokens_per_sec"] is not None else prev["rps"]
            cur_bw = r["tokens_per_sec"] if r["tokens_per_sec"] is not None else r["rps"]
            if prev_bw and cur_bw is not None and prev_bw > 0:
                r["bw_growth_pct"] = round((cur_bw - prev_bw) * 100 / prev_bw, 1)
            if prev["rps"] and r["rps"] is not None and prev["rps"] > 0:
                r["rps_growth_pct"] = round((r["rps"] - prev["rps"]) * 100 / prev["rps"], 1)
            if prev["p95_ms"] and r["p95_ms"] is not None and prev["p95_ms"] > 0:
                r["p95_growth_pct"] = round((r["p95_ms"] - prev["p95_ms"]) * 100 / prev["p95_ms"], 1)
        prev = r

    # 容量侧需要"后续是否恢复"的信息, 单独一趟: 只看"吞吐自此不再回到峰值附近"或"掉请求"
    rps_series = [r["rps"] for r in rows if r["status"] in ("completed", "failed") and r["rps"]]
    peak_rps = max(rps_series) if rps_series else 0.0
    for i, r in enumerate(rows):
        if r["status"] not in ("completed", "failed"):
            continue
        cap_hits: list[str] = []
        if r["error_rate"] is not None and r["error_rate"] > ERROR_RATE_GT:
            cap_hits.append(f"error_rate {r['error_rate']}% > {ERROR_RATE_GT}%")
        later_peak = max([x["rps"] for x in rows[i:] if x["rps"]] or [0.0])
        if (r["rps"] is not None and peak_rps
                and r["rps"] < peak_rps * (1 - RPS_REGRESS_GT)
                and later_peak < peak_rps * 0.9):
            cap_hits.append("吞吐 %.1f req/s 跌破峰值 %.1f 的 %d%% 且后续未恢复"
                            % (r["rps"], peak_rps, 100 - RPS_REGRESS_GT * 100))
        if (r.get("bw_growth_pct") is not None and r["bw_growth_pct"] < GROWTH_SATURATION_LT * 100
                and r.get("p95_growth_pct") is not None and r["p95_growth_pct"] > LATENCY_SURGE_GT * 100
                and later_peak < peak_rps * 0.95):
            cap_hits.append("吞吐饱和: 增长 <%d%% 且 p95 陡增 >%d%%"
                            % (GROWTH_SATURATION_LT * 100, LATENCY_SURGE_GT * 100))
        r["capacity_hits"] = cap_hits
        if cap_hits and capacity_knee is None:
            capacity_knee = r["concurrency"]

    # 体验侧: 掉请求 / 排队堆积(TTFT 与输出长度无关, 跨场景可比)
    for r in rows:
        if r["status"] not in ("completed", "failed"):
            continue
        exp_hits: list[str] = []
        if r["error_rate"] is not None and r["error_rate"] > ERROR_RATE_GT:
            hit = f"error_rate {r['error_rate']}% > {ERROR_RATE_GT}%"
            exp_hits.append(hit)
        if ttft_ms_max and r["ttft_avg_ms"] is not None:
            if r["ttft_avg_ms"] > float(ttft_ms_max) * SLO_TOLERANCE:
                exp_hits.append(f"TTFT avg {r['ttft_avg_ms']:.0f}ms > SLO {float(ttft_ms_max):.0f}ms")
        elif (baseline_ttft_p95_ms and r["ttft_p95_ms"] is not None
                and r["ttft_p95_ms"] > TTFT_QUEUE_FACTOR * baseline_ttft_p95_ms):
            # 无 SLO 时才退化为相对信号(3× 基线); 有 SLO 优先用绝对红线, 避免基线低时过于敏感
            exp_hits.append(f"TTFT p95 {r['ttft_p95_ms']:.0f}ms > 3×基线 {baseline_ttft_p95_ms:.0f}ms")
        r["experience_hits"] = exp_hits
        r["hits"] = (r.get("capacity_hits") or []) + exp_hits  # 兼容旧消费方
        if exp_hits and experience_knee is None:
            experience_knee = r["concurrency"]

    # 错误单调性校验: 真实产能墙必须随并发单调恶化。若某档错误率超红线、而更高并发档
    # 却恢复低错误且吞吐相当, 该档是"快速打回"(网关 429/5xx 瞬时抖动、上游渠道限流、
    # 或他人同时压测), 不能当作确定性产能上界。
    for i, r in enumerate(rows):
        if r["status"] not in ("completed", "failed"):
            continue
        r["error_monotonic"] = True
        if r["error_rate"] is not None and r["error_rate"] > ERROR_RATE_GT:
            later_ok = [x for x in rows[i + 1:]
                        if (x.get("error_rate") is not None and x["error_rate"] <= ERROR_RATE_GT
                            and (x.get("rps") or 0) >= (r.get("rps") or 0) * 0.9)]
            if later_ok:
                r["error_monotonic"] = False
                r["nonmono_note"] = ("更高并发 %d 档已恢复 %.2f%% 错误、吞吐 %.1f req/s 相当"
                                     % (later_ok[-1]["concurrency"], later_ok[-1]["error_rate"],
                                        later_ok[-1]["rps"] or 0.0))

    cap_suspect = capacity_knee is not None and any(
        r["concurrency"] == capacity_knee and r.get("error_monotonic") is False for r in rows)

    # 吞吐平台期: 从最高档回溯, 取吞吐仍在 0.85×峰值以上的连续后缀, 其起点即饱和起点
    plateau_start: int | None = None
    usable_sorted = [r for r in rows if r["status"] in ("completed", "failed") and r["rps"]]
    if peak_rps and len(usable_sorted) >= 2:
        tail: list[dict[str, Any]] = []
        for r in reversed(usable_sorted):
            if r["rps"] >= peak_rps * 0.85:
                tail.append(r)
            else:
                break
        if tail and len(tail) < len(usable_sorted):
            # 至少 3 档同处高位才叫"平台": 2 档重合可能只是峰值附近的单点抖动
            if len(tail) >= 3:
                plateau_start = tail[-1]["concurrency"]
            if plateau_start == usable_sorted[-1]["concurrency"]:
                plateau_start = None

    # 稳定上限: 错误率 <=1% 的最高档, 且不越过吞吐平台期起点
    stable_max: int | None = None
    for r in usable_sorted:
        if capacity_knee is not None and r["concurrency"] >= capacity_knee:
            break
        if r["error_rate"] is not None and r["error_rate"] <= ERROR_RATE_GT:
            stable_max = r["concurrency"]
    if plateau_start and stable_max:
        stable_max = min(stable_max, plateau_start)

    capacity_effective = plateau_start if (cap_suspect and plateau_start) else capacity_knee

    # 体验安全上限: 体验拐点是首个越线档, 直接当水位会推荐一个已破 SLO 的并发;
    # 水位必须以"TTFT 与错误率仍达标的最高档"为上界。
    experience_safe: int | None = None
    for r in usable_sorted:
        ok_err = r["error_rate"] is None or r["error_rate"] <= ERROR_RATE_GT
        ok_ttft = (not ttft_ms_max or r["ttft_avg_ms"] is None
                   or r["ttft_avg_ms"] <= float(ttft_ms_max) * SLO_TOLERANCE)
        if ok_err and ok_ttft:
            experience_safe = r["concurrency"]

    peaks = [r["tokens_per_sec"] for r in usable if r["tokens_per_sec"] is not None]
    peak = round(max(peaks), 2) if peaks else None
    peak_rps_so_far = peak_rps

    cap_base = stable_max or capacity_effective
    waterline: int | None = max(1, round(cap_base * WATERLINE_FACTOR)) if cap_base else None
    if experience_safe:
        waterline = min(waterline, experience_safe) if waterline else experience_safe

    return {
        "found": capacity_knee is not None or experience_knee is not None,
        "knee_concurrency": capacity_effective or experience_knee,
        "capacity_knee_concurrency": capacity_knee,
        "capacity_effective_concurrency": capacity_effective,
        "capacity_knee_suspect": cap_suspect,
        "stable_max_concurrency": stable_max,
        "plateau_start_concurrency": plateau_start,
        "experience_knee_concurrency": experience_knee,
        "experience_safe_concurrency": experience_safe,
        "waterline_concurrency": waterline,
        "peak_tokens_per_sec": peak,
        "peak_rps": round(peak_rps_so_far, 2) if peak_rps_so_far else None,
        "baseline_ttft_p95_ms": _f(baseline_ttft_p95_ms),
        "rules": [
            f"产能拐点: 吞吐较峰值回落 >{RPS_REGRESS_GT * 100:.0f}% / 增长 <{GROWTH_SATURATION_LT * 100:.0f}% 且 p95 陡增 >{LATENCY_SURGE_GT * 100:.0f}% / error_rate >{ERROR_RATE_GT:.0f}%",
            f"体验拐点: TTFT p95 > {TTFT_QUEUE_FACTOR:.0f}×基线(或超 SLO) / error_rate >{ERROR_RATE_GT:.0f}%",
            "错误单调性: 更高并发档若恢复低错误则前档判为瞬时抖动, 不作产能上界",
            f"生产水位 = min({WATERLINE_FACTOR:.1f}×稳定上限, 体验安全上限)",
        ],
        "tiers": rows,
    }


def tiers_from_solo_run(run: Any) -> list[dict[str, Any]]:
    """单运行 sweep(一档执行全组)的档位集合:run.metrics.sweep_tiers → 分析输入"""
    out = []
    if (run.config or {}).get("scope") == "operation":
        children = (run.metrics or {}).get("scenarios") or []
        matching = [child for child in children if str(child.get("scenario_id")) == str(run.scenario_id)]
        operation_tiers = matching[0].get("sweep_tiers") or [] if len(matching) == 1 else []
    else:
        operation_tiers = (run.metrics or {}).get("sweep_tiers") or []
    for t in operation_tiers:
        out.append({
            "concurrency": int(t["concurrency"]),
            "identifier": run.identifier,
            "status": t.get("status"),
            "metrics": t.get("metrics"),
        })
    return out


def pick_latest_sweep_tiers(runs: list[Any]) -> list[dict[str, Any]]:
    """从场景运行记录里挑最近一次 sweep 组的档位集合(无组的旧场景退化为按并发取最新一条)"""
    groups: dict[str, dict[str, Any]] = {}
    for r in runs:
        sweep = (r.config or {}).get("sweep") or {}
        g = sweep.get("group")
        if g and (r.metrics or r.status == "running"):
            entry = groups.setdefault(g, {"latest": None, "rows": []})
            if entry["latest"] is None or (r.created_at and r.created_at > entry["latest"]):
                entry["latest"] = r.created_at
            entry["rows"].append(r)
    if groups:
        best = max(groups.values(), key=lambda e: e["latest"])
        return [
            {"concurrency": int((r.config or {}).get("concurrency") or 0),
             "identifier": r.identifier, "status": r.status, "metrics": r.metrics}
            for r in best["rows"]
            if (r.config or {}).get("concurrency")
        ]
    # 退化: 无 sweep 元数据的历史场景,同一并发取最新一条有指标的运行
    by_conc: dict[int, Any] = {}
    for r in sorted(runs, key=lambda x: x.created_at or ""):
        conc = (r.config or {}).get("concurrency")
        if conc and r.metrics:
            by_conc[int(conc)] = r
    return [
        {"concurrency": c, "identifier": r.identifier, "status": r.status, "metrics": r.metrics}
        for c, r in sorted(by_conc.items())
    ]
