"""Kimi-K3.1-Pro 首测极限压测报告生成器 (19 项指标 + Grafana 服务端面板)

输入: limit_break/results_limit_break_kimi_pro_mirror/  (grafana watcher 嵌好 grafana 的镜像)
      备选 limit_break/results_limit_break_kimi_pro/    (pull 回链的正式归档)
      任选其一通过 --results-dir 覆盖, 默认会按 mirror > 归档的优先级自己挑
输出: C:/Users/huawei/Desktop/性能测试报告/kimi_pro_limit_break_report_<date>/kimi_pro_limit_break_report.html

表格布局 (与既有 water_report_KIMI.html 同规格):
  行 = 指标, 列 = 并发档 c1 c2 c4 ...
  上半 = 19 项客户端实测 + 4 项附加, 分 DS / AGENT 两块
  下半 = Grafana 服务端 11 项面板, 同样分 DS / AGENT 两块
    (修复了 Ref-KIMI 报告只有客户端指标、看不到服务端排队/KV/吞吐的问题)
另外显式区分"撞配额顶"与"撞模型产能墙": 服务端面板 gen_tok_s 饱和 + queue_reqs 高位
而 error_rate 主要是新-api 返回的 model quota 502 时, 说明是配额不够, 不是模型到顶。

跑法:
  python make_kimi_pro_report.py
  python make_kimi_pro_report.py --results-dir <path> --out <path>
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SWEEP = HERE.parent / "sweep"
sys.path.insert(0, str(SWEEP))
from prod_metrics_19 import SPEC, from_evalscope, from_agent, _fmt  # noqa: E402

MODEL_KEY = "KIMI_PRO"
MODEL_LABEL = "Kimi-K3.1-Pro"
SIDS = [("WATER_DS", "S-KIMI_PRO-WATER_DS-LIMIT"),
        ("WATER_AGENT", "S-KIMI_PRO-WATER_AGENT-LIMIT")]

# 服务端 grafana 面板: (key, 标题, 单位, 统计方式)
GRAFANA_ROWS: list[tuple[str, str, str]] = [
    ("run_reqs",   "并发运行请求 (max)",     "req"),
    ("queue_reqs", "队列排队请求 (max)",     "req"),
    ("kv_usage",   "KV 池使用率 (max)",      "ratio"),
    ("kv_pool",    "KV 池总量 (max)",        "tok"),
    ("gen_tok_s",  "服务端生成吞吐 (avg)",   "tok/s"),
    ("cache_hit",  "KV 缓存命中 (avg)",      "ratio"),
    ("ttft_ms",    "服务端 TTFT (avg)",      "ms"),
    ("queue_ms",   "服务端排队 (avg)",       "ms"),
    ("itl_ms",     "服务端 ITL (avg)",       "ms"),
    ("retract",    "回退请求 (max)",         "次"),
    ("paused",     "暂停请求 (max)",         "次"),
]

# 4 项附加 (与既有 per_model_report 同)
EXTRA_ROWS: list[tuple[str, str, str]] = [
    ("测试窗口",       "s",   "test_duration_s"),
    ("输入 tokens 平均", "tok", "avg_in_tokens"),
    ("输出 tokens 平均", "tok", "avg_out_tokens"),
    ("输出吞吐",       "tok/s", "tok_s"),
]


def collect_tiers(result_root: Path, sid: str) -> dict[int, Path]:
    """限严格 c{n}.json (非 agent_c{n}.json, 非 _ABORTED / state 等元数据)"""
    out: dict[int, Path] = {}
    d = result_root / sid
    if not d.is_dir():
        return out
    for fp in d.iterdir():
        name = fp.name
        if not (fp.is_file() and name.endswith(".json")):
            continue
        stem = fp.stem
        if not (stem.startswith("c") and stem[1:].isdigit()):
            continue
        out[int(stem[1:])] = fp
    return out


def load_tier(fp: Path) -> dict:
    return json.loads(fp.read_text(encoding="utf-8"))


def extract_19(js: dict, kind: str) -> list[Any]:
    """19 项, 按内容识别 extractor (与 make_per_model_reports.py 一致)"""
    fn = from_evalscope if (js.get("metrics") or js.get("percentiles")) else from_agent
    return fn(js)


def extract_grafana(js: dict) -> dict[str, Any]:
    g = (js.get("flat") or {}).get("grafana") or {}
    return g.get("summary") or {}


def color_for(name: str, v: Any) -> str:
    """错误率 / 平均 TTFT 两格着红/黄底, 与老报告一致"""
    if v is None:
        return ""
    if name == "错误率":
        try:
            fv = float(v)
        except (TypeError, ValueError):
            return ""
        if fv > 50:
            return ' class="bad"'
        if fv > 5:
            return ' class="warn"'
    if name == "平均 TTFT":
        try:
            fv = float(v)
        except (TypeError, ValueError):
            return ""
        if fv > 5000:
            return ' class="bad"'
        if fv > 2000:
            return ' class="warn"'
    return ""


def render_metric_table(title: str, cells: dict[int, dict], rows_19: list, extra_rows: list) -> str:
    """19 项 + 附加的一张表 (DS 或 AGENT 二选一). cells[conc] = tier_json_dict."""
    concs = sorted(cells.keys())
    if not concs:
        return f"<div class='section'>{title}: 无数据</div>"

    hdr = ['<tr><th style="text-align:left">指标</th><th style="text-align:left">单位</th>']
    for c in concs:
        hdr.append(f'<th class="conc">c{c}</th>')
    hdr.append("</tr>")

    body: list[str] = []
    for i, (name, unit, nd) in enumerate(rows_19):
        row = [f'<td class="metric">{name}</td>',
               f'<td class="unit">{unit or ""}</td>']
        for c in concs:
            vals = cells[c]["vals19"]
            v = vals[i] if i < len(vals) else None
            txt = _fmt(v, unit, nd)
            cls = color_for(name, v) if name in ("错误率", "平均 TTFT") else (' class="na"' if v is None else "")
            row.append(f"<td{cls}>{txt}</td>")
        body.append("<tr>" + "".join(row) + "</tr>")

    for label, unit, key in extra_rows:
        row = [f'<td class="metric">{label}</td>', f'<td class="unit">{unit}</td>']
        for c in concs:
            fl = cells[c]["flat"]
            v = fl.get(key)
            if v is None:
                row.append('<td class="na">—</td>')
            elif isinstance(v, float):
                row.append(f"<td>{v:,.2f}</td>")
            elif isinstance(v, int):
                row.append(f"<td>{v:,}</td>")
            else:
                row.append(f"<td>{v}</td>")
        body.append("<tr>" + "".join(row) + "</tr>")

    rng = f"c{concs[0]}" if len(concs) == 1 else f"c{concs[0]}..c{concs[-1]}"
    return (f'<div class="section">{title} · {len(concs)} 档 · {rng}</div>'
            f"<table><thead>{''.join(hdr)}</thead>"
            f"<tbody>{''.join(body)}</tbody></table>")


def render_grafana_table(title: str, cells: dict[int, dict]) -> str:
    concs = sorted(cells.keys())
    if not concs:
        return f"<div class='section'>{title}: 无数据</div>"

    hdr = ['<tr><th style="text-align:left">服务端指标 (Grafana/sglang)</th><th style="text-align:left">单位</th>']
    for c in concs:
        hdr.append(f'<th class="conc">c{c}</th>')
    hdr.append("</tr>")

    body: list[str] = []
    for key, label, unit in GRAFANA_ROWS:
        row = [f'<td class="metric">{label}</td>', f'<td class="unit">{unit}</td>']
        for c in concs:
            gsum = cells[c]["grafana"]
            v = gsum.get(key)
            if v is None:
                row.append('<td class="na">—</td>')
            elif isinstance(v, float):
                if unit == "%" or unit == "ratio":
                    row.append(f"<td>{v:.2f}</td>")
                elif v >= 10000:
                    row.append(f"<td>{v:,.0f}</td>")
                else:
                    row.append(f"<td>{v:,.2f}</td>")
            else:
                row.append(f"<td>{v}</td>")
        body.append("<tr>" + "".join(row) + "</tr>")

    rng = f"c{concs[0]}" if len(concs) == 1 else f"c{concs[0]}..c{concs[-1]}"
    return (f'<div class="section">{title} · Grafana sglang 面板 11 项 · {len(concs)} 档 · {rng}</div>'
            f"<table><thead>{''.join(hdr)}</thead>"
            f"<tbody>{''.join(body)}</tbody></table>")


HEAD = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8">
<title>{model} · limit_break 首测 19 项指标 + Grafana 面板</title>
<style>
  *{{box-sizing:border-box}}
  body{{font-family:"Microsoft YaHei","PingFang SC",sans-serif;margin:18px;font-size:12.5px;color:#1d1d1f;background:#fff}}
  h1{{font-size:19px;margin-bottom:4px;color:#185FA5}}
  h2{{font-size:15px;margin:18px 0 8px;color:#185FA5}}
  .sub{{font-size:12px;color:#6e6e73;margin-bottom:14px}}
  table{{border-collapse:collapse;table-layout:auto;font-size:11.5px;max-width:100%}}
  th,td{{border:.5px solid #d8d8d8;padding:4px 7px;text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}}
  th{{background:#E6F1FB;font-weight:600;color:#185FA5;position:sticky;top:0}}
  td.metric{{text-align:left;font-weight:600;background:#f8f8f8;position:sticky;left:0;z-index:1}}
  td.unit{{text-align:left;color:#888;font-size:10.5px;background:#f8f8f8;position:sticky;left:60px;z-index:1}}
  td.na{{color:#c7c7c7}}
  td.bad{{background:#f8d7da;color:#842029;font-weight:700}}
  td.warn{{background:#fff3cd;color:#856404;font-weight:600}}
  th.kind{{background:#fff3cd;color:#856404}}
  th.conc{{background:#d1e7dd;color:#0f5132}}
  .section{{margin:14px 0 4px;font-size:13px;font-weight:600;color:#444}}
  .note{{margin-top:14px;font-size:11.5px;color:#666;line-height:1.5;max-width:1200px}}
  .meta{{margin:10px 0 14px;padding:10px 12px;background:#f8f8f8;border-left:3px solid #185FA5;font-size:12px;line-height:1.6}}
  .meta code{{background:#fff;padding:1px 4px;border-radius:2px;font-size:11px}}
  code{{background:#f0f0f0;padding:1px 4px;border-radius:2px;font-size:11px}}
</style></head><body>
"""


