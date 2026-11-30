"""sweep 扫荡单运行的汇总 HTML 报告

一次扫荡执行的逐档结果(存于 run.metrics.sweep_tiers)渲染为一份自包含报告:
- 结论区:拐点判定(perf_sweep.analyze_tiers)——拐点并发 / 峰值吞吐 / 生产水位
- 对比图:并发 × output tokens/s、RPS、P95 时延走势(定位陡增点)
- 档位明细表:各档完整指标与命中规则(拐点档高亮)
"""

from __future__ import annotations

import logging
from typing import Any

from deeptutor.testlab_backend.services import perf_sweep
from deeptutor.testlab_backend.services.perf_report import _STATUS_LABELS, _fmt_dt, _fig_html, report_file

logger = logging.getLogger(__name__)


def _fmt(v: Any, suffix: str = "") -> str:
    if v is None:
        return "—"
    return f"{v}{suffix}"


def _gpu_summary_html(run: Any) -> str:
    """服务端 GPU 遥测汇总(run 层,sweep 各档不分层)"""
    gpu = ((run.metrics or {}).get("gpu_telemetry")) or {}
    if not gpu or not gpu.get("samples"):
        return ""
    return (
        '<div class="banner" style="background:#eaf0fb;color:#1e3a8a;font-size:13px">'
        f"服务端 GPU 遥测(采样 {gpu['samples']} 次):利用率 avg {gpu['avg_util_pct']}% "
        f"/ max {gpu['max_util_pct']}%,显存 avg {gpu['avg_mem_pct']}%,"
        f"峰值功耗 {gpu['max_power_w']} W,峰值温度 {gpu['max_temp_c']} °C"
        "</div>"
    )


def _verdict_html(analysis: dict[str, Any]) -> str:
    if analysis["found"]:
        cap = analysis.get("capacity_knee_concurrency")
        cap_eff = analysis.get("capacity_effective_concurrency")
        exp = analysis.get("experience_knee_concurrency")
        stable = analysis.get("stable_max_concurrency")
        suspect = analysis.get("capacity_knee_suspect")
        plateau = analysis.get("plateau_start_concurrency")
        peak = f" · 峰值 {analysis['peak_tokens_per_sec']} tok/s" if analysis.get("peak_tokens_per_sec") else ""
        cap_txt = f"{cap}" + (f"(存疑→实际 {cap_eff})" if suspect and cap_eff else "")
        extra = ""
        if stable:
            extra += f'<div class="sub">稳定上限(错误率≤1% 的最高档) = <b>{stable}</b> 并发</div>'
        safe = analysis.get("experience_safe_concurrency")
        if safe:
            extra += f'<div class="sub">体验安全上限(TTFT 与错误率仍达标的最高档) = <b>{safe}</b> 并发</div>'
        if plateau:
            extra += f'<div class="sub">吞吐平台期自 <b>{plateau}</b> 并发起: 再加并发只增延迟不增吞吐</div>'
        if suspect:
            extra += ('<div class="sub">⚠ 该产能拐点档错误率非单调(更高并发档已恢复到低错误), '
                      '判为网关 429/5xx 瞬时抖动或渠道限流, 不作确定性产能上界</div>')
        return f"""
        <div class="banner knee">
          <div><b>产能拐点 {cap_txt if cap else '未触及'}{f' · 体验拐点 {exp}' if exp and exp != cap else ''}</b>{peak}</div>
          <div class="sub">生产水位 = min(0.7×稳定上限, 体验安全上限) = <b>{analysis['waterline_concurrency']}</b> 并发(驻点回填基准)</div>
          {extra}
          <div class="sub">产能拐点看吞吐回落/饱和或掉请求; 体验拐点看 TTFT 是否越过 SLO —— 两者分开, 避免把"刚开始排队"当成"产能见顶"</div>
        </div>"""
    wl = analysis.get("waterline_concurrency")
    wl_html = (f'<div class="sub">参考水位 = 0.7×稳定上限 = <b>{wl}</b> 并发(未触及拐点, 仅作起步值)</div>'
               if wl else "")
    return f"""
        <div class="banner nofind">
          <b>未检测到拐点</b>
          <div class="sub">当前档位区间未触顶:可上调最高档(如 ×2)重新执行扫荡</div>
          {wl_html}
        </div>"""


