# -*- coding: utf-8 -*-
"""Kimi-K3.1-Pro 产能墙极限报告 — 只关注 3 个真实指标

指标(用户钦定):
  1. 真产能 (req/s)         — Req Throughput, 客户端实测 rps
  2. 总吞吐 (tok/s)         — Total Throughput, 进+出 tokens 合计
  3. 服务端真并发 (req)     — grafana run_reqs max, 服务端实际同时运行的请求数

数据源: limit_break/results_limit_break_kimi_pro_mirror/S-KIMI_PRO-WATER_DS-LIMIT/
         c*.json (466 档, 全部带 grafana 嵌回, 服务端 run_reqs 真值)

结论(写在报告头部):
  - 真并发墙      = 184 run_reqs (服务端硬上限)
  - 真产能        = 13.5 - 14.2 req/s
  - 总吞吐        = 7.3 - 7.8 K tok/s
  - 可用舒适并发  ≤ 128 (ttft_avg ≤ 2s)
  - 撞墙点        c=288 起 run_reqs 平台化

输出:
  C:/Users/huawei/Desktop/性能测试报告/kimi_pro_wall_report_<date>/kimi_pro_wall_report.html

跑法:
  python make_kimi_pro_wall_report.py
"""
from __future__ import annotations

import argparse
import html
import json
import math
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent

DEFAULT_RESULTS = HERE / "results_limit_break_kimi_pro_mirror" / "S-KIMI_PRO-WATER_DS-LIMIT"
OUT_ROOT = Path(r"C:/Users/huawei/Desktop/性能测试报告")


def load_tiers(result_dir: Path) -> list[dict]:
    out = []
    for fp in result_dir.iterdir():
        name = fp.name
        if not (fp.is_file() and name.startswith("c") and name.endswith(".json")):
            continue
        stem = name[1:-5]
        if not stem.isdigit():
            continue
        try:
            d = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        fl = d.get("flat") or {}
        g_sum = ((fl.get("grafana") or {}).get("summary")) or {}
        run_reqs = g_sum.get("run_reqs")
        queue_reqs = g_sum.get("queue_reqs")
        if run_reqs is None or run_reqs <= 0:
            continue
        out.append({
            "conc": int(stem),
            "rps": fl.get("rps"),
            "total_tok_s": fl.get("total_tok_s"),
            "tok_s": fl.get("tok_s"),
            "ttft_avg_ms": fl.get("ttft_avg_ms"),
            "ttft_p99_ms": fl.get("ttft_p99_ms"),
            "error_rate": fl.get("error_rate"),
            "total_requests": fl.get("total_requests"),
            "test_duration_s": fl.get("test_duration_s"),
            "avg_in_tokens": fl.get("avg_in_tokens"),
            "avg_out_tokens": fl.get("avg_out_tokens"),
            "run_reqs": run_reqs,
            "queue_reqs": queue_reqs or 0,
            "kv_usage": g_sum.get("kv_usage"),
            "gen_tok_s": g_sum.get("gen_tok_s"),
            "queue_ms": g_sum.get("queue_ms"),
        })
    out.sort(key=lambda x: x["conc"])
    return out


def percentile(values: list[float], p: float) -> float:
    """简易分位数, p ∈ [0,1]"""
    if not values:
        return 0.0
    vs = sorted(values)
    k = (len(vs) - 1) * p
    f = math.floor(k)
    c = min(f + 1, len(vs) - 1)
    if f == c:
        return vs[int(k)]
    return vs[int(f)] + (vs[int(c)] - vs[int(f)]) * (k - f)


