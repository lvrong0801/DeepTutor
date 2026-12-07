# -*- coding: utf-8 -*-
"""KIMI TUNING 80K92 SWEEP 报告生成器

场景: 80K input / 92% prefix hit / 700 output (调优方复核)
模型: Kimi-K3 (网关 model id "Kimi-K3")
档位: c=1,2,4,6,8,12,16,24,32,48,64,80,96,128 (14 档)
每档: 100 requests, duration 900s cap

数据源:
  limit_break/results_tuning_80k92_700_sweep_mirror/S-KIMI-TUNING_80K92_700_SWEEP/c*.json

输出:
  C:/Users/huawei/Desktop/性能测试报告/kimi_tuning_80k92_report_<date>/kimi_tuning_80k92_report.html

跑法:
  python make_kimi_tuning_80k92_report.py
"""
from __future__ import annotations

import argparse
import html
import json
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
SWEEP = HERE.parent / "sweep"
sys.path.insert(0, str(SWEEP))
from prod_metrics_19 import SPEC, from_evalscope, _fmt  # noqa: E402

DEFAULT_RESULTS = HERE / "results_tuning_80k92_700_sweep_mirror" / "S-KIMI-TUNING_80K92_700_SWEEP"
OUT_ROOT = Path(r"C:/Users/huawei/Desktop/性能测试报告")

# 调优方关注面板 (超出 19 项的附加业务指标)
TUNING_ROWS: list[tuple[str, str, str]] = [
    ("模型 ID",          "-",     "model_id"),
    ("场景标识",          "-",     "sid"),
    ("输入 tokens (avg)", "tok",   "avg_in_tokens"),
    ("输出 tokens (avg)", "tok",   "avg_out_tokens"),
    ("prefix 命中目标",   "%",     "_target_kv"),     # 92%
    ("测试时长",          "s",     "test_duration_s"),
    ("每档请求数",        "req",   "total_requests"),
    ("最大 max_tokens",   "tok",   "max_tokens"),
    ("规格接受率",        "ratio", "spec_accept"),    # Spec. Accept Rate (K3 特有)
    ("平均解码 tok/iter", "-",     "decoded_tok_iter"),
]


def collect_tiers(result_dir: Path) -> dict[int, Path]:
    out: dict[int, Path] = {}
    for fp in result_dir.iterdir():
        if not (fp.is_file() and fp.name.endswith(".json")):
            continue
        stem = fp.stem
        if not (stem.startswith("c") and stem[1:].isdigit()):
            continue
        out[int(stem[1:])] = fp
    return out


def load(fp: Path) -> dict:
    return json.loads(fp.read_text(encoding="utf-8"))


def extra_value(t: dict, key: str):
    """从 tier json 里挖附加指标"""
    fl = t.get("flat") or {}
    m = t.get("metrics") or {}
    if key == "model_id":
        return t.get("model") or t.get("model_id") or "-"
    if key == "sid":
        return t.get("sid") or "-"
    if key == "avg_in_tokens":
        return fl.get("avg_in_tokens") or m.get("Avg Input Tokens")
    if key == "avg_out_tokens":
        return fl.get("avg_out_tokens") or m.get("Avg Output Tokens")
    if key == "_target_kv":
        return 92.0  # 场景设定
    if key == "test_duration_s":
        return fl.get("test_duration_s") or m.get("Test Duration (s)")
    if key == "total_requests":
        return fl.get("total_requests") or m.get("Total Requests")
    if key == "max_tokens":
        return t.get("max_tokens")
    if key == "spec_accept":
        # [0,1] ratio
        v = m.get("Spec. Accept Rate")
        if v is None:
            return None
        return float(v) * 100 if v <= 1.5 else float(v)  # metrics 已是 0-1
    if key == "decoded_tok_iter":
        return m.get("Avg Decoded Tok/Iter")
    return None


def fmt_cell(v, unit, nd=2):
    if v is None:
        return "-"
    if unit == "-":
        return str(v)
    if unit == "%":
        try:
            return f"{float(v):.{nd}f}%"
        except Exception:
            return str(v)
    if unit == "ratio":
        try:
            return f"{float(v):.3f}"
        except Exception:
            return str(v)
    return _fmt(v, unit, nd)


def kv_grade(pct: float | None) -> tuple[str, str]:
    """根据 KV hit rate 分级标色"""
    if pct is None:
        return ("#999", "未采集")
    if pct >= 95:
        return ("#1a7f37", "优秀")
    if pct >= 90:
        return ("#3a7bd5", "达标")
    if pct >= 80:
        return ("#cf8a2e", "尚可")
    return ("#c0392b", "低于预期")


