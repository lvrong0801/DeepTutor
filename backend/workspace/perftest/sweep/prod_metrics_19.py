# -*- coding: utf-8 -*-
"""生产口径 19 项指标面板(与生产平台监控面板同一口径, 2026-11-04 用户指示固化为报告必备项)

指标顺序与生产平台面板一致:
  总请求 / 成功 / 失败 / 错误率(%) / 吞吐(req/s) / 平均时延(ms) /
  P50(ms) / P95(ms) / P99(ms) / 最小(ms) / 最大(ms) / 平均TTFT(ms) / P95TTFT(ms) /
  生成速率(tok/s) / 生成tokens / 平均TPOT(ms) / 平均ITL(ms) / 总吞吐(tok/s) / KV缓存命中(%)

数据源:
  - evalscope 型 c*.json: metrics(汇总) + percentiles(分位点 11 行) + flat(冗余)
  - agent 型 agent_c*.json: flat(全量窗口聚合); min/max/TPOT/ITL 为 2026-11-04 起
    agent_runner 新采集字段, 老数据该项显示 "-"; TPOT/生成速率 可退化为聚合派生口径

口径说明:
  - 生成速率(tok/s) = 平均输出 tokens ÷ 端到端平均时延(每请求 E2E 口径, 与平台面板一致)
  - 总吞吐(tok/s) = 输入+输出 tokens 合计 ÷ 测试窗口
"""
from __future__ import annotations

# (指标名, 单位(None 表示纯计数/比值), 小数位)
SPEC = [
    ("总请求", None, 0),
    ("成功", None, 0),
    ("失败", None, 0),
    ("错误率", "%", 2),
    ("吞吐", "req/s", 2),
    ("平均时延", "ms", 1),
    ("P50", "ms", 1),
    ("P95", "ms", 1),
    ("P99", "ms", 1),
    ("最小", "ms", 1),
    ("最大", "ms", 1),
    ("平均 TTFT", "ms", 1),
    ("P95 TTFT", "ms", 1),
    ("生成速率", "tok/s", 1),
    ("生成 tokens", None, 0),
    ("平均 TPOT", "ms", 2),
    ("平均 ITL", "ms", 1),
    ("总吞吐", "tok/s", 1),
    ("KV 缓存命中", "%", 2),
]

PANEL_FOOTNOTE = (
    "口径与生产平台监控面板一致(19 项)。生成速率 = 平均输出 tokens ÷ 端到端平均时延;"
    "总吞吐 = 输入+输出 tokens ÷ 测试窗口;Agent 形态的 TPOT/ITL 及最小/最大时延 "
    "由 agent_runner 2026-11-04 起的版本直接采集, 老数据缺失项显示 \"-\"。"
)


def _pct(rows, label, key):
    for r in rows or []:
        if r.get("Percentiles") == label:
            return r.get(key)
    return None


