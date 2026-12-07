"""性能测试 HTML 报告渲染服务

运行结束(perf_runner._finalize)时基于聚合 metrics + 时序数据渲染
单文件自包含 HTML(Plotly inline),落盘 perf-reports/<PROJ>/<PFR-NNN>/index.html:
- 头部:场景/运行/类别/状态与时间
- 结论区:阈值判定明细(failure_reasons)或错误/取消原因
- 指标表 + 阈值 vs 实测对比图
- 类别专属图表:
  business → Locust stats_history 逐秒 RPS / 响应时间曲线
  llm      → EvalScope workload_timeline 时序 + LLM 专项指标( TTFT/TPOT/tok/s 等)
  agent    → 内建引擎样本直方图 / 逐样本散点
"""

from __future__ import annotations

import csv
import html
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from deeptutor.testlab_backend.services.perf_domains import workspace_root_for_domain

logger = logging.getLogger(__name__)

REPORT_DIR_NAME = "perf-reports"

# 19 项面板的唯一口径在 perf_report_artifacts._panel()：复用生产
# prod_metrics_19 的生成速率/总吞吐定义，避免这里再维护第二套映射。

_METRIC_LABELS = {
    "total_requests": "总请求数",
    "success": "成功数",
    "failed": "失败数",
    "error_rate": "错误率(%)",
    "rps": "吞吐量(RPS)",
    "avg_ms": "平均时延(ms)",
    "min_ms": "最小时延(ms)",
    "p50_ms": "P50(ms)",
    "p95_ms": "P95(ms)",
    "p99_ms": "P99(ms)",
    "max_ms": "最大时延(ms)",
    "ttft_avg_ms": "TTFT 均值(ms)",
    "ttft_p90_ms": "TTFT P90(ms)",
    "ttft_p95_ms": "TTFT P95(ms)",
    "ttft_p99_ms": "TTFT P99(ms)",
    "steady_cv_pct": "稳态 CV(%)",
    "tpot_avg_ms": "TPOT 均值(ms)",
    "itl_avg_ms": "ITL 均值(ms)",
    "tokens_per_sec_avg": "单请求 tok/s",
    "total_throughput_tok_s": "总吞吐 tok/s",
    "completion_tokens_total": "生成 token 总数",
    "kv_cache_hit_rate_pct": "KV 缓存命中率(%)",
    # token 消耗细分(2026-11-02:成本核算)
    "input_tokens_total": "输入 token 总数(含缓存命中)",
    "output_tokens_total": "输出 token 总数",
    "cached_tokens_total": "缓存命中 token 数",
}

_THRESHOLD_LABELS = {
    "p95_ms_max": ("P95 时延上限(ms)", "p95_ms", "min"),
    "error_rate_max": ("错误率上限(%)", "error_rate", "min"),
    "rps_min": ("吞吐量下限(RPS)", "rps", "max"),
    "ttft_ms_max": ("TTFT 上限(ms)", "ttft_avg_ms", "min"),
    "tokens_per_sec_min": ("生成速度下限(tok/s)", "tokens_per_sec_avg", "max"),
}

_CATEGORY_LABELS = {"llm": "大模型测试", "agent": "智能体测试", "business": "常规业务"}
_STATUS_LABELS = {
    "completed": ("通过", "#16a34a"),
    "failed": ("阈值未达标", "#dc2626"),
    "error": ("执行错误", "#d97706"),
    "cancelled": ("已取消", "#6b7280"),
}

_METRIC_GLOSSARY = [
    ("RPS (Requests Per Second)", "每秒完成的请求数。拐点后 RPS 不再随并发增长，即达到吞吐天花板"),
    ("TTFT (Time To First Token)", "首 token 时延：发出请求到收到第一个 token 的时间，直接决定用户的「等待感」。生产经验值 <2s"),
    ("TTFT P95", "95% 请求的首 token 时延，比均值更能反映真实用户体验"),
    ("TPOT (Time Per Output Token)", "生成每个输出 token 的平均耗时，反映模型稳定的生成速度"),
    ("ITL (Inter-Token Latency)", "相邻两个输出 token 的时间间隔，越平稳表示流式输出越顺滑不卡顿"),
    ("P95 时延", "95% 请求的整体端到端时延(含生成全部 token),尾延迟比平均值更接近慢请求体验"),
    ("错误率", "失败请求占比。0% 为正常，开始出现非 0 即说明系统在该档位已满负荷或过载"),
    ("单请求 tok/s", "单个请求的平均 token 生成速度，随并发升高会下降(资源争抢)"),
    ("总吞吐 tok/s", "该档位全部并发合计的 token 生成速率，饱和点即系统整体算力上限"),
    ("KV 缓存命中率", "输入 prompt 命中 KV 缓存的比例，命中越高复用越多、计算开销越低、费用越省"),
    ("输入 token", "所有请求发送给模型的 prompt token 总量(计费按未命中缓存部分计价)"),
    ("输出 token", "模型生成的 token 总量，输出单价通常远高于输入"),
    ("稳定 CV(%)", "稳态段 RPS 变差系数，越小说明长时运行越平稳；>10% 视为波动"),
]


def _fmt_num(v: Any, digits: int = 2) -> str:
    if v is None:
        return "—"
    try:
        return f"{float(v):,.{digits}f}"
    except (TypeError, ValueError):
        return str(v)