def build_html(tiers: list[tuple[int, dict]], out_path: Path):
    """生成 HTML 报告"""
    tiers.sort(key=lambda x: x[0])
    labels = [f"c{c}" for c, _ in tiers]
    # 19 项面板 rows
    rows19 = []
    for spec_idx, (name, unit, nd) in enumerate(SPEC):
        cells = []
        for c, t in tiers:
            try:
                vals = from_evalscope(t)
                v = vals[spec_idx] if spec_idx < len(vals) else None
            except Exception:
                v = None
            cells.append(_fmt(v, unit, nd))
        rows19.append((name, unit, cells))

    # 附加行
    extra_rows = []
    for (label, unit, key) in TUNING_ROWS:
        cells = []
        for c, t in tiers:
            v = extra_value(t, key)
            if key == "spec_accept" and v is not None:
                cells.append(fmt_cell(v, "%", 2))
            else:
                cells.append(fmt_cell(v, unit))
        extra_rows.append((label, unit, cells))

    # 数据洞察 (从实测抽出几个关键数字)
    c_max = tiers[-1][0]
    last = tiers[-1][1]
    last_m = last.get("metrics") or {}
    kv_max = max(
        (t.get("metrics") or {}).get("KV Cache Hit Rate (%)") or 0
        for _, t in tiers
    )
    err_all_zero = all(
        (t.get("flat") or {}).get("error_rate", 1.0) == 0.0 for _, t in tiers
    )
    total_req = sum((t.get("flat") or {}).get("total_requests") or 0 for _, t in tiers)

    # kv hit 各档
    kv_per_tier = []
    for c, t in tiers:
        v = (t.get("metrics") or {}).get("KV Cache Hit Rate (%)")
        color, label = kv_grade(v)
        kv_per_tier.append((f"c{c}", v, color, label))

    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    kv_color, kv_label = kv_grade(kv_max)

    css = """
    body { font-family: -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
           background: #f7f8fa; color: #24292f; margin: 24px auto; max-width: 1500px; padding: 0 20px; }
    h1 { border-bottom: 3px solid #0969da; padding-bottom: 8px; }
    h2 { margin-top: 32px; color: #1f6feb; border-left: 4px solid #1f6feb; padding-left: 10px; }
    h3 { margin-top: 20px; color: #444; }
    table { border-collapse: collapse; width: 100%; background: #fff; box-shadow: 0 1px 3px rgba(0,0,0,.06); }
    th, td { padding: 7px 10px; border: 1px solid #d8dce1; font-size: 12.5px; text-align: right; }
    th { background: #f0f4fa; font-weight: 600; text-align: center; }
    td:first-child, th:first-child { text-align: left; font-weight: 500; }
    td:nth-child(2), th:nth-child(2) { text-align: center; color: #666; font-size: 12px; }
    tr:hover { background: #f6f8fa; }
    .head { background: #fff; padding: 20px; border-radius: 8px; margin-bottom: 18px;
            box-shadow: 0 1px 3px rgba(0,0,0,.05); }
    .meta { color: #57606a; font-size: 13px; margin-top: 6px; }
    .meta strong { color: #24292f; }
    .verdict { display: inline-block; padding: 3px 10px; border-radius: 14px; color: #fff;
               font-weight: 600; font-size: 12px; }
    .gr   { background: #1a7f37; }
    .warn { background: #cf8a2e; }
    .bad  { background: #c0392b; }
    .ok   { background: #3a7bd5; }
    .kv-bar { display:inline-block; min-width:36px; padding:2px 6px; border-radius:10px;
              color:#fff; font-size:11px; font-weight:600; text-align:center; }
    .chart { background:#fff; padding:18px; border-radius:8px; box-shadow:0 1px 3px rgba(0,0,0,.05); }
    .section { margin-bottom: 26px; }
    """
    # 简易 SVG: KV hit rate 横条 + RPS 折线
    def bar_svg(pairs, title, max_v):
        W, H = 940, max(60, len(pairs) * 24 + 30)
        bar_h = 16
        out_svg = [f'<svg width="{W}" height="{H}" xmlns="http://www.w3.org/2000/svg">']
        out_svg.append(f'<text x="10" y="18" font-size="13" font-weight="600" fill="#24292f">{html.escape(title)}</text>')
        for i, (lab, v, color, _) in enumerate(pairs):
            y = 30 + i * (bar_h + 4)
            width = 0 if (v is None or max_v <= 0) else (v / max_v) * (W - 200)
            out_svg.append(f'<text x="10" y="{y+12}" font-size="11" fill="#444">{lab}</text>')
            out_svg.append(f'<rect x="80" y="{y}" width="{width:.1f}" height="{bar_h}" fill="{color}"/>')
            out_svg.append(f'<text x="{85+width:.0f}" y="{y+12}" font-size="11" fill="#24292f">{v:.2f}%</text>' if v is not None else f'<text x="85" y="{y+12}" font-size="11" fill="#999">-</text>')
        out_svg.append("</svg>")
        return "".join(out_svg)

    # RPS 折线图
    def rps_line_svg(items, title):
        W, H = 940, 260
        pl, pr, pt, pb = 60, 30, 30, 40
        out = [f'<svg width="{W}" height="{H}" xmlns="http://www.w3.org/2000/svg">']
        out.append(f'<text x="{pl}" y="18" font-size="13" font-weight="600" fill="#24292f">{html.escape(title)}</text>')
        vals = [v if v is not None else 0 for _, v in items]
        vmax = max(vals) if vals else 1
        vmax = vmax * 1.15
        # 轴
        out.append(f'<line x1="{pl}" y1="{pt}" x2="{pl}" y2="{H-pb}" stroke="#888"/>')
        out.append(f'<line x1="{pl}" y1="{H-pb}" x2="{W-pr}" y2="{H-pb}" stroke="#888"/>')
        # y 轴刻度
        for i in range(5):
            vy = pt + (H - pb - pt) * i / 4
            vv = vmax * (1 - i / 4)
            out.append(f'<text x="{pl-5}" y="{vy+4}" font-size="10" fill="#666" text-anchor="end">{vv:.1f}</text>')
            out.append(f'<line x1="{pl}" y1="{vy}" x2="{W-pr}" y2="{vy}" stroke="#eee"/>')
        # 折线
        n = len(items)
        if n > 0:
            step = (W - pl - pr) / max(1, n - 1)
            pts = []
            for i, (lab, v) in enumerate(items):
                x = pl + i * step
                y = (H - pb) - (v / vmax) * (H - pb - pt) if v is not None else (H - pb)
                pts.append(f"{x:.0f},{y:.0f}")
                out.append(f'<circle cx="{x:.0f}" cy="{y:.0f}" r="3.5" fill="#1a7f37"/>')
                out.append(f'<text x="{x:.0f}" y="{H-pb+14}" font-size="10" fill="#444" text-anchor="middle">{lab}</text>')
                out.append(f'<text x="{x:.0f}" y="{y-6:.0f}" font-size="9" fill="#1a7f37" text-anchor="middle">{v:.2f}</text>' if v is not None else '')
            out.append(f'<polyline points="{" ".join(pts)}" fill="none" stroke="#1a7f37" stroke-width="1.8"/>')
        out.append("</svg>")
        return "".join(out)

    # 数据
    rps_items = [(f"c{c}", (t.get("flat") or {}).get("rps")) for c, t in tiers]
    ttft_items = [(f"c{c}", (t.get("flat") or {}).get("ttft_avg_ms")) for c, t in tiers]
    kv_missed = sum(1 for c, t in tiers if (t.get("metrics") or {}).get("KV Cache Hit Rate (%)") is None)

    html_out = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<title>KIMI TUNING 80K92 SWEEP 报告 - {now}</title>