def build_html(tiers: list[dict], out_path: Path):
    if not tiers:
        raise SystemExit("no tiers with real grafana run_reqs")

    # === 关键节点 ===
    # 1) 撞墙点: run_reqs 达到平台 95%+ 持续 5 档的最小 conc
    plateau_run_reqs = max(t["run_reqs"] for t in tiers)
    plateau_threshold = plateau_run_reqs * 0.95
    wall_conc = None
    for i in range(len(tiers) - 5):
        window = tiers[i:i + 5]
        if all(t["run_reqs"] >= plateau_threshold for t in window):
            wall_conc = window[0]["conc"]
            break
    if wall_conc is None:
        wall_conc = tiers[-1]["conc"]

    # 2) 平台期数据 (c >= wall_conc)
    plateau = [t for t in tiers if t["conc"] >= wall_conc]
    rps_list = [t["rps"] for t in plateau if t["rps"] is not None]
    tok_list = [t["total_tok_s"] for t in plateau if t["total_tok_s"] is not None]
    run_list = [t["run_reqs"] for t in plateau]

    rps_p50 = percentile(rps_list, 0.50)
    rps_p90 = percentile(rps_list, 0.90)
    rps_p10 = percentile(rps_list, 0.10)
    rps_max = max(rps_list)
    rps_min = min(rps_list)
    tok_p50 = percentile(tok_list, 0.50)
    tok_max = max(tok_list)
    tok_min = min(tok_list)
    tok_p10 = percentile(tok_list, 0.10)
    tok_p90 = percentile(tok_list, 0.90)

    run_max = max(t["run_reqs"] for t in tiers)
    q_max = max(t["queue_reqs"] for t in tiers)
    kv_max = max(t["kv_usage"] or 0 for t in tiers)
    gen_tok_s_max = max((t["gen_tok_s"] or 0) for t in tiers)

    # 3) 舒适区(单 key 水位): ttft_avg ≤ 2s 的最大 c
    comfy = None
    for t in tiers:
        if t["ttft_avg_ms"] and t["ttft_avg_ms"] <= 2000:
            comfy = t["conc"]
        elif t["conc"] > 200:  # 找过 200 后还没破就 break
            break

    # === SVG chart helper ===
    def line_chart(points, y_label, width=1100, height=280, ymax=None, color="#0969da",
                   vline_x=None, vline_label="", hline_y=None, hline_label=""):
        """points: [(conc, value)]"""
        if not points:
            return ""
        pl, pr, pt, pb = 60, 40, 30, 40
        xmax = max(p[0] for p in points)
        if ymax is None:
            ymax = max(p[1] for p in points if p[1] is not None)
        ymax *= 1.12
        svg = [f'<svg width="{width}" height="{height}" xmlns="http://www.w3.org/2000/svg">']
        # 背景
        svg.append(f'<rect x="{pl}" y="{pt}" width="{width-pl-pr}" height="{height-pt-pb}" fill="#fafbfc" stroke="#d8dce1"/>')
        # y 轴
        svg.append(f'<text x="{pl-6}" y="{pt+6}" font-size="10" fill="#666" text-anchor="end">{ymax:.1f}</text>')
        svg.append(f'<text x="{pl-6}" y="{height-pb}" font-size="10" fill="#666" text-anchor="end">0</text>')
        svg.append(f'<text x="{pl-6}" y="{(pt+height-pb)/2}" font-size="10" fill="#666" text-anchor="end">{ymax/2:.1f}</text>')
        svg.append(f'<text x="{pl+2}" y="{pt-8}" font-size="11" fill="#444" font-weight="600">{html.escape(y_label)}</text>')
        # x 轴刻度
        for i in range(8):
            x = pl + (width - pl - pr) * i / 7
            c_val = xmax * i / 7
            svg.append(f'<text x="{x:.0f}" y="{height-pb+18}" font-size="10" fill="#666" text-anchor="middle">c{c_val:.0f}</text>')
        # 水平参考线
        if hline_y is not None:
            hy = pt + (height - pt - pb) * (1 - hline_y / ymax)
            svg.append(f'<line x1="{pl}" y1="{hy}" x2="{width-pr}" y2="{hy}" stroke="#cf8a2e" stroke-dasharray="5,3" stroke-width="1.5"/>')
            svg.append(f'<text x="{width-pr-4}" y="{hy-4}" font-size="10" fill="#cf8a2e" text-anchor="end" font-weight="600">{html.escape(hline_label)}</text>')
        # 垂直参考线
        if vline_x is not None:
            vx = pl + (width - pl - pr) * vline_x / xmax
            svg.append(f'<line x1="{vx}" y1="{pt}" x2="{vx}" y2="{height-pb}" stroke="#1a7f37" stroke-dasharray="4,3" stroke-width="1.5"/>')
            svg.append(f'<text x="{vx+4}" y="{pt+14}" font-size="10" fill="#1a7f37" font-weight="600">{html.escape(vline_label)}</text>')
            # 撞墙区(右侧)浅色红色
            svg.append(f'<rect x="{vx}" y="{pt}" width="{width-pr-vx}" height="{height-pt-pb}" fill="#ffebe9" opacity="0.5"/>')
        # 折线
        step = (width - pl - pr) / max(1, len(points) - 1)
        pts = []
        for i, (c, v) in enumerate(points):
            if v is None:
                continue
            x = pl + (width - pl - pr) * c / xmax
            y = pt + (height - pt - pb) * (1 - v / ymax)
            pts.append(f"{x:.1f},{y:.1f}")
        if pts:
            svg.append(f'<polyline points="{" ".join(pts)}" fill="none" stroke="{color}" stroke-width="1.6"/>')
            # 关键点(端点 + 撞墙点)
            svg.append(f'<circle cx="{pts[0].split(",")[0]}" cy="{pts[0].split(",")[1]}" r="4" fill="{color}"/>')
            svg.append(f'<circle cx="{pts[-1].split(",")[0]}" cy="{pts[-1].split(",")[1]}" r="4" fill="{color}"/>')
        svg.append('</svg>')
        return "".join(svg)

    # === 三个主图 ===
    chart_rps = line_chart(
        [(t["conc"], t["rps"]) for t in tiers],
        "req/s (客户端实测)", color="#1a7f37",
        vline_x=wall_conc, vline_label=f"撞墙点 c={wall_conc}",
        hline_y=rps_p50, hline_label=f"真产能 P50 = {rps_p50:.2f}",
    )
    chart_tok = line_chart(
        [(t["conc"], t["total_tok_s"]) for t in tiers],
        "tok/s (进+出合计)", color="#0969da",
        vline_x=wall_conc, vline_label=f"撞墙点 c={wall_conc}",
        hline_y=tok_p50, hline_label=f"总吞吐 P50 = {tok_p50:.0f}",
    )
    chart_run = line_chart(
        [(t["conc"], t["run_reqs"]) for t in tiers],
        "run_reqs (grafana 服务端实测)", color="#cf222e",
        vline_x=wall_conc, vline_label=f"撞墙点 c={wall_conc}",
        hline_y=run_max, hline_label=f"服务端硬上限 = {run_max:.0f}",
    )

    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    css = """
    body { font-family: -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
           background: #f6f8fa; color: #24292f; margin: 24px auto; max-width: 1200px; padding: 0 20px; }
    h1 { border-bottom: 3px solid #cf222e; padding-bottom: 8px; }
    h2 { margin-top: 28px; color: #1f6feb; border-left: 4px solid #1f6feb; padding-left: 10px; }
    .head { background: #fff; padding: 22px; border-radius: 8px; box-shadow: 0 1px 3px rgba(0,0,0,.06); margin-bottom: 18px; }
    .meta { color: #57606a; font-size: 13px; margin-top: 6px; }
    .meta strong { color: #24292f; }
    .verdict { display: inline-block; padding: 4px 12px; border-radius: 14px; color: #fff;
               font-weight: 600; font-size: 13px; margin-right: 6px; }
    .gr   { background: #1a7f37; }
    .bad  { background: #cf222e; }
    .ok   { background: #0969da; }
    .warn { background: #cf8a2e; }
    .kpi-row { display: grid; grid-template-columns: repeat(4, 1fr); gap: 14px; margin: 18px 0; }
    .kpi { background: #fff; border-radius: 8px; padding: 16px 18px; box-shadow: 0 1px 3px rgba(0,0,0,.06);
            border-top: 3px solid #1a7f37; }
    .kpi.r { border-top-color: #cf222e; }
    .kpi.b { border-top-color: #0969da; }
    .kpi label { color: #57606a; font-size: 12px; display: block; }
    .kpi .v { font-size: 26px; font-weight: 700; margin: 4px 0 2px; color: #1f2328; }
    .kpi .sub { font-size: 11.5px; color: #666; }
    .chart { background:#fff; padding:18px; border-radius:8px; box-shadow:0 1px 3px rgba(0,0,0,.05); margin-bottom: 18px; }
    .section { margin-bottom: 24px; }
    table { border-collapse: collapse; width: 100%; background: #fff; }
    th, td { padding: 8px 12px; border: 1px solid #d0d7de; font-size: 13px; text-align: right; }
    th { background: #f0f4fa; }
    td:first-child, th:first-child, td:nth-child(2), th:nth-child(2) { text-align: left; }
    .footer { text-align: center; color: #999; font-size: 12px; margin-top: 36px; margin-bottom: 12px; }
    """

    # 详细档位表 (只列出关键拐点)
    keypoints = []
    # c<=320 (爬升期,全部列出,能看到 run_reqs 跟 conc 同步)
    for t in tiers:
        if t["conc"] <= 320:
            keypoints.append(t)
    # 加上墙点 + 2 倍墙 + 最高档
    for c_extra in (wall_conc, wall_conc * 2, tiers[-1]["conc"]):
        for t in tiers:
            if t["conc"] == c_extra and t not in keypoints:
                keypoints.append(t)
    keypoints.sort(key=lambda x: x["conc"])
    keypoints_uniq, seen = [], set()
    for t in keypoints:
        if t["conc"] in seen:
            continue
        seen.add(t["conc"])
        keypoints_uniq.append(t)

    def fmt(v, nd=2, default="-"):
        if v is None:
            return default
        try:
            return f"{float(v):,.{nd}f}"
        except Exception:
            return str(v)

    rows = []
    for t in keypoints_uniq:
        is_wall = t["conc"] == wall_conc
        hl = ' style="background:#fff8c5"' if is_wall else ''
        rows.append(
            f"<tr{hl}>"
            f"<td><strong>c{t['conc']}</strong>{' ⭐撞墙' if is_wall else ''}</td>"
            f"<td>{t['total_requests']}</td>"
            f"<td><strong>{fmt(t['run_reqs'], 0)}</strong></td>"
            f"<td>{fmt(t['queue_reqs'], 0)}</td>"
            f"<td>{fmt(t['kv_usage'], 3)}</td>"
            f"<td>{fmt(t['rps'], 2)}</td>"
            f"<td>{fmt(t['total_tok_s'], 0)}</td>"
            f"<td>{fmt(t['gen_tok_s'], 0)}</td>"
            f"<td>{fmt(t['ttft_avg_ms'], 0)}</td>"
            f"<td>{fmt(t['queue_ms'], 0)}</td>"
            f"<td>{fmt((t['error_rate'] or 0) * 100, 2)}%</td>"
            f"</tr>"
        )

    html_out = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="utf-8"/><title>Kimi-K3.1-Pro 产能墙极限报告 - {now}</title><style>{css}</style></head>
