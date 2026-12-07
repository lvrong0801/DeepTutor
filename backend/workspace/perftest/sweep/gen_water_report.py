# -*- coding: utf-8 -*-
"""产能水位验证(数据集口径, 30/70/90%×30min) 三模型专项报告

读 results_prod_v2/S-{DS,GLM,KIMI}-WATER_DS/c*.json
产出: 桌面/性能测试报告_水位验证_2026-11-04/
  01..03_<模型>_水位验证报告.md + 00_三模型水位总览.md (+ 同名 html)

设法: 只拉 S-*-WATER_DS 三个 sid 能节省时间(0.5MB 左右)
"""
from __future__ import annotations

import io
import json
import os
import sys
import tarfile
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gen_html_reports as GH
import prod_metrics_19 as PM

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from creds import ssh_client  # noqa: E402
OUT = r"C:\Users\huawei\Desktop\性能测试报告_水位验证_2026-11-04"
MODELS = [
    {"key": "DS", "display": "DeepSeek-V4.1-Flash", "water": 160, "no": "01"},
    {"key": "GLM", "display": "GLM-5.3", "water": 288, "no": "02"},
    {"key": "KIMI", "display": "Kimi-K3", "water": 128, "no": "03"},
]
CLUSTER = {"KIMI": "#2563eb", "GLM": "#16a34a", "DS": "#9333ea"}
# 定价(元/百万 tokens), 与 2026-11 历史复评同口径
PRICES = {"KIMI": {"in": 20.0, "out": 100.0, "cache": 2.0},
          "GLM": {"in": 8.0, "out": 28.0, "cache": 2.0},
          "DS": {"in": 2.0, "out": 8.0, "cache": 0.04}}


def fetch():
    cli = ssh_client()
    try:
        _, out, _ = cli.exec_command(
            "cd /root/perftest/all_v2/results && tar czf /tmp/water_only.tgz "
            "S-DS-WATER_DS S-GLM-WATER_DS S-KIMI-WATER_DS 2>/dev/null && ls -l /tmp/water_only.tgz",
            timeout=300)
        print(out.read().decode().strip())
        sftp = cli.open_sftp()
        buf = io.BytesIO()
        sftp.getfo("/tmp/water_only.tgz", buf)
        sftp.close()
        buf.seek(0)
        os.makedirs(os.path.join(HERE, "results_prod_v2"), exist_ok=True)
        with tarfile.open(fileobj=buf, mode="r:gz") as tf:
            tf.extractall(os.path.join(HERE, "results_prod_v2"))
            print("拉回:", len(tf.getnames()), "个结果文件")
    finally:
        cli.close()


def tier_rows(sid):
    d = os.path.join(HERE, "results_prod_v2", sid)
    rows = []
    if os.path.isdir(d):
        for fn in sorted(os.listdir(d)):
            if fn.startswith("c") and fn.endswith(".json"):
                t = json.load(open(os.path.join(d, fn), encoding="utf-8"))
                m = t.get("metrics") or {}
                fl = t.get("flat") or {}
                total = m.get("Total Requests") or fl.get("total_requests") or 0
                failed = m.get("Failed Requests") or fl.get("failed_requests") or 0
                dur = m.get("Test Duration (s)") or t.get("duration_planned") or 1800
                rows.append({
                    "raw": t,
                    "conc": int(t["concurrency"]),
                    "rps": m.get("Req Throughput (req/s)") or (fl.get("rps") or 0),
                    "ttft": m.get("Avg TTFT (ms)") or fl.get("ttft_avg_ms"),
                    "tok_s": m.get("Output Throughput (tok/s)") or (fl.get("tok_s") or 0),
                    "err": round(failed * 100 / total, 2) if total else fl.get("error_rate"),
                    "req": total,
                    "duration_s": dur,
                    # 输入/输出 token 总量(本档): evalscope 没给总量, 用 平均×请求数 和 吞吐×时长 重建
                    "in_tok_total": round((m.get("Avg Input Tokens") or 0) * total),
                    "out_tok_total": round((m.get("Output Throughput (tok/s)") or 0) * dur),
                })
    return sorted(rows, key=lambda r: r["conc"])