def _render_sweep_tiers_section(metrics: dict[str, Any], capacity: Optional[dict] = None) -> str:
    """sweep 分档对比表 + 指标含义说明 + 拐点注解。非 sweep 运行返回空串。

    capacity: 场景声明的产能水位元数据(产能 soak 场景):
      {"reference_conc": 176, "percents": [30, 70, 90]}
      存在时,档位标注水位百分比、补吞吐达成率列、页尾给 100% 满载外推。
    """
    tiers = metrics.get("sweep_tiers") or []
    if not tiers:
        return ""

    ref_conc = (capacity or {}).get("reference_conc")
    percents = (capacity or {}).get("percents") or []
    tier_seconds = float(((capacity or {}).get("tier_seconds")) or 0)

    # pricing(用于逐档估算费用)
    bd = (metrics.get("token_cost") or {}).get("breakdown") or {}
    p_in = float(bd.get("price_input_per_1m") or 0)
    p_cached = float(bd.get("price_cached_per_1m") or 0)
    p_out = float(bd.get("price_output_per_1m") or 0)

    has_pricing = bool(p_in or p_out)
    max_rps = max([(t.get("metrics") or {}).get("rps") or 0 for t in tiers] or [0]) or 1

    headers = ["并发档位", "RPS", "吞吐达成率", "TTFT 均值", "TTFT P95", "TPOT", "ITL", "P95 时延",
               "错误率", "单请求 tok/s", "总吞吐 tok/s", "KV 命中率",
               "输入 token", "输出 token", "估算费用"]
    head_html = "".join(f"<th>{h}</th>" for h in headers)

    body_rows: list[str] = []
    tier_yuans: list[float] = []
    sum_in, sum_out, sum_reqs = 0, 0, 0
    top_cost_rate = 0.0
    for idx, t in enumerate(tiers):
        m = t.get("metrics") or {}
        conc = t.get("concurrency", "?")
        tok_in = m.get("input_tokens_total") or 0
        tok_cached = m.get("cached_tokens_total") or 0
        tok_out = m.get("output_tokens_total") or m.get("completion_tokens_total") or 0
        tier_cost = 0.0
        if has_pricing:
            tier_cost = (
                (tok_in - tok_cached) / 1e6 * p_in
                + tok_cached / 1e6 * p_cached
                + tok_out / 1e6 * p_out
            )
        tier_yuans.append(tier_cost)
        sum_in, sum_out = sum_in + int(tok_in), sum_out + int(tok_out)
        sum_reqs += int(m.get("total_requests") or (m.get("success") or 0) + (m.get("failed") or 0))
        if tier_seconds and tier_cost:
            top_cost_rate = max(top_cost_rate, tier_cost / tier_seconds * 3600)
        pct = percents[idx] if idx < len(percents) else None
        conc_label = f"<b>{conc}</b>"
        if pct is not None:
            conc_label += f"<div style='font-size:11px;color:#2563eb;font-weight:600'>水位 {pct}%</div>"
        rps = m.get("rps") or 0
        attain = rps / max_rps * 100 if max_rps else 0
        err = float(m.get("error_rate") or 0)
        err_style = "color:#dc2626;font-weight:600" if err > 0.5 else ""
        row_bg = " style='background:#fef2f2'" if err >= 0.5 else ""
        status = t.get("status")
        status_note = "" if status == "completed" else '<span style="color:#d97706">⚠</span> '
        ttft95_v = float(m.get("ttft_p95_ms") or 0)
        ttft95_style = "color:#dc2626;font-weight:600" if ttft95_v > 2000 else ""
        cells = [
            f"{status_note}{conc_label}",
            _fmt_num(rps, 2),
            f"{attain:.0f}%",
            _fmt_num(m.get("ttft_avg_ms"), 0) + "ms",
            f"<span style='{ttft95_style}'>{_fmt_num(m.get('ttft_p95_ms'), 0)}ms</span>",
            _fmt_num(m.get("tpot_avg_ms"), 1) + "ms",
            _fmt_num(m.get("itl_avg_ms"), 1) + "ms",
            _fmt_num(m.get("p95_ms"), 0) + "ms",
            f"<span style='{err_style}'>{err:.1f}%</span>",
            _fmt_num(m.get("tokens_per_sec_avg"), 1),
            _fmt_num(m.get("total_throughput_tok_s"), 0),
            _fmt_num(m.get("kv_cache_hit_rate_pct"), 1) + "%",
            f"{int(tok_in):,}",
            f"{int(tok_out):,}",
            f"{tier_cost:.4f} 元" if has_pricing else "未配置单价",
        ]
        body_rows.append(f"<tr{row_bg}>" + "".join(f"<td class='num'>{c}</td>" for c in cells) + "</tr>")

    # 合计行
    total_yuan = sum(tier_yuans)
    sum_cells = (
        f"<tr style='background:#f8fafc;font-weight:600'>"
        f"<td>合计</td><td colspan='9'></td>"
        f"<td class='num'></td><td class='num'></td>"
        f"<td class='num'>{sum_in:,}</td><td class='num'>{sum_out:,}</td>"
        f"<td class='num' style='color:#dc2626'>{total_yuan:.4f} 元</td></tr>"
        if has_pricing else ""
    )
    body_rows.append(sum_cells)

    # 拐点自动判定:RPS 增长<5% 的首档 → 吞吐饱和
    inflection_note = ""
    rps_list = [(t.get("metrics") or {}).get("rps") for t in tiers]
    conc_list = [t.get("concurrency") for t in tiers]
    for i in range(1, len(rps_list)):
        if rps_list[i] and rps_list[i - 1]:
            growth = (rps_list[i] - rps_list[i - 1]) / rps_list[i - 1] * 100
            if growth < 5 and rps_list[i - 1] > 1:
                inflection_note = (
                    f"<div class='banner warn' style='margin-top:10px'>"
                    f"吞吐拐点判定:并发 <b>{conc_list[i - 1]}</b> 档后 RPS 增速降至 {growth:.1f}%(<5%),"
                    f"判定为吞吐饱和区起点。再增加并发只会拉长时延,不再提升吞吐。</div>"
                )
                break

    # 产能水位横幅(成本 soak 场景):100% 满载并发基准 + 各档水位映射
    capacity_banner = ""
    if ref_conc and percents:
        pairs = " · ".join(
            f"{percents[i]}% = {tiers[i].get('concurrency')}" for i in range(min(len(percents), len(tiers)))
        )
        full_cost = f",100%(={ref_conc} 并发) 1 小时约 <b style='color:#dc2626'>{top_cost_rate:.2f}</b> 元" if top_cost_rate else ""
        capacity_banner = (
            "<div class='banner ok' style='background:#eef2ff;border-color:#c7d2fe;color:#3730a3;margin-bottom:10px'>"
            f"产能水位参照:<b>100% 满载并发 = {ref_conc}</b>(吞吐拐点实测),"
            f"本场景按 30% / 70% / 90% 水位验证:{pairs}"
            f"(每档 30 分钟)。100% 满载 30 分钟预计费用约 <b style='color:#dc2626'>{top_cost_rate / 2:.2f}</b> 元{full_cost}"
            "(按最高档实测速率折算,实际以饱和吞吐线性折算)。"
            "</div>"
        )

    # 指标含义说明
    extra_glossary = list(_METRIC_GLOSSARY)
    if ref_conc:
        extra_glossary = [
            ("水位百分比", f"以实测吞吐拐点并发 {ref_conc} 为 100% 基准,该档并发占满载容量的设计比例"),
            ("吞吐达成率", "该档实测 RPS ÷ 本次运行最高档 RPS。90% 档若达成率 ≈100% 说明膝点过后只剩延迟上涨"),
        ] + extra_glossary
    glossary_rows = "".join(
        f"<tr><td style='white-space:nowrap;font-weight:600'>{k}</td><td>{v}</td></tr>"
        for k, v in extra_glossary
    )
    glossary_html = (
        "<details style='margin-top:12px'><summary style='cursor:pointer;color:#2563eb;font-weight:600'>"
        "指标含义说明(点击展开)</summary>"
        "<table class='kv' style='margin-top:8px'><thead><tr><th style='width:220px'>指标</th><th>含义与解读</th></tr></thead>"
        f"<tbody>{glossary_rows}</tbody></table></details>"
    )

    # 折线图在上,对比表在下(用户定稿布局)
    chart_html = _render_sweep_charts(metrics, first=True) or ""

    return (
        "<h3 class='sec'>分档对比(并发扫档)</h3>"
        + capacity_banner
        + (f"<div class='chart'>{chart_html}</div>" if chart_html else "")
        + "<p class='muted' style='margin:4px 0 8px'>横向对比每个并发档位的表现,寻找吞吐饱和拐点与延迟恶化拐点。"
        "判定准则:RPS 增速 &lt;5% = 吞吐饱和;错误率 &gt;0.5% = 过载;TTFT P95 &gt;2s = 超出生产体验红线。</p>"
        "<div style='overflow-x:auto'>"
        f"<table class='kv'><thead><tr>{head_html}</tr></thead>"
        f"<tbody>{''.join(body_rows)}</tbody></table></div>"
        + inflection_note
        + glossary_html
    )