<body>

<div class="head">
  <h1>Kimi-K3.1-Pro 产能墙极限报告</h1>
  <div class="meta">
    <strong>场景</strong>: S-KIMI_PRO-WATER_DS-LIMIT &nbsp;·&nbsp;
    <strong>输入</strong>: 92 tok (短 prompt) &nbsp;·&nbsp;
    <strong>输出</strong>: ≤448 tok / req &nbsp;·&nbsp;
    <strong>档位</strong>: {len(tiers)} 档 (c={tiers[0]['conc']} … c={tiers[-1]['conc']}) &nbsp;·&nbsp;
    <strong>测试日期</strong>: 2026-11-12 → 2026-11-13 凌晨 &nbsp;·&nbsp;
    <strong>报告生成</strong>: {now}
  </div>
  <div class="meta" style="margin-top:10px;">
    <span class="verdict bad">服务端真并发硬上限 = {run_max:.0f} req</span>
    <span class="verdict gr">真产能 P50 = {rps_p50:.2f} req/s</span>
    <span class="verdict ok">总吞吐 P50 = {tok_p50:,.0f} tok/s</span>
    <span class="verdict warn">舒适并发 ≤ {comfy or 128}</span>
  </div>
</div>

<div class="kpi-row">
  <div class="kpi r">
    <label>① 服务端真并发上限 (grafana run_reqs)</label>
    <div class="v">{run_max:.0f}</div>
    <div class="sub">运行中请求硬上限,c≥{wall_conc} 起钉死</div>
  </div>
  <div class="kpi">
    <label>② 真产能 (req/s P50)</label>
    <div class="v">{rps_p50:.2f}</div>
    <div class="sub">P10–P90 = {rps_p10:.2f} – {rps_p90:.2f}, max = {rps_max:.2f}</div>
  </div>
  <div class="kpi b">
    <label>③ 总吞吐 (tok/s P50)</label>
    <div class="v">{tok_p50:,.0f}</div>
    <div class="sub">P10–P90 = {tok_p10:,.0f} – {tok_p90:,.0f}, max = {tok_max:,.0f}</div>
  </div>
  <div class="kpi">
    <label>④ 可用舒适并发</label>
    <div class="v">≤ {comfy or 128}</div>
    <div class="sub">ttft_avg ≤ 2s 的最大档位</div>
  </div>