def from_evalscope(t):
    """evalscope 型档位 JSON -> [值(与 SPEC 等长)]

    2026-11-09 multi_key 修复: 若 t.multi_key 存在(KIMI c72/c101/c130 等多 shard
    合并档), metrics/percentiles 字段是单 shard 的值,会严重低估 Total/吞吐,
    必须改用 orchestrator 已 merged 的 flat 字段(shard 求和/加权):
      total/success/failed = flat.total_requests/failed_requests
      Req Throughput      = flat.rps           (shard rps 求和)
      Total Throughput    = flat.total_tok_s   (shard 求和)
      Output Throughput   = flat.tok_s         (shard 求和)
      Avg Latency/TTFT/TPOT/ITL = flat 原始样本均值
      percentiles p50/p95/p99   = 逐请求原始库合并后的全局分位
    """
    m = t.get("metrics") or {}
    pp = t.get("percentiles") or []
    full = t.get("flat") or {}
    fl = dict(full)
    steady = t.get("steady") or {}
    use_steady = bool(t.get("use_steady") and steady
                      and not steady.get("insufficient_window"))
    if use_steady:
        fl.update({k: v for k, v in steady.items() if v is not None})
    is_merged = bool(t.get("multi_key"))

    if is_merged or use_steady:
        # 多 shard 合并档: 全用 flat(已 merged)
        total = fl.get("requests") if use_steady else fl.get("total_requests")
        failed = fl.get("failed_requests") or 0
        success = (total - failed) if total is not None else None
        err = fl.get("error_rate")
        rps = fl.get("rps")
        # flat 单位都是 ms / s. 注意 lat_avg_ms 不在 flat,只有 p50/p95/p99_ms;
        # 由 ttft_avg_ms + tpot_avg_ms * avg_out_tokens 反推 lat 也行,但不可靠,
        # 所以 flat 缺啥就用 None(显示 —)
        lat_avg_ms = fl.get("lat_avg_ms", fl.get("avg_lat_ms"))
        p50_ms = fl.get("p50_ms")
        p95_ms = fl.get("p95_ms")
        p99_ms = fl.get("p99_ms")
        ttft_avg = fl.get("ttft_avg_ms")
        ttft_p95 = fl.get("ttft_p95_ms")
        tpot = fl.get("tpot_avg_ms")
        itl = fl.get("itl_avg_ms")
        out_avg = fl.get("avg_out_tokens")
        out_tok_s = fl.get("tok_s")
        dur = fl.get("test_duration_s")
        out_total = fl.get("out_tok_total")
        if out_total is None and out_tok_s and dur:
            out_total = out_tok_s * dur
        tok_s_total = fl.get("total_tok_s")
        gen_rate = (out_avg / (lat_avg_ms / 1000.0)) if (out_avg and lat_avg_ms) else None
        # KV 命中率: merged 时 metrics 是单 shard,可近似
        # 稳态档禁止复用全窗 metrics 中的 KV 命中率，必须与同一有效窗保持一致。
        kv = (fl.get("kv_cache_hit_pct") if use_steady else
              (m.get("KV Cache Hit Rate (%)") if m.get("KV Cache Hit Rate (%)") is not None
               else fl.get("kv_cache_hit_pct")))
        return [
            total, success, failed, err,
            rps,
            lat_avg_ms,
            p50_ms, p95_ms, p99_ms,
            fl.get("lat_min_ms"),  # 通常 None
            fl.get("lat_max_ms"),  # 通常 None
            ttft_avg, ttft_p95,
            gen_rate,
            round(out_total) if out_total is not None else None,
            tpot, itl,
            tok_s_total,
            kv,
        ]

    total = m.get("Total Requests") or fl.get("total_requests")
    failed = m.get("Failed Requests") if m.get("Failed Requests") is not None else fl.get("failed_requests")
    success = m.get("Success Requests")
    if success is None and total is not None and failed is not None:
        success = total - failed
    lat_avg_s = m.get("Avg Latency (s)")
    out_avg = m.get("Avg Output Tokens")
    dur = m.get("Test Duration (s)") or fl.get("test_duration_s")
    err = (failed * 100.0 / total) if (total and failed is not None) else fl.get("error_rate")
    gen_rate = (out_avg / lat_avg_s) if (out_avg and lat_avg_s) else None
    out_total = (m.get("Output Throughput (tok/s)") or 0) * dur if dur else None
    return [
        total, success, failed, err,
        m.get("Req Throughput (req/s)") or fl.get("rps"),
        (lat_avg_s * 1000) if lat_avg_s is not None else None,
        v * 1000 if (v := _pct(pp, "50%", "Latency (s)")) is not None else None,
        v * 1000 if (v := _pct(pp, "95%", "Latency (s)")) is not None else None,
        v * 1000 if (v := _pct(pp, "99%", "Latency (s)")) is not None else fl.get("p99_ms"),
        v * 1000 if (v := _pct(pp, "min", "Latency (s)")) is not None else None,
        v * 1000 if (v := _pct(pp, "max", "Latency (s)")) is not None else None,
        m.get("Avg TTFT (ms)") or fl.get("ttft_avg_ms"),
        v if (v := _pct(pp, "95%", "TTFT (ms)")) is not None else fl.get("ttft_p95_ms"),
        gen_rate,
        round(out_total) if out_total is not None else None,
        m.get("Avg TPOT (ms)"),
        m.get("Avg ITL (ms)"),
        m.get("Total Throughput (tok/s)"),
        m.get("KV Cache Hit Rate (%)"),
    ]