def _render_sweep_charts(metrics: dict[str, Any], first: bool) -> Optional[str]:
    """sweep 分档对比图:RPS+错误率 vs 并发(上),TTFT+端到端 P95 vs 并发(下)。"""
    try:
        import plotly.graph_objects as go
        from plotly.subplots import make_subplots
    except ImportError:
        return None

    tiers = metrics.get("sweep_tiers") or []
    if len(tiers) < 2:
        return None
    concs = [t.get("concurrency") for t in tiers]
    rps = [(t.get("metrics") or {}).get("rps") or 0 for t in tiers]
    errs = [(t.get("metrics") or {}).get("error_rate") or 0 for t in tiers]
    ttft = [(t.get("metrics") or {}).get("ttft_avg_ms") for t in tiers]
    ttft95 = [(t.get("metrics") or {}).get("ttft_p95_ms") for t in tiers]
    p95 = [(t.get("metrics") or {}).get("p95_ms") for t in tiers]

    fig = make_subplots(
        rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.12,
        subplot_titles=("吞吐与稳定性(RPS vs 错误率)", "延迟恶化(TTFT vs 端到端 P95)"),
        specs=[[{"secondary_y": True}], [{"secondary_y": True}]],
    )
    # 上:RPS(面积) + 错误率(折线,右轴)
    fig.add_trace(go.Scatter(x=concs, y=rps, name="RPS", line=dict(color="#2563eb", width=2),
                             fill="tozeroy", fillcolor="rgba(37,99,235,0.1)"),
                  row=1, col=1, secondary_y=False)
    fig.add_trace(go.Scatter(x=concs, y=errs, name="错误率(%)", line=dict(color="#dc2626", width=2, dash="dot")),
                  row=1, col=1, secondary_y=True)
    # 下:TTFT / TTFT P95 / P95
    if any(ttft):
        fig.add_trace(go.Scatter(x=concs, y=ttft, name="TTFT 均值", line=dict(color="#7c3aed", width=2)),
                      row=2, col=1, secondary_y=False)
    if any(ttft95):
        fig.add_trace(go.Scatter(x=concs, y=ttft95, name="TTFT P95", line=dict(color="#dc2626", width=1.5)),
                      row=2, col=1, secondary_y=False)
    if any(p95):
        fig.add_trace(go.Scatter(x=concs, y=p95, name="端到端 P95", line=dict(color="#f59e0b", width=2, dash="dash")),
                      row=2, col=1, secondary_y=True)

    # MLPerf 生产红线 TTFT=2s
    fig.add_hline(y=2000, line_dash="dash", line_color="#16a34a", opacity=0.6,
                  annotation_text="TTFT 生产红线 2s", annotation_position="top left",
                  row=2, col=1, secondary_y=False)

    fig.update_xaxes(title_text="并发数", row=2, col=1)
    fig.update_yaxes(title_text="RPS", row=1, col=1, secondary_y=False)
    fig.update_yaxes(title_text="错误率(%)", row=1, col=1, secondary_y=True)
    fig.update_yaxes(title_text="时延(ms)", row=2, col=1, secondary_y=False)
    # 右副轴要装 5 位数量级刻度(如 58000),留足边距防止刻度标签压住折线;
    # x 轴两端留 4% 留白,避免端点数据贴到副轴
    if concs:
        span = max(concs) - min(concs)
        pad = max(span * 0.04, max(concs) * 0.01, 4)
        fig.update_xaxes(range=[max(0, min(concs) - pad), max(concs) + pad])
    fig.update_layout(
        title="分档对比:吞吐饱和点与延迟恶化点",
        height=560, margin=dict(t=70, b=40, l=60, r=110),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
    )
    return _fig_html(fig, first=first)


def run_report_category(run: Any) -> str | None:
    """一次父运行只有一份报告；混合运行仍保留其全部场景明细。"""
    from deeptutor.testlab_backend.services.perf_domains import run_domains

    domains = run_domains(run)
    return domains[0] if domains else getattr(run, "category", None)


def _report_dir(project_identifier: str, run_identifier: str, category: str | None = None) -> Path:
    return workspace_root_for_domain(category) / REPORT_DIR_NAME / project_identifier / run_identifier


def report_file(project_identifier: str, run_identifier: str, category: str | None = None) -> Path:
    return _report_dir(project_identifier, run_identifier, category) / "index.html"


def existing_report_file(run: Any, project_identifier: str) -> Path:
    """读取与写入共用域路径；旧域内的历史 HTML 只读兼容，不跨项目借用。"""
    category = run_report_category(run)
    path = report_file(project_identifier, run.identifier, category)
    if path.is_file():
        return path
    legacy = report_file(project_identifier, run.identifier)
    if category in ("llm", "business") and legacy.is_file():
        return legacy
    # 早期汇总运行已持久化旧根路径，必须同时匹配项目和运行编号。
    stored = str(getattr(run, "report_path", None) or "")
    if (getattr(run, "config", None) or {}).get("scope") == "operation" and stored.startswith("perf-reports/"):
        candidate = workspace_root_for_domain(None) / stored
        expected = workspace_root_for_domain(None) / REPORT_DIR_NAME / project_identifier / run.identifier / "index.html"
        if candidate == expected and candidate.is_file():
            return candidate
    return path


def delete_run_report(project_identifier: str, run_identifier: str, category: str | None = None) -> None:
    import shutil

    shutil.rmtree(_report_dir(project_identifier, run_identifier, category), ignore_errors=True)