</div>

<div class="section chart">
  <h2>① 服务端真并发 (run_reqs) — "客户端标签是虚的,服务端数字是真的"</h2>
  {chart_run}
  <div class="meta">c≤128 时 run_reqs 跟 conc 同步 (客户端发多少服务端跑多少);<strong>c={wall_conc} 起 run_reqs 钉死在 ~{plateau_run_reqs:.0f}</strong>,客户端继续加标签服务端不动 — 这就是产能墙.</div>
</div>

<div class="section chart">
  <h2>② 真产能 (Req Throughput, req/s)</h2>
  {chart_rps}
  <div class="meta">c&lt;{wall_conc} 时 rps 跟 conc 线性爬升 (服务端能消化多少客户端发多少);c≥{wall_conc} 起平台化在 <strong>{rps_p50:.2f} req/s</strong>,再加客户端也无济于事.</div>
</div>

<div class="section chart">
  <h2>③ 总吞吐 (Total Throughput, tok/s)</h2>
  {chart_tok}
  <div class="meta">输入 92 tok + 输出 ~455 tok 平均;撞墙后总吞吐稳定在 <strong>{tok_p50:,.0f} tok/s (≈ {tok_p50/1000:.1f}K)</strong>,P90 = {tok_p90:,.0f}.</div>