def foot(design_note: str) -> str:
    return f"""
<div class="note">
<b>口径</b>: 19 项与生产监控面板一致 (总请求/成功/失败/错误率/吞吐/平均时延/P50/P95/P99/最小/最大/平均 TTFT/P95 TTFT/生成速率/生成 tokens/平均 TPOT/平均 ITL/总吞吐/KV 缓存命中);
<b>生成速率</b> = 平均输出 tokens ÷ 端到端平均时延; <b>总吞吐</b> = (输入+输出) ÷ 测试窗口.
数据源 <code>results_limit_break_kimi_pro/&#123;S-KIMI_PRO-WATER_DS-LIMIT,S-KIMI_PRO-WATER_AGENT-LIMIT&#125;/c*.json</code> — 只读取本次 Kimi-K3.1-Pro 首测的新档, 不与 DS/GLM/KIMI 老 v2 数据混用 (避免老报告"没换成数据"问题).<br>
<b>Grafana 面板 11 项</b> 来自 sglang 侧 Prometheus 指标 (model_name=<code>kimi-k3.1-pro</code>), 由本地 grafana_watcher_kimi_pro 按 t_start/t_end 窗补采嵌回;
判读要诀: <b>queue_reqs 持续 0 且 queue_ms 接近 0</b> = 网关未排队 (上游顶); <b>queue_reqs 饱和 + KV 池接近 100%</b> = sglang KV 换入换出顶; <b>run_reqs 持平 + gen_tok_s 持平</b> = 模型本体吞吐饱和, 即产能墙.<br>
�测验红线: <span class="bad" style="padding:1px 6px;border-radius:2px">红底</span>=错误率 &gt;50% 或平均 TTFT &gt;5s;
<span class="warn" style="padding:1px 6px;border-radius:2px">黄底</span>=错误率 5-50% 或平均 TTFT 2-5s.<br>
<b>设计</b>: {design_note}
</div>
</body></html>"""