def from_agent(t):
    """agent_c*.json -> [值(与 SPEC 等长)]; 缺字段退化或 None"""
    fl = t.get("flat") or {}
    steady = t.get("steady") or {}
    if t.get("use_steady"):
        if not steady or steady.get("insufficient_window"):
            raise ValueError("Agent 报告要求有效窗，但该档没有完整 steady 数据")
        fl = steady
    n = fl.get("requests")
    failed = fl.get("errors")
    success = (n - failed) if (n is not None and failed is not None) else None
    lat = fl.get("avg_lat_ms")
    ttft = fl.get("ttft_avg_ms")
    out_avg = fl.get("avg_out_tok")
    # TPOT 优先 runner 直采; 老数据派生: (平均时延-平均TTFT) / (平均输出tok-1)
    tpot = fl.get("tpot_avg_ms")
    if tpot is None and lat is not None and ttft is not None and out_avg:
        tpot = (lat - ttft) / max(1.0, out_avg - 1)
    gen_rate = fl.get("gen_rate_tok_s")
    if gen_rate is None and out_avg and lat:
        gen_rate = out_avg / (lat / 1000.0)
    total_tok_s = fl.get("total_tok_per_s")
    if total_tok_s is None and fl.get("window_s"):
        total_tok_s = ((fl.get("in_tok_total") or 0) + (fl.get("out_tok_total") or 0)) / fl["window_s"]
    return [
        n, success, failed, fl.get("error_rate"),
        fl.get("rps"), lat,
        fl.get("p50_ms"), fl.get("p95_ms"), fl.get("p99_ms"),
        fl.get("min_ms"), fl.get("max_ms"),
        ttft, fl.get("ttft_p95_ms"),
        gen_rate,
        fl.get("out_tok_total"),
        round(tpot, 2) if tpot is not None else None,
        fl.get("itl_avg_ms"),
        round(total_tok_s, 1) if total_tok_s is not None else None,
        fl.get("kv_cache_hit_pct"),
    ]


def from_tier_json(t):
    """自动识别数据源类型"""
    if t.get("metrics") or t.get("percentiles"):
        return from_evalscope(t)
    return from_agent(t)


def _fmt(v, unit, nd):
    if v is None:
        return "-"
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    s = f"{f:,.{nd}f}" if nd else f"{int(round(f)):,}"
    return f"{s} {unit}" if unit else s


def md_table(tiers_items, tier_labels, title="生产口径指标面板(19 项)"):
    """rows=指标, cols=档位; tiers_items: [档位值列表], tier_labels: 列名"""
    L = [f"## {title}", ""]
    L.append("| 指标 | 单位 | " + " | ".join(tier_labels) + " |")
    L.append("|---|---|" + "---|" * len(tier_labels))
    for i, (name, unit, nd) in enumerate(SPEC):
        cells = [_fmt(items[i], unit, nd) for items in tiers_items]
        L.append(f"| {name} | {unit or ''} | " + " | ".join(cells) + " |")
    L.append("")
    L.append("> " + PANEL_FOOTNOTE)
    L.append("")
    return "\n".join(L)


def html_table(tiers_items, tier_labels, title="生产口径指标面板(19 项)"):
    head = "<tr><th>指标</th><th>单位</th>" + "".join(f"<th>{lab}</th>" for lab in tier_labels) + "</tr>"
    trs = []
    for i, (name, unit, nd) in enumerate(SPEC):
        cells = "".join(f"<td>{_fmt(items[i], unit, nd)}</td>" for items in tiers_items)
        trs.append(f"<tr><td>{name}</td><td>{unit or ''}</td>{cells}</tr>")
    return (f"<h3>{title}</h3>"
            f"<table><thead>{head}</thead><tbody>{''.join(trs)}</tbody></table>"
            f"<div class='sub'>{PANEL_FOOTNOTE}</div>")