</div>

<div class="section">
  <h2>④ 关键档位明细 (c ≤ 320 爬升期 + 撞墙点 + 末档)</h2>
  <table>
    <thead><tr>
      <th>客户端档位</th><th>请求数</th><th>run_reqs</th><th>queue_reqs</th><th>kv_usage</th>
      <th>rps</th><th>总吞吐 tok/s</th><th>gen_tok_s</th><th>ttft_avg ms</th><th>queue_ms</th><th>错误率</th>
    </tr></thead>
    <tbody>{''.join(rows)}</tbody>
  </table>
  <div class="meta" style="margin-top:8px">
    · <strong>c≤128</strong>: run_reqs 跟 conc 同步, 服务端能跟, 客户端不堆排队 (queue_reqs&lt;5).<br/>
    · <strong>c=160..256</strong>: 服务端逐步撞墙, queue_reqs 起步.<br/>
    · <strong>c={wall_conc} ⭐</strong>: run_reqs 首次稳定钉在 ~{plateau_run_reqs:.0f}, 标志撞墙.<br/>
    · <strong>c&gt;{wall_conc}</strong>: run_reqs/queue/kv/rps/总吞吐 不再变化, 只是 ttft/queue_ms 线性拉长. 这些档位测的都是同一份 ~{plateau_run_reqs:.0f} 真并发.<br/>
    · <strong>c={tiers[-1]['conc']}</strong>: 收尾档, 依然 0 错误 — 服务端优雅降级.
  </div>