def main() -> None:
    ap = argparse.ArgumentParser()
    today = __import__("datetime").date.today().strftime("%Y%m%d")
    default_out = Path(f"C:/Users/huawei/Desktop/性能测试报告/kimi_pro_limit_break_report_{today}/kimi_pro_limit_break_report.html")
    ap.add_argument("--out", type=Path, default=default_out)
    ap.add_argument("--results-dir", type=Path, default=None,
                    help="优先找 grafana 嵌好的 mirror, 找不到再回退正式归档")
    ap.add_argument("--design", type=str,
                    default="c1 起步翻倍至 c128, 之后 +32/档; stuck 判据 err>50%/ttft_p99>30s/rps 跌 30% 连续 2 档触发即停; ABORT 判据 err>80% 且 ttft_p99>60s 全局停. "
                    "低并发档 (c<=16) 窗口缩到 600s (单流基线性质, 3000 下限不达标为常态).")
    args = ap.parse_args()

    mirror = HERE / "results_limit_break_kimi_pro_mirror"
    archive = HERE / "results_limit_break_kimi_pro"

    if args.results_dir:
        candidates = [args.results_dir]
    else:
        candidates = [mirror, archive]

    results_root = None
    for c in candidates:
        if c.is_dir() and any(c.rglob("c*.json")):
            results_root = c
            break
    if results_root is None:
        print(f"[skip] 没找到任何 c*.json (已尝试 {[str(c) for c in candidates]})")
        return

    print(f"[read] {results_root}")

    # 收集两形态所有档
    cells_ds: dict[int, dict] = {}
    cells_ag: dict[int, dict] = {}
    for kind_tag, sid in SIDS:
        tiers = collect_tiers(results_root, sid)
        for conc, fp in tiers.items():
            js = load_tier(fp)
            entry = {
                "vals19": extract_19(js, kind_tag),
                "flat": js.get("flat") or {},
                "grafana": extract_grafana(js),
                "raw": js,
            }
            if kind_tag == "WATER_DS":
                cells_ds[conc] = entry
            else:
                cells_ag[conc] = entry

    if not cells_ds and not cells_ag:
        print(f"[skip] {results_root} 下未发现任何 c*.json")
        return

    n_ds, n_ag = len(cells_ds), len(cells_ag)

    # 顶部 meta 块
    def max_conc(cells): return max(cells.keys()) if cells else None
    def min_conc(cells): return min(cells.keys()) if cells else None

    meta_lines = [
        f"<b>模型</b>: {MODEL_LABEL} (网关 ID <code>{MODEL_LABEL}</code>, sglang model_name <code>kimi-k3.1-pro</code>)",
        f"<b>设计</b>: {args.design}",
        f"<b>数据源</b>: <code>{results_root}</code>",
        f"<b>档位</b>: DS 形态 {n_ds} 档 (c{min_conc(cells_ds)}..c{max_conc(cells_ds)}) · "
        f"AGENT 形态 {n_ag} 档 (c{min_conc(cells_ag)}..c{max_conc(cells_ag)})" if cells_ds and cells_ag
        else (f"<b>档位</b>: 仅 DS {n_ds} 档" if cells_ds else f"<b>档位</b>: 仅 AGENT {n_ag} 档"),
    ]
    meta_html = '<div class="meta">' + "<br>".join(meta_lines) + "</div>"

    parts = [HEAD.format(model=MODEL_LABEL)]
    parts.append(f"<h1>{MODEL_LABEL} · limit_break 首测 19 项性能指标</h1>")
    parts.append(f'<div class="sub">阶梯递增 (c1 起步 ×2 → c128 → +32) · DS 形态 + AGENT 形态同表 · Grafana sglang 服务端面板 · 首测到达产能极限</div>')
    parts.append(meta_html)

    parts.append("<h2>客户端 19 项指标 (实测)</h2>")
    parts.append(f'<div class="section">{n_ds + n_ag} 档总计 · DS {n_ds} 档 + AGENT {n_ag} 档 · 19 项指标 + 4 项附加</div>')
    parts.append(render_metric_table("DS 形态 (single-turn prompts)", cells_ds, SPEC, EXTRA_ROWS))
    parts.append('<hr style="margin:24px 0;border:none;border-top:1px solid #ddd">')
    parts.append(render_metric_table("AGENT 形态 (multi-turn agent loops)", cells_ag, SPEC, EXTRA_ROWS))

    parts.append("<h2>Grafana 服务端 11 项面板 (sglang 实测, 按档位时间窗补采)</h2>")
    parts.append(render_grafana_table("DS 形态 · 服务端", cells_ds))
    parts.append('<hr style="margin:24px 0;border:none;border-top:1px solid #ddd">')
    parts.append(render_grafana_table("AGENT 形态 · 服务端", cells_ag))

    parts.append(foot(args.design))

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("\n".join(parts), encoding="utf-8")
    print(f"[write] {args.out}  (DS {n_ds} + AGENT {n_ag} = {n_ds+n_ag} 档, 19 项 + Grafana 11 项)")


if __name__ == "__main__":
    main()