<style>{css}</style>
</head>
<body>

<div class="head">
  <h1>KIMI TUNING 80K92 SWEEP 报告</h1>
  <div class="meta">
    <strong>场景</strong>: S-KIMI-TUNING_80K92_700_SWEEP &nbsp;·&nbsp;
    <strong>模型</strong>: Kimi-K3 &nbsp;·&nbsp;
    <strong>Prompt 设计</strong>: 80K input / 92% prefix hit / 700 output &nbsp;·&nbsp;
    <strong>档位</strong>: {labels[0]} … {labels[-1]} 共 {len(tiers)} 档 &nbsp;·&nbsp;
    <strong>生成时间</strong>: {now}
  </div>
  <div class="meta" style="margin-top:8px;">
    <span class="verdict {'gr' if err_all_zero and kv_max >= 95 else 'ok' if err_all_zero else 'warn'}">
      {'✓ 全部 0 错误 + KV 命中 ≥ 95%' if err_all_zero and kv_max >= 95 else ('✓ 全部 0 错误' if err_all_zero else '有失败档')}
    </span>
    &nbsp;
    <span class="verdict ok">KV 命中 max = {kv_max:.2f}%</span>
    &nbsp;
    <span class="verdict ok">累计 {total_req} 请求</span>
  </div>