def _tiers_table(analysis: dict[str, Any]) -> str:
    rows = []
    for t in analysis["tiers"]:
        m_style = ' class="knee"' if analysis["found"] and t["concurrency"] == analysis["knee_concurrency"] else ""
        if t["status"] != "completed":
            cells = (f"<td class='mono'>{t['concurrency']}</td><td colspan='8' class='err'>"
                     f"{t['status']}: {t.get('error') or '无指标'}</td>")
        else:
            hits = ";".join(t.get("hits") or [])
            cells = (
                f"<td class='mono'>{t['concurrency']}</td>"
                f"<td class='mono'>{t.get('identifier') or '—'}</td>"
                f"<td class='mono'>{_fmt(t.get('total_requests'))}</td>"
                f"<td class='mono'>{_fmt(t.get('rps'))}</td>"
                f"<td class='mono'>{_fmt(t.get('tokens_per_sec'))}</td>"
                f"<td class='mono'>{_fmt(t.get('p95_ms'))}</td>"
                f"<td class='mono'>{_fmt(round(t['ttft_p95_ms'], 1) if t.get('ttft_p95_ms') is not None else None)}</td>"
                f"<td class='mono'>{_fmt(t.get('error_rate'), '%')}</td>"
                f"<td class='{ 'hit' if hits else 'ok' }'>{hits or '通过'}</td>"
            )
        rows.append(f"<tr{m_style}>{cells}</tr>")
    return f"""
    <table>
      <thead><tr>
        <th>并发</th><th>档位</th><th>请求数</th><th>RPS</th><th>tok/s</th>
        <th>p95(ms)</th><th>TTFT p95(ms)</th><th>错误率</th><th>判定</th>
      </tr></thead>
      <tbody>{''.join(rows)}</tbody>
    </table>"""


def _chart_html(tiers: list[dict]) -> str:
    import plotly.graph_objects as go

    done = [t for t in tiers if t["status"] == "completed"]
    if len(done) < 2:
        return ""
    x = [t["concurrency"] for t in done]
    fig = go.Figure()
    fig.add_scatter(x=x, y=[t.get("tokens_per_sec") for t in done],
                    name="output tok/s", mode="lines+markers")
    fig.add_scatter(x=x, y=[t.get("rps") for t in done],
                    name="RPS", mode="lines+markers", yaxis="y2")
    fig.add_scatter(x=x, y=[t.get("p95_ms") for t in done],
                    name="p95 时延(ms)", mode="lines+markers", yaxis="y3")
    fig.update_layout(
        template="plotly_white", height=340, margin=dict(l=50, r=60, t=30, b=45),
        xaxis=dict(title="并发", type="log"),
        yaxis=dict(title="tok/s"),
        yaxis2=dict(title="RPS", overlaying="y", side="right", showgrid=False),
        yaxis3=dict(title="p95(ms)", overlaying="y", side="right", position=0.97, showgrid=False),
        legend=dict(orientation="h", y=1.12),
    )
    return _fig_html(fig, True)