def _fmt_dt(dt: Optional[datetime]) -> str:
    if not dt:
        return "—"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _fig_html(fig: Any, first: bool) -> str:
    import plotly.io as pio

    return pio.to_html(
        fig,
        full_html=False,
        include_plotlyjs="inline" if first else False,
        config={"displaylogo": False, "responsive": True, "locale": "zh-CN"},
    )


def _series_from_locust_csv(csv_path: Path) -> Optional[dict[str, list]]:
    """Locust stats_stats_history.csv → {times, rps, p95, p50};只取 Aggregated 行。"""
    if not csv_path.exists():
        return None
    times: list[float] = []
    rps: list[float] = []
    p95: list[float] = []
    p50: list[float] = []
    try:
        with open(csv_path, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if row.get("Name") != "Aggregated":
                    continue
                times.append(float(row["Timestamp"]))
                rps.append(float(row.get("Requests/s") or 0))
                p95.append(float(row.get("95%") or 0))
                p50.append(float(row.get("50%") or 0))
    except Exception as e:  # noqa: BLE001
        logger.warning("perf 报告:解析 locust 时序 CSV 失败 %s: %s", csv_path, e)
        return None
    if len(times) < 2:
        return None
    t0 = times[0]
    return {"times": [round(t - t0, 1) for t in times], "rps": rps, "p95": p95, "p50": p50}


def _series_from_evalscope(outputs_dir: Path) -> Optional[dict[str, list]]:
    """EvalScope outputs/<PS>/parallel_*/workload_timeline.json → {times, rps, throughput}(宽松解析)。"""
    for timeline in outputs_dir.glob("parallel_*/workload_timeline.json"):
        try:
            data = json.loads(timeline.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(data, list) or len(data) < 2:
            continue
        times: list[float] = []
        rps: list[float] = []
        throughput: list[float] = []
        for point in data:
            if not isinstance(point, dict):
                continue
            t = point.get("time") or point.get("timestamp") or point.get("t")
            if t is None:
                continue
            times.append(float(t))
            rps.append(float(point.get("requests_per_second") or point.get("rps") or 0))
            throughput.append(float(point.get("tokens_per_second") or point.get("output_tokens_per_second") or 0))
        if len(times) >= 2:
            t0 = times[0]
            return {"times": [round(t - t0, 1) for t in times], "rps": rps, "throughput": throughput}
    return None


def _render_gpustack_section(snapshots: list[dict], first: bool) -> Optional[str]:
    """渲染 GPUstack 监控数据图表(GPU 利用率/显存/温度 + 模型推理指标)"""
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots

    if not snapshots:
        return None

    # 聚合 GPU 指标(取所有快照的平均值)
    gpu_util_avg: list[float] = []
    mem_util_avg: list[float] = []
    temp_avg: list[float] = []
    times: list[float] = []

    for snap in snapshots:
        gpu_metrics = snap.get("gpu_metrics") or []
        if not isinstance(gpu_metrics, list):
            continue
        for gpu in gpu_metrics:
            if not isinstance(gpu, dict):
                continue
            gpu_util_avg.append(float(gpu.get("utilization", 0)))
            mem_util_avg.append(float(gpu.get("memory_utilization", 0)))
            temp_avg.append(float(gpu.get("temperature", 0)))
            times.append(float(snap.get("snapshot_time", 0)))

    if not times:
        return None

    # 时间相对化
    t0 = min(times)
    rel_times = [round(t - t0, 1) for t in times]

    # 创建 2x2 子图:GPU 利用率 / 显存利用率 / 温度 / 模型请求速率
    fig = make_subplots(
        rows=2, cols=2,
        subplot_titles=("GPU 利用率 (%)", "显存利用率 (%)", "GPU 温度 (°C)", "模型推理请求速率 (RPM)"),
        vertical_spacing=0.12,
        horizontal_spacing=0.08,
    )

    # GPU 利用率
    fig.add_trace(
        go.Scatter(x=rel_times, y=gpu_util_avg, name="GPU 利用率", line=dict(color="#2563eb"), fill="tozeroy", fillcolor="rgba(37,99,235,0.15)"),
        row=1, col=1,
    )

    # 显存利用率
    fig.add_trace(
        go.Scatter(x=rel_times, y=mem_util_avg, name="显存利用率", line=dict(color="#7c3aed"), fill="tozeroy", fillcolor="rgba(124,58,237,0.15)"),
        row=1, col=2,
    )

    # 温度
    fig.add_trace(
        go.Scatter(x=rel_times, y=temp_avg, name="温度", line=dict(color="#dc2626")),
        row=2, col=1,
    )

    # 模型推理指标(从 model_metrics 提取)
    model_rpm: list[float] = []
    for snap in snapshots:
        model_metrics = snap.get("model_metrics") or []
        if not isinstance(model_metrics, list):
            model_rpm.append(0)
            continue
        rpm_sum = sum(float(m.get("requests_per_minute", 0)) for m in model_metrics if isinstance(m, dict))
        model_rpm.append(rpm_sum)

    fig.add_trace(
        go.Scatter(x=rel_times, y=model_rpm, name="模型 RPM", line=dict(color="#16a34a"), fill="tozeroy", fillcolor="rgba(22,163,74,0.15)"),
        row=2, col=2,
    )

    fig.update_xaxes(title_text="运行秒数", row=2, col=1)
    fig.update_xaxes(title_text="运行秒数", row=2, col=2)
    fig.update_layout(
        title="GPUstack 监控数据(压测期间)",
        height=500,
        margin=dict(t=60, b=40, l=50, r=20),
        showlegend=False,
    )

    return _fig_html(fig, first=first)


def build_report_html(
    *,
    scenario_name: str,
    scenario_identifier: str,
    run: Any,
    metrics: dict[str, Any],
    series: Optional[dict[str, list]] = None,
    samples: Optional[list] = None,
    gpustack_snapshots: Optional[list[dict]] = None,
) -> str:
    try:
        import plotly.graph_objects as go
    except ImportError:
        # 文字结果与错误现场必须始终可发布；图表是增强展示，不应使整次运行没有报告。
        go = None
        logger.warning("plotly 未安装：本次报告仅呈现文字和指标表，不生成图表")

    category = run.category
    thresholds = (run.config or {}).get("thresholds") or {}
    if run.error_message:
        status_label, status_color = "执行失败", "#dc2626"
    else:
        status_label, status_color = _STATUS_LABELS.get(run.status, (run.status, "#6b7280"))
    started, finished = _fmt_dt(run.started_at), _fmt_dt(run.finished_at)
    duration = f"{(run.duration_ms or 0) / 1000:.1f}s"

    # ---------- 结论区 ----------
    if run.status == "completed":
        conclusion = '<div class="banner ok">✓ 性能测试通过:全部阈值达标</div>'
    elif run.status == "failed" and run.error_message:
        conclusion = f'<div class="banner fail">✗ 执行失败:{html.escape(run.error_message).replace(chr(10), "<br>")}</div>'
    elif run.status == "failed":
        items = "".join(f"<li>{html.escape(str(r))}</li>" for r in (run.failure_reasons or []))
        conclusion = f'<div class="banner fail">✗ 阈值未达标:<ul>{items}</ul></div>'
    elif run.status == "error":
        conclusion = f'<div class="banner warn">⚠ 执行错误:{run.error_message or "未知原因"}</div>'
    else:
        conclusion = f'<div class="banner muted">⏹ 运行被取消:{run.error_message or ""}</div>'

    # ---------- 指标表 ----------
    rows = []
    for key, value in metrics.items():
        if key in ("engine", "errors_by_type", "sampled") or value is None or isinstance(value, (dict, list)):
            continue
        label = _METRIC_LABELS.get(key, key)
        rows.append(f"<tr><td>{label}</td><td class='num'>{value}</td></tr>")
    metrics_table = "<table class='kv'><thead><tr><th>指标</th><th>数值</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table>"

    # 错误形态分类(2026-11-01:401/429/超时/连接/OOM,不要统一糊成'超时')
    extra_blocks: list[str] = []
    errors_by_type = metrics.get("errors_by_type") or {}
    if errors_by_type:
        rows_e = "".join(
            f"<tr><td class='mono'>{k}</td><td class='num'>{v}</td></tr>" for k, v in errors_by_type.items()
        )
        extra_blocks.append(
            "<h3 class='sec'>错误形态分类</h3>"
            "<table class='kv'><thead><tr><th>错误类型</th><th>次数</th></tr></thead><tbody>"
            + rows_e + "</tbody></table>"
        )

    # GPU 遥测(服务端 nvidia-smi 采样;2026-11-01)
    gpu = metrics.get("gpu_telemetry") or {}
    if gpu:
        if gpu.get("samples", 0) > 0:
            row = (
                f"<tr><td class='mono'>采样</td><td class='num'>{gpu['samples']} 次</td></tr>"
                f"<tr><td class='mono'>GPU 利用率 avg/max</td><td class='num'>{gpu['avg_util_pct']}% / {gpu['max_util_pct']}%</td></tr>"
                f"<tr><td class='mono'>显存利用率 avg</td><td class='num'>{gpu['avg_mem_pct']}%</td></tr>"
                f"<tr><td class='mono'>峰值功耗</td><td class='num'>{gpu['max_power_w']} W</td></tr>"
                f"<tr><td class='mono'>峰值温度</td><td class='num'>{gpu['max_temp_c']} °C</td></tr>"
            )
            extra_blocks.append(
                "<h3 class='sec'>服务端 GPU 遥测</h3>"
                "<table class='kv'><thead><tr><th>项</th><th>值</th></tr></thead><tbody>"
                + row + "</tbody></table>"
            )
        elif gpu.get("errors"):
            extra_blocks.append(
                "<p class='muted'>GPU 遥测采样失败: " + "; ".join(str(e) for e in (gpu.get("errors") or [])[:3]) + "</p>"
            )

    # token 消耗与成本(2026-11-02:成本核算;长时运行无条件显示,未配单价也给 token 数)
    cost = metrics.get("token_cost") or {}
    bd = cost.get("breakdown") or {}
    tok_any_in = metrics.get("input_tokens_total") or 0
    tok_any_out = metrics.get("output_tokens_total") or metrics.get("completion_tokens_total") or 0
    duration_min = (run.duration_ms or 0) / 60000
    if cost and bd:
        cost_rows = (
            f"<tr><td>输入 token(总计)</td><td class='num'>{bd.get('input_total_tokens', 0):,}</td>"
            f"<td class='num'>{bd.get('price_input_per_1m', 0)} 元/百万</td>"
            f"<td class='num'>—</td></tr>"
            f"<tr><td> ├ 净输入(未命中缓存)</td><td class='num'>{bd.get('input_net_tokens', 0):,}</td>"
            f"<td class='num'>同上</td>"
            f"<td class='num'>{bd.get('cost_input_net_yuan', 0):.6f} 元</td></tr>"
            f"<tr><td> └ 缓存命中</td><td class='num'>{bd.get('input_cached_tokens', 0):,}</td>"
            f"<td class='num'>{bd.get('price_cached_per_1m', 0)} 元/百万</td>"
            f"<td class='num'>{bd.get('cost_input_cached_yuan', 0):.6f} 元</td></tr>"
            f"<tr><td>输出 token</td><td class='num'>{bd.get('output_tokens', 0):,}</td>"
            f"<td class='num'>{bd.get('price_output_per_1m', 0)} 元/百万</td>"
            f"<td class='num'>{bd.get('cost_output_yuan', 0):.6f} 元</td></tr>"
        )
        total_yuan = cost.get("total_yuan", 0)
        per_1k = cost.get("per_1k_req_yuan", 0)
        # 长时运行(≥10min)补充能耗推算:按每分钟费用外推 1h/1d 成本
        cost_rate = f"<span style='margin-left:24px'>每分钟费用:<b>{total_yuan / duration_min:.4f}</b> 元</span>" if duration_min >= 1 else ""
        extra_blocks.append(
            "<h3 class='sec'>Token 消耗与成本</h3>"
            "<table class='kv'><thead><tr><th>类别</th><th>Token 数</th><th>单价</th><th>费用</th></tr></thead><tbody>"
            + cost_rows + "</tbody></table>"
            + f"<div style='margin-top:10px;font-size:14px'>"
            + f"<span style='margin-right:24px'>总费用:<b style='color:#dc2626;font-size:16px'>{total_yuan:.4f}</b> 元</span>"
            + f"<span>每千请求费用:<b>{per_1k:.4f}</b> 元</span>"
            + cost_rate
            + f"</div>"
            + (
                f"<div style='margin-top:8px;font-size:13px;color:var(--muted)'>长时运行成本外推:"
                f" 1 小时 ≈ <b>{total_yuan / duration_min * 60:.2f}</b> 元 ·"
                f" 1 天(24h 连续) ≈ <b>{total_yuan / duration_min * 1440:.2f}</b> 元 ·"
                f" 30 天 ≈ <b>{total_yuan / duration_min * 1440 * 30:.0f}</b> 元"
                f"(按本次运行平均速率线性折算,仅供容量规划参考)</div>"
                if duration_min >= 10 else ""
            )
        )
    elif tok_any_in or tok_any_out:
        # 未配置 pricing:仅显示 token 消耗,引导配置单价
        cached = metrics.get("cached_tokens_total") or 0
        rows_tok = (
            f"<tr><td>输入 token(含缓存命中)</td><td class='num'>{int(tok_any_in):,}</td></tr>"
            f"<tr><td> └ 缓存命中</td><td class='num'>{int(cached):,}</td></tr>"
            f"<tr><td>输出 token</td><td class='num'>{int(tok_any_out):,}</td></tr>"
            f"<tr><td>合计</td><td class='num'>{int(tok_any_in + tok_any_out):,}</td></tr>"
        )
        extra_blocks.append(
            "<h3 class='sec'>Token 消耗</h3>"
            "<table class='kv'><thead><tr><th>类别</th><th>Token 数</th></tr></thead><tbody>"
            + rows_tok + "</tbody></table>"
            + "<p class='muted' style='margin-top:8px;font-size:12px'>"
            + "未配置 Token 单价,未产生费用核算。在场景编辑底部「Token 单价」填入 input/cached/output 单价(元/百万token)后,运行报告会自动折算费用并做长时成本外推。"
            + "</p>"
        )

    # sweep 分档对比表 + 指标含义说明(2026-11-02)
    # 产能水位元数据:场景 config 声明,运行时快照进 run.config,报告照此渲染水位百分比与 100% 满载外推
    cfg_snap = run.config or {}
    capacity = None
    if cfg_snap.get("capacity_reference_conc"):
        capacity = {
            "reference_conc": cfg_snap.get("capacity_reference_conc"),
            "percents": cfg_snap.get("capacity_percents") or [],
            "tier_seconds": cfg_snap.get("duration_seconds"),
        }
    sweep_section = _render_sweep_tiers_section(metrics, capacity=capacity)
    if sweep_section:
        extra_blocks.append(sweep_section)

    charts: list[str] = []

    # sweep 对比图与表格已融合在"分档对比"区块(extra_blocks),不重复进图表卡

    # ---------- 阈值 vs 实测 ----------
    th_items = []
    for th_key, (label, metric_key, _direction) in _THRESHOLD_LABELS.items():
        if th_key not in thresholds:
            continue
        actual = metrics.get(metric_key)
        if actual is None:
            continue
        th_items.append((label, thresholds[th_key], actual))
    if go is not None and th_items:
        fig = go.Figure()
        fig.add_bar(name="阈值", x=[i[0] for i in th_items], y=[i[1] for i in th_items], marker_color="#94a3b8")
        fig.add_bar(name="实测", x=[i[0] for i in th_items], y=[round(float(i[2]), 2) for i in th_items], marker_color="#2563eb")
        fig.update_layout(barmode="group", title="阈值 vs 实测", margin=dict(t=50, b=40, l=40, r=20), height=320)
        charts.append(_fig_html(fig, first=not charts))

    # ---------- 类别专属图表 ----------
    if go is not None and series and series.get("times"):
        times = series["times"]
        if category == "business":
            fig = go.Figure()
            fig.add_scatter(x=times, y=series["p95"], name="P95(ms)", line=dict(color="#dc2626"))
            fig.add_scatter(x=times, y=series["p50"], name="P50(ms)", line=dict(color="#2563eb"))
            fig.update_layout(title="响应时间趋势", xaxis_title="运行秒数", yaxis_title="时延(ms)",
                              margin=dict(t=50, b=40, l=40, r=20), height=320)
            charts.append(_fig_html(fig, first=not charts))
            fig = go.Figure()
            fig.add_scatter(x=times, y=series["rps"], name="RPS", line=dict(color="#16a34a"), fill="tozeroy", fillcolor="rgba(22,163,74,0.12)")
            fig.update_layout(title="吞吐量趋势", xaxis_title="运行秒数", yaxis_title="RPS",
                              margin=dict(t=50, b=40, l=40, r=20), height=320)
            charts.append(_fig_html(fig, first=not charts))
        elif category == "llm":
            fig = go.Figure()
            if any(series.get("throughput") or []):
                fig.add_scatter(x=times, y=series["throughput"], name="tok/s", line=dict(color="#7c3aed"))
            if any(series.get("rps") or []):
                fig.add_scatter(x=times, y=series["rps"], name="RPS", line=dict(color="#16a34a"))
            if fig.data:
                fig.update_layout(title="吞吐趋势", xaxis_title="运行秒数",
                                  margin=dict(t=50, b=40, l=40, r=20), height=320)
                charts.append(_fig_html(fig, first=not charts))

    if go is not None and category == "agent" and samples:
        latencies = sorted(s.latency_ms for s in samples if s.ok and s.latency_ms > 0)
        if latencies:
            fig = go.Figure()
            fig.add_histogram(x=latencies, nbinsx=min(30, max(5, len(latencies) // 3)), marker_color="#2563eb")
            fig.update_layout(title="端到端时延分布", xaxis_title="时延(ms)", yaxis_title="请求数",
                              margin=dict(t=50, b=40, l=40, r=20), height=320)
            charts.append(_fig_html(fig, first=not charts))

    # ---------- LLM 专项指标条形图 ----------
    if go is not None and category == "llm":
        llm_keys = ["ttft_avg_ms", "ttft_p90_ms", "ttft_p99_ms", "tpot_avg_ms", "itl_avg_ms", "tokens_per_sec_avg", "total_throughput_tok_s", "kv_cache_hit_rate_pct", "steady_cv_pct"]
        items = [(_METRIC_LABELS[k], metrics[k]) for k in llm_keys if metrics.get(k) is not None]
        if items:
            fig = go.Figure()
            fig.add_bar(x=[i[0] for i in items], y=[round(float(i[1]), 2) for i in items], marker_color="#7c3aed",
                        text=[round(float(i[1]), 2) for i in items], textposition="outside")
            fig.update_layout(title="LLM 专项指标", margin=dict(t=50, b=40, l=40, r=20), height=320)
            charts.append(_fig_html(fig, first=not charts))

    # ---------- Token 消耗堆叠图(任何类别,有数据即显) ----------
    tok_in = metrics.get("input_tokens_total") or 0
    tok_cached = metrics.get("cached_tokens_total") or 0
    tok_out = metrics.get("output_tokens_total") or metrics.get("completion_tokens_total") or 0
    if go is not None and (tok_in or tok_out):
        tok_net = max(tok_in - tok_cached, 0)
        fig = go.Figure()
        fig.add_bar(x=["Token 消耗"], y=[tok_net], name=f"净输入 ({tok_net:,})", marker_color="#2563eb")
        fig.add_bar(x=["Token 消耗"], y=[tok_cached], name=f"缓存命中 ({tok_cached:,})", marker_color="#0ea5e9")
        fig.add_bar(x=["Token 消耗"], y=[tok_out], name=f"输出 ({tok_out:,})", marker_color="#7c3aed")
        fig.update_layout(
            barmode="stack",
            title=f"Token 消耗分布(总计 {tok_in + tok_out:,} tokens)",
            margin=dict(t=50, b=40, l=40, r=20),
            height=280,
        )
        charts.append(_fig_html(fig, first=not charts))

    # ---------- GPUstack 监控数据(2026-11-02) ----------
    if gpustack_snapshots:
        gpustack_section = _render_gpustack_section(gpustack_snapshots, first=not charts)
        if gpustack_section:
            charts.append(gpustack_section)

    charts_html = "".join(f'<div class="chart">{c}</div>' for c in charts)
    generated = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")

    # 头部资源消耗大字卡:token 总量 + 费用(有数据即显示;长时运行最关注的结论)
    head_cost_html = ""
    total_tok = (metrics.get("input_tokens_total") or 0) + (metrics.get("output_tokens_total") or metrics.get("completion_tokens_total") or 0)
    total_yuan_head = cost.get("total_yuan")
    if total_tok or total_yuan_head:
        items_cost = [f"<div class='stat'><div class='stat-v'>{int(total_tok):,}</div><div class='stat-l'>Token 总量</div></div>"]
        items_cost.append(f"<div class='stat'><div class='stat-v'>{int(metrics.get('input_tokens_total') or 0):,}</div><div class='stat-l'>输入 token</div></div>")
        items_cost.append(f"<div class='stat'><div class='stat-v'>{int(metrics.get('output_tokens_total') or metrics.get('completion_tokens_total') or 0):,}</div><div class='stat-l'>输出 token</div></div>")
        if total_yuan_head is not None:
            items_cost.append(
                f"<div class='stat'><div class='stat-v' style='color:#dc2626'>{total_yuan_head:.4f} 元</div>"
                f"<div class='stat-l'>本次运行费用</div></div>"
            )
            if duration_min >= 10:
                items_cost.append(
                    f"<div class='stat'><div class='stat-v'>{total_yuan_head / duration_min * 60:.2f} 元/h</div>"
                    f"<div class='stat-l'>长时外推费率</div></div>"
                )
        head_cost_html = (
            "<div class='card'><h2>资源消耗概览</h2>"
            f"<div class='stat-row'>{''.join(items_cost)}</div></div>"
        )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>性能测试报告 {run.identifier}</title>
<style>
  :root {{ --border:#e2e8f0; --muted:#64748b; --fg:#0f172a; }}
  * {{ box-sizing:border-box; }}
  body {{ font-family:-apple-system,"Segoe UI","Microsoft YaHei",Roboto,sans-serif; margin:0; background:#f8fafc; color:var(--fg); }}
  .page {{ max-width:1080px; margin:0 auto; padding:32px 24px 48px; }}
  .card {{ background:#fff; border:1px solid var(--border); border-radius:12px; padding:20px 24px; margin-bottom:20px; box-shadow:0 1px 2px rgba(15,23,42,.04); }}
  h1 {{ font-size:22px; margin:0 0 4px; }}
  h2 {{ font-size:15px; margin:0 0 12px; color:var(--muted); font-weight:600; }}
  .meta {{ display:flex; flex-wrap:wrap; gap:8px 24px; color:var(--muted); font-size:13px; margin-top:10px; }}
  .pill {{ display:inline-block; padding:2px 12px; border-radius:999px; color:#fff; font-size:13px; background:{status_color}; }}
  .banner {{ border-radius:10px; padding:14px 18px; font-size:14px; }}
  .banner.ok {{ background:#f0fdf4; border:1px solid #bbf7d0; color:#15803d; }}
  .banner.fail {{ background:#fef2f2; border:1px solid #fecaca; color:#b91c1c; }}
  .banner.warn {{ background:#fffbeb; border:1px solid #fde68a; color:#b45309; }}
  .banner.muted {{ background:#f1f5f9; border:1px solid var(--border); color:var(--muted); }}
  .banner ul {{ margin:6px 0 0; padding-left:20px; }}
  table.kv {{ width:100%; border-collapse:collapse; font-size:13px; }}
  table.kv th, table.kv td {{ text-align:left; padding:8px 10px; border-bottom:1px solid var(--border); }}
  table.kv th {{ background:#f8fafc; color:var(--muted); font-weight:600; white-space:nowrap; }}
  td.num {{ font-variant-numeric:tabular-nums; font-family:ui-monospace,SFMono-Regular,Menlo,monospace; }}
  .sec {{ font-size:14px; margin:20px 0 8px; color:var(--fg); font-weight:600; }}
  .stat-row {{ display:flex; flex-wrap:wrap; gap:12px 32px; }}
  .stat {{ min-width:120px; }}
  .stat-v {{ font-size:22px; font-weight:700; font-variant-numeric:tabular-nums; }}
  .stat-l {{ font-size:12px; color:var(--muted); margin-top:2px; }}
  .chart {{ margin-top:4px; }}
  footer {{ color:var(--muted); font-size:12px; text-align:center; margin-top:24px; }}
  @media print {{ body {{ background:#fff; }} .card {{ box-shadow:none; break-inside:avoid; }} }}
</style>
</head>
<body><div class="page">
  <div class="card">
    <h1>性能测试报告 <span class="pill">{status_label}</span></h1>
    <div style="font-size:15px;margin-top:4px">{scenario_name} <span style="color:var(--muted)">({scenario_identifier})</span></div>
    <div class="meta">
      <span>运行编号:{run.identifier}</span>
      <span>类别:{_CATEGORY_LABELS.get(category, category)}</span>
      <span>开始:{started}</span>
      <span>结束:{finished}</span>
      <span>耗时:{duration}</span>
    </div>
  </div>
  <div class="card">{conclusion}</div>
  {head_cost_html}
  <div class="card"><h2>聚合指标</h2>{metrics_table}{''.join(extra_blocks)}</div>
  {f'<div class="card"><h2>趋势与分布</h2>{charts_html}</div>' if charts else ""}
  <footer>AI 自动化测试平台 · 性能测试模块 · 报告生成于 {generated}</footer>
</div></body>
</html>"""


def render_run_report(
    run: Any,
    *,
    project_identifier: str,
    scenario_name: str,
    scenario_identifier: str,
    samples: Optional[list] = None,
    gpustack_snapshots: Optional[list[dict]] = None,
) -> Optional[str]:
    """渲染本次运行的 HTML 报告;返回相对 workspace root 的报告路径(失败返回 None,不抛)。

    Args:
        gpustack_snapshots: 预先查询的 GPUstack 监控快照数据(可选,避免在 async 上下文中同步查询)
    """
    try:
        series = None
        scene_dir = None
        if run.scenario_id and run.category in ("business", "llm"):
            scene_dir = _scene_dir_for(project_identifier, scenario_identifier, run.category)
        if run.category == "business" and scene_dir:
            series = _series_from_locust_csv(scene_dir / "results" / "stats_stats_history.csv")
        elif run.category == "llm" and scene_dir:
            series = _series_from_evalscope(scene_dir / "outputs" / scenario_identifier)

        html = build_report_html(
            scenario_name=scenario_name,
            scenario_identifier=scenario_identifier,
            run=run,
            metrics=run.metrics or {},
            series=series,
            samples=samples,
            gpustack_snapshots=gpustack_snapshots,
        )
        out_file = report_file(project_identifier, run.identifier, run.category)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        temp = out_file.with_suffix(".tmp")
        temp.write_text(html, encoding="utf-8")
        temp.replace(out_file)
        from deeptutor.testlab_backend.services import perf_report_artifacts
        scenario = {"name": scenario_name, "identifier": scenario_identifier, "config": run.config or {}}
        files = perf_report_artifacts.write_snapshot_reports(
            run, scenario, project_identifier=project_identifier, history_backfill=False,
            directory=out_file.parent,
        )
        logger.info("perf run %s 标准报告已发布: %d 个同源文件", run.identifier, len(files))
        rel = out_file.relative_to(out_file.parents[2]).as_posix()
        logger.info("perf run %s 报告已生成: %s (%.1f KB)", run.identifier, rel, len(html) / 1024)
        return rel
    except Exception as e:  # noqa: BLE001
        logger.warning("perf run %s 报告生成失败(不影响运行结果): %s", run.identifier, e)
        return None


def _scene_dir_for(
    project_identifier: str, scenario_identifier: str, category: str | None = None,
) -> Path:
    from deeptutor.testlab_backend.services.perf_domains import workspace_root_for_domain

    domain_scene = workspace_root_for_domain(category) / project_identifier / scenario_identifier
    if category not in ("llm", "business"):
        return domain_scene

    def has_series_artifacts(scene_dir: Path) -> bool:
        if category == "llm":
            outputs = scene_dir / "outputs" / scenario_identifier
            return any(outputs.glob("parallel_*/workload_timeline.json"))
        return (scene_dir / "results" / "stats_stats_history.csv").is_file()

    legacy_scene = workspace_root_for_domain(None) / project_identifier / scenario_identifier
    if not has_series_artifacts(domain_scene) and has_series_artifacts(legacy_scene):
        return legacy_scene
    return domain_scene


def _operation_children_section(run: Any) -> str:
    """汇总运行保留每个场景的真实指标，不把时延百分位做错误求和。"""
    children = (run.metrics or {}).get("scenarios") or []
    if not children:
        return ""
    headers = ("场景", "类别", "状态", "请求数", "失败数", "错误率", "RPS", "P95", "P99", "TTFT", "生成 tok/s", "明细")
    rows = []
    for child in children:
        m = child.get("metrics") or {}
        error = child.get("error_message")
        details = child.get("failure_reasons") or []
        if error:
            details = [error, *details]
        note = "<br>".join(html.escape(str(x)) for x in details) or "—"
        if not details and child.get("sweep_tiers") is not None:
            note = f"{len(child.get('sweep_tiers') or [])} 个并发档位，逐档指标保留于运行快照"
        if child.get("attachment_path"):
            note = f"原始附件：{html.escape(str(child['attachment_path']))}<br>{note}"
        cells = (
            f"{html.escape(str(child.get('scenario_identifier') or ''))} {html.escape(str(child.get('name') or ''))}",
            html.escape(_CATEGORY_LABELS.get(child.get("category"), str(child.get("category") or "—"))),
            html.escape(str(child.get("status") or "—")),
            _fmt_num(m.get("total_requests"), 0), _fmt_num(m.get("failed"), 0),
            _fmt_num(m.get("error_rate")) + "%", _fmt_num(m.get("rps")),
            _fmt_num(m.get("p95_ms"), 1) + "ms", _fmt_num(m.get("p99_ms"), 1) + "ms",
            _fmt_num(m.get("ttft_avg_ms"), 1) + "ms", _fmt_num(m.get("tokens_per_sec_avg")), note,
        )
        rows.append("<tr>" + "".join(f"<td>{v}</td>" for v in cells) + "</tr>")
    return (
        "<h3 class='sec'>场景明细（各场景独立判定）</h3>"
        "<p class='muted'>P95/P99、TTFT 与吞吐指标只在各自场景内统计；合计区不累加或平均这些值。</p>"
        "<div style='overflow-x:auto'><table class='kv'><thead><tr>"
        + "".join(f"<th>{h}</th>" for h in headers)
        + "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>"
    )


def render_operation_report(run: Any, *, project_identifier: str) -> Optional[str]:
    """整次场景选择只发布一份报告，子项的内嵌附件不被重复上传为公开报告。"""
    try:
        html_value = build_report_html(
            scenario_name=(run.config or {}).get("batch_name") or run.name,
            scenario_identifier=f"共 {len((run.config or {}).get('selected_scenarios') or [])} 个场景",
            run=run,
            metrics=run.metrics or {},
        )
        # 复用完整单文件布局：依赖库仅注入一次，场景明细附加在聚合指标后。
        child_section = _operation_children_section(run)
        report = html_value.replace("<footer>", child_section + "<footer>")
        out_file = report_file(project_identifier, run.identifier, run.category)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        # 原子替换：发布失败时不破坏已存在的报告，也不使用其他运行产物兜底。
        temp = out_file.with_suffix(".tmp")
        temp.write_text(report, encoding="utf-8")
        temp.replace(out_file)
        from deeptutor.testlab_backend.services import perf_report_artifacts
        scenario = {"name": (run.config or {}).get("batch_name") or run.name, "identifier": "", "config": run.config or {}}
        files = perf_report_artifacts.write_snapshot_reports(
            run, scenario, project_identifier=project_identifier, history_backfill=False,
            directory=out_file.parent,
        )
        logger.info("perf 汇总运行 %s 标准报告已发布: %d 个同源文件", run.identifier, len(files))
        return out_file.relative_to(out_file.parents[2]).as_posix()
    except Exception as exc:  # noqa: BLE001
        logger.warning("perf 汇总运行 %s 报告发布失败: %s", run.identifier, exc)
        return None