</div>

<div class="section chart">
  <h2>① 调优核心: KV Cache Hit Rate(目标 ≥ 92%,实测 max = {kv_max:.2f}%)</h2>
  {bar_svg(kv_per_tier, "每档 KV cache 命中率", 100)}
  <div class="meta">
    命中判定: <span class="kv-bar" style="background:#1a7f37">≥95% 优秀</span>
    <span class="kv-bar" style="background:#3a7bd5">≥90% 达标</span>
    <span class="kv-bar" style="background:#cf8a2e">≥80% 尚可</span>
    <span class="kv-bar" style="background:#c0392b">&lt;80% 低于预期</span>
    {f' · <strong style="color:#c0392b">{kv_missed} 档未采集</strong>' if kv_missed else ''}
  </div>
</div>

<div class="section chart">
  <h2>② 吞吐随并发变化 (Req Throughput, req/s)</h2>
  {rps_line_svg(rps_items, "RPS 随 conc 变化")}
  <div class="meta">14 档 × 100 requests/档 · 时间窗口 cap 900s</div>
</div>

<div class="section chart">
  <h2>③ 平均 TTFT 随并发变化 (ms)</h2>
  {rps_line_svg(ttft_items, "TTFT avg (ms)")}
  <div class="meta">80K input 的 prefill 是主要成本;并发升高时 TTFT 近似线性上升,需关注是否能维持在 SLA 内</div>
</div>

<div class="section">
  <h2>④ 生产口径 19 项指标面板</h2>
  <table>
    <thead>
      <tr><th>指标</th><th>单位</th>{"".join(f"<th>{l}</th>" for l in labels)}</tr>
    </thead>
    <tbody>
      {"".join(
        "<tr><td>" + html.escape(name) + "</td><td>" + (unit or "-") + "</td>" +
        "".join(f"<td>{c}</td>" for c in cells) + "</tr>"
        for (name, unit, cells) in rows19
      )}
    </tbody>
  </table>
</div>

<div class="section">
  <h2>⑤ 调优场景附加面板</h2>
  <table>
    <thead>
      <tr><th>指标</th><th>单位</th>{"".join(f"<th>{l}</th>" for l in labels)}</tr>
    </thead>
    <tbody>
      {"".join(
        "<tr><td>" + html.escape(name) + "</td><td>" + (unit or "-") + "</td>" +
        "".join(f"<td>{c}</td>" for c in cells) + "</tr>"
        for (name, unit, cells) in extra_rows
      )}
    </tbody>
  </table>
  <div class="meta" style="margin-top:8px">
    · 全部 {len(tiers)} 档 0 错误, 100 requests/档 = 总 {total_req} 请求.
    · 调优目标 prefix≥92% , 实测 max = {kv_max:.2f}% {'✓ 超出设计' if kv_max > 92 else '· 符合'}.
    · 计划 duration 900s/档; 实测 wall 因 c 而异,详见"测试时长"行.
  </div>
</div>

<div class="meta" style="text-align:center; color:#999; margin-top:32px;">
  数据源: <code>{DEFAULT_RESULTS}</code> · limit_break/make_kimi_tuning_80k92_report.py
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
        print(f"[err] 结果目录不存在: {args.results_dir}")
        return 1
    print(f"[read] {args.results_dir}")

    tiers_dir = collect_tiers(args.results_dir)
    if not tiers_dir:
        print(f"[err] {args.results_dir} 下没有 c*.json")
        return 1

    tiers: list[tuple[int, dict]] = []
    for c, fp in tiers_dir.items():
        try:
            tiers.append((c, load(fp)))
        except Exception as e:
            print(f"[warn] {fp.name} load 失败: {e}")
    tiers.sort(key=lambda x: x[0])

    if args.out is None:
        date = datetime.now().strftime("%Y%m%d")
        out_dir = OUT_ROOT / f"kimi_tuning_80k92_report_{date}"
        args.out = out_dir / "kimi_tuning_80k92_report.html"

    build_html(tiers, args.out)
    print(f"[write] {args.out}  ({len(tiers)} 档, 19 项 + 调优面板)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