def render_sweep_report(
    run: Any,
    *,
    project_identifier: str,
    scenario_name: str,
    scenario_identifier: str,
) -> str | None:
    """渲染 sweep 汇总报告并落盘;返回相对 workspace 的路径(失败返回 None,不抛)。"""
    tier_results = ((run.metrics or {}).get("sweep_tiers")) or []
    tiers = [
        {
            "concurrency": t["concurrency"],
            "identifier": run.identifier,
            "status": t["status"],
            "metrics": t.get("metrics"),
        }
        for t in tier_results
    ]
    for t, raw in zip(tiers, tier_results):
        if raw.get("error"):
            t["error"] = raw["error"]
    _th = (getattr(run, "config", None) or {}).get("thresholds") or {}
    # 扫荡类场景通常没配阈值, 体验拐点默认按驻点基因组红线 TTFT 1035ms 判(非时序场景 ttft_avg 为空, 不受影响)
    analysis = perf_sweep.analyze_tiers(tiers, ttft_ms_max=_th.get("ttft_ms_max") or 1035)
    # 档位表需要请求总数列,从档位 metrics 补
    req_by_conc = {
        t["concurrency"]: (t.get("metrics") or {}).get("total_requests")
        for t in tier_results
    }
    for row in analysis["tiers"]:
        row["total_requests"] = req_by_conc.get(row["concurrency"])

    status_label, status_color = _STATUS_LABELS.get(run.status, (run.status, "#6b7280"))
    banner = ""
    if run.status == "error":
        banner = f'<div class="banner err">✗ 执行错误:{run.error_message or "-"}</div>'
    elif run.status == "cancelled":
        banner = f'<div class="banner cancel">⊘ 扫荡已取消(保留已完成档位数据)</div>'

    html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>{scenario_name} · {run.identifier} 扫荡汇总报告</title>
<style>
 body{{font-family:system-ui,Segoe UI,Microsoft YaHei,sans-serif;max-width:1080px;margin:24px auto;padding:0 20px;color:#1f2937}}
 h1{{font-size:22px}} .meta{{color:#6b7280;font-size:13px;margin:6px 0 18px}}
 .banner{{border-radius:8px;padding:12px 16px;margin:14px 0;font-size:15px}}
 .banner.ok{{background:#dcfce7;color:#166534}} .banner.err{{background:#fee2e2;color:#991b1b}}
 .banner.cancel{{background:#f3f4f6;color:#4b5563}}
 .banner.knee{{background:#fff1f2;color:#9f1239}} .banner.nofind{{background:#fef3c7;color:#92400e}}
 .banner .sub{{font-size:13px;margin-top:4px;opacity:.85}}
 table{{border-collapse:collapse;width:100%;font-size:13px;margin:10px 0}}
 th,td{{border:1px solid #e5e7eb;padding:6px 8px;text-align:left}}
 th{{background:#f9fafb}} .mono{{font-family:ui-monospace,Consolas,monospace}}
 tr.knee td{{background:#fff1f2}} .hit{{color:#dc2626}} .ok{{color:#16a34a}} .err{{color:#d97706}}
 .badge{{display:inline-block;padding:2px 10px;border-radius:999px;background:{status_color};color:#fff;font-size:12px}}
 .rules{{font-size:12px;color:#6b7280;margin-top:6px}}
</style></head><body>
<h1>{scenario_name}</h1>
<div class="meta">{scenario_identifier} · {run.identifier} · {run.category} ·
 状态 <span class="badge">{status_label}</span> · 开始 {_fmt_dt(run.started_at)} · 结束 {_fmt_dt(run.finished_at)} · 耗时 {(run.duration_ms or 0)/1000:.1f}s
 · 档位 {len(analysis['tiers'])}/{run.metrics.get('tiers_planned')}</div>
{banner}
{_verdict_html(analysis)}
{_gpu_summary_html(run)}
{_chart_html(analysis['tiers'])}
<h2>档位明细</h2>
{_tiers_table(analysis)}
<div class="rules">拐点判据:{'; '.join(analysis['rules'])};基线 TTFT 默认取最低档。</div>
</body></html>"""

    out_file = report_file(project_identifier, run.identifier, run.category)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(html, encoding="utf-8")
    from deeptutor.testlab_backend.services.perf_domains import workspace_root_for_domain

    rel = out_file.relative_to(workspace_root_for_domain(run.category)).as_posix()
    logger.info("perf sweep %s 汇总报告已生成: %s (%.1f KB)", run.identifier, rel, len(html) / 1024)
    return rel