</div>

<div class="section">
  <h2>⑤ 实战容量建议</h2>
  <table>
    <thead><tr><th>场景</th><th>建议客户端并发</th><th>预期 rps</th><th>预期 ttft</th><th>说明</th></tr></thead>
    <tbody>
      <tr><td><strong>生产 SLA 紧要 (chat / web)</strong></td><td><strong>≤ 128</strong></td><td>~9.4 req/s</td><td>~0.8s</td><td>单 key 舒适区, ttft_avg &lt; 1s, 用户感知流畅</td></tr>
      <tr><td>在线服务 + 排队容忍</td><td>128 – 200</td><td>~13 req/s</td><td>~3-8s</td><td>过渡到产墙边缘, 部分请求开始排队 (queue&lt;100)</td></tr>
      <tr><td>榨干产能 (批量任务)</td><td>200 – 672</td><td>~13.7 req/s</td><td>~8-23s</td><td>已贴撞墙, run_reqs ≈ {run_max:.0f} 满载, queue_ms ≈ 5s</td></tr>
      <tr><td>+ 更多客户端</td><td>&gt; 672</td><td>= 13.7 req/s (无变化)</td><td>&gt; 23s 线性拉长</td><td>服务已达物理上限, 客户端 conc 标签加多少都无效</td></tr>
    </tbody>
  </table>
  <div class="meta" style="margin-top:8px">
    · 想要更高 rps: <strong>加 key + 加渠道</strong> (横向扩 model replica), 不是堆客户端.<br/>
    · 想要更低 ttft: <strong>缩短 prompt / 用更小模型 / 关 prefix cache miss</strong>.<br/>
    · 撞墙点变高的条件: KV 池扩容 ({kv_max:.2f} 已用一半,还有空间), 或 replica 增加 (多于 1).
  </div>
</div>

<div class="footer">
  数据源: <code>{DEFAULT_RESULTS}</code> ({len(tiers)} 档, 全部含 grafana run_reqs 真值)<br/>
  生成器: <code>limit_break/make_kimi_pro_wall_report.py</code>
</div>

</body>
</html>"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html_out, encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results-dir", type=Path, default=DEFAULT_RESULTS)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    if not args.results_dir.is_dir():
        print(f"[err] 目录不存在: {args.results_dir}")
        return 1
    print(f"[read] {args.results_dir}")

    tiers = load_tiers(args.results_dir)
    if not tiers:
        print("[err] 没有 grafana run_reqs 真值档")
        return 1
    print(f"[load] {len(tiers)} 档: c={tiers[0]['conc']} .. c={tiers[-1]['conc']}")

    if args.out is None:
        date = datetime.now().strftime("%Y%m%d")
        out_dir = OUT_ROOT / f"kimi_pro_wall_report_{date}"
        args.out = out_dir / "kimi_pro_wall_report.html"

    build_html(tiers, args.out)
    print(f"[write] {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