def cost_of(key, in_tok, out_tok):
    """单档费用(元)。cache 增量打折只对 KIMI 有明显影响, DS 公开价没有差异段"""
    p = PRICES[key]
    return in_tok / 1e6 * p["in"] + out_tok / 1e6 * p["out"]


def fmt(v, nd=1):
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:,.{nd}f}"
    return f"{v:,}"


def chart(rows_map, first=True):
    import plotly.graph_objects as go
    fig = go.Figure()
    for key, rows in rows_map.items():
        done = [r for r in rows if r["rps"]]
        x = [r["conc"] for r in done]
        if not done:
            continue
        fig.add_scatter(x=x, y=[r["ttft"] for r in done], name=f"{key} TTFT", mode="lines+markers",
                        line=dict(color=CLUSTER[key]), yaxis="y")
        fig.add_scatter(x=x, y=[r["rps"] for r in done], name=f"{key} RPS", mode="lines+markers",
                        line=dict(color=CLUSTER[key], dash="dash"), yaxis="y2")
    fig.add_hline(y=1035, line=dict(color="#dc2626", dash="dot"),
                  annotation_text="TTFT SLO 1035ms", annotation_position="bottom right")
    fig.update_layout(template="plotly_white", height=300, title="三模型 · 30%→90% 档位 TTFT vs RPS",
                      margin=dict(l=60, r=60, t=50, b=45),
                      xaxis=dict(title="并发"),
                      yaxis=dict(title="TTFT (ms)"),
                      yaxis2=dict(title="RPS", overlaying="y", side="right", showgrid=False),
                      legend=dict(orientation="h", y=-0.25))
    return GH.to_html(fig, first)


def _row_md(key, pct, c, r):
    """单档 md 行: 档位/并发/时长/请求数/错误率/RPS/TTFT/输出tok/s/输入tok总/输出tok总/总tok/费用(元/30min)/折算费率(元/h)"""
    in_tok = r.get("in_tok_total") or 0
    out_tok = r.get("out_tok_total") or 0
    fee = cost_of(key, in_tok, out_tok)
    dur_h = (r.get("duration_s") or 1800) / 3600
    return ("| {pct} | {c} | {dur}min | {req:,} | {err}% | {rps} | {ttft}ms | {toks} "
            "| {in_tok:,} | {out_tok:,} | {tot:,} | ￥{fee:.2f} | ￥{fee_h:.1f}/h |".format(
                pct=pct, c=c, dur=round((r.get("duration_s") or 1800) / 60),
                req=r.get("req", 0), err=fmt(r.get("err"), 2),
                rps=fmt(r.get("rps"), 1), ttft=fmt(r.get("ttft"), 0),
                toks=fmt(r.get("tok_s"), 0),
                in_tok=in_tok, out_tok=out_tok, tot=in_tok + out_tok,
                fee=fee, fee_h=(fee / dur_h) if dur_h else 0))


def model_page(m, rows, now):
    tiers = [round(m["water"] * p) for p in (0.3, 0.7, 0.9)]
    by_c = {int(r["conc"]): r for r in rows}
    lines = []
    lines.append(f"# {m['display']} 产能水位验证报告(数据集口径)")
    lines.append("")
    lines.append(f"> 生成时间: {now} · 生产网关 http://39.107.51.102:50002 · 数据源: S-{m['key']}-WATER_DS "
                 f"(30/70/90% × 30min 稳压, max_tokens=512, 固定 prompt)")
    lines.append("")
    lines.append(f"**核定水位: {m['water']} 并发**")
    lines.append("")
    lines.append("| 档位 | 并发 | 时长 | 请求数 | 错误率 | RPS | TTFT avg | 输出tok/s | 输入tok总量 | 输出tok总量 | 总token | 本档费用 | 折算费率 |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    total_fee = 0.0
    for p, c in zip(("30%", "70%", "90%"), tiers):
        r = by_c.get(c) or {}
        lines.append(_row_md(m["key"], p, c, r))
        total_fee += cost_of(m["key"], r.get("in_tok_total") or 0, r.get("out_tok_total") or 0)
    lines.append("")
    lines.append(f"> 三档合计费用 ≈ ￥{total_fee:.2f}; 按 2× 折算 1 小时持续 ~= ￥{(total_fee/ (3*0.5)):.1f}/h")
    lines.append("")
    lines.append("价格口径(元/百万 tok): " + "/".join(f"{k} 入{p['in']}/出{p['out']}/缓存{p['cache']}"
                 for k, p in PRICES.items() if k == m["key"]))
    lines.append("")
    # 生产口径 19 项指标面板(2026-11-04 用户指示: 生产性能测试报告必备)
    items, labels = [], []
    for p, c in zip(("30%", "70%", "90%"), tiers):
        r = by_c.get(c)
        labels.append(f"{p} 档 c{c}")
        items.append(PM.from_tier_json(r["raw"]) if r else [None] * len(PM.SPEC))
    lines.append(PM.md_table(items, labels))
    lines.append("")
    path = os.path.join(OUT, f"{m['no']}_{m['display']}_水位验证报告.md")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w", encoding="utf-8").write("\n".join(lines))
    print("写入:", path)


def overview(packs, now):
    lines = []
    lines.append("# 三模型产能水位验证 · 总览")
    lines.append("")
    lines.append(f"> 生成时间: {now} · 生产网关 http://39.107.51.102:50002 · 三模型 · 30/70/90% × 30min · "
                 "数据源 S-*-WATER_DS (数据集口径, 不含 Agent 形态)")
    lines.append("")
    lines.append("## 一、总览折线 (见桌面同名 html)  ")
    lines.append("## 二、各档位指标表")
    lines.append("")
    lines.append("| 模型 | 档位 | 并发 | 时长 | 请求数 | 错误率 | RPS | TTFT avg | 输出tok/s | 输入tok总量 | 输出tok总量 | 总token | 本档费用 | 折算费率 |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    fee_by_model = {}
    for m, rows in packs:
        tiers = [round(m["water"] * p) for p in (0.3, 0.7, 0.9)]
        by_c = {int(r["conc"]): r for r in rows}
        fee_by_model[m["key"]] = 0.0
        for p, c in zip(("30%", "70%", "90%"), tiers):
            r = by_c.get(c) or {}
            lines.append("| %s %s" % (m["display"], _row_md(m["key"], p, c, r).lstrip("| ")))
            fee_by_model[m["key"]] += cost_of(m["key"],
                                              r.get("in_tok_total") or 0,
                                              r.get("out_tok_total") or 0)
    lines.append("")
    lines.append("## 三、费用小结(30min×3 档)")
    for m, _ in packs:
        lines.append(f"- {m['display']}: ￥{fee_by_model[m['key']]:.2f} / 1.5h")
    lines.append("")
    lines.append("> 水位: DS 160 / GLM 288 / Kimi 128(人工核定, 详见桌面 `性能测试报告_拐点复评_2026-11-03/` 的 "
                 "50_水位核定说明)")
    path = os.path.join(OUT, "00_三模型水位总览.md")
    open(path, "w", encoding="utf-8").write("\n".join(lines))
    print("写入:", path)
    # 保留重叠散点图(纯 html 单文件, 名字不变)
    meta = f"生成时间: {now} · 生产网关 http://39.107.51.102:50002 · 三模型 · 30/70/90% × 30min"
    body = chart({m["key"]: rows for m, rows in packs}, first=True)
    path_html = os.path.join(OUT, "00_三模型水位总览_折线图.html")
    open(path_html, "w", encoding="utf-8").write(GH.PAGE.format(
        title="三模型产能水位验证 · 折线", css=GH.CSS, meta=meta, body=body, foot=""))
    print("写入:", path_html)


def main():
    fetch()
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    packs = []
    for m in MODELS:
        rows = tier_rows(f"S-{m['key']}-WATER_DS")
        model_page(m, rows, now)
        packs.append((m, rows))
    overview(packs, now)


if __name__ == "__main__":
    main()
