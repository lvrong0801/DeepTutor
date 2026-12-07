# -*- coding: utf-8 -*-
"""Agent 调用形态 产能水位验证(30/70/90%×30min) 三模型专项报告

数据源: /root/perftest/all_v2/results/S-{DS,GLM,KIMI}-WATER_AGENT/agent_c<conc>.json
产出:  桌面/性能测试报告_Agent形态水位_2026-11-04/
       00_三模型Agent水位总览.md + 00_三模型Agent水位_折线图.html
       01..03_<模型>_Agent形态水位报告.md

判定(与 agent/README.md 口径一致):
  可用 = error_rate<=1% 且 ttft_p90<=1035ms 且 steady rps 相较整窗跌幅 <=10%
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tarfile
import io
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gen_html_reports as GH
import prod_metrics_19 as PM

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from creds import ssh_client  # noqa: E402
OUT = r"C:\Users\huawei\Desktop\性能测试报告_Agent形态水位_2026-11-04"
RES = os.path.join(HERE, "results_prod_v2")
SLO_TTFT = 1035.0

MODELS = [
    {"key": "DS", "display": "DeepSeek-V4.1-Flash", "water": 160, "no": "01", "max_tokens": 320},
    {"key": "GLM", "display": "GLM-5.3", "water": 288, "no": "02", "max_tokens": 320},
    {"key": "KIMI", "display": "Kimi-K3", "water": 128, "no": "03", "max_tokens": 320},
]
CLUSTER = {"KIMI": "#2563eb", "GLM": "#16a34a", "DS": "#9333ea"}
PRICES = {"KIMI": {"in": 20.0, "out": 100.0, "cache": 2.0},
          "GLM": {"in": 8.0, "out": 28.0, "cache": 2.0},
          "DS": {"in": 2.0, "out": 8.0, "cache": 0.04}}
PY = r"C:\Users\huawei\AppData\Local\Programs\Python\Python313\python.exe"


def fetch():
    """tar + base64 走 exec 通道取结果(生产机 sftp 不可靠)"""
    cli = ssh_client()
    try:
        cmd = ("cd /root/perftest/all_v2/results && tar czf - S-DS-WATER_AGENT "
               "S-GLM-WATER_AGENT S-KIMI-WATER_AGENT 2>/dev/null | base64 -w0")
        _, out, err = cli.exec_command(cmd, timeout=300)
        b64 = out.read()
        e = err.read().decode("utf-8", "replace")
        if e.strip():
            print("远端提示:", e.strip()[:300])
    finally:
        cli.close()
    raw = base64.b64decode(b64)
    os.makedirs(RES, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tf:
        names = [n for n in tf.getnames() if "/_invalid" not in n]
        for member in tf.getmembers():
            if "/_invalid" in member.name:
                continue
            tf.extract(member, RES)
        print("拉回:", len(names), "个条目")


def tier_rows(key):
    d = os.path.join(RES, f"S-{key}-WATER_AGENT")
    rows = []
    if not os.path.isdir(d):
        return rows
    for fn in sorted(os.listdir(d)):
        if not (fn.startswith("agent_c") and fn.endswith(".json")):
            continue
        t = json.load(open(os.path.join(d, fn), encoding="utf-8"))
        fl = t.get("flat") or {}
        st = t.get("steady") or {}
        rows.append({
            "raw": t,
            "conc": int(t["concurrency"]),
            "status": t.get("status"),
            "elapsed_s": t.get("elapsed_s") or 0,
            "req": fl.get("requests") or 0,
            "err": fl.get("error_rate"),
            "rps": fl.get("rps") or 0,
            "ttft_avg": fl.get("ttft_avg_ms"),
            "ttft_p90": fl.get("ttft_p90_ms"),
            "p95": fl.get("p95_ms"),
            "in_tok": fl.get("in_tok_total") or 0,
            "out_tok": fl.get("out_tok_total") or 0,
            "cache_pct": fl.get("kv_cache_hit_pct"),
            "avg_in": fl.get("avg_in_tok"),
            "avg_out": fl.get("avg_out_tok"),
            "out_tok_s": fl.get("out_tok_per_s"),
            "st_req": st.get("requests") or 0,
            "st_rps": st.get("rps") or 0,
            "st_ttft": st.get("ttft_avg_ms"),
            "st_p90": st.get("ttft_p90_ms"),
            "st_err": st.get("error_rate"),
            "valid": bool(st.get("requests")),
        })
    return sorted(rows, key=lambda r: r["conc"])


def verdict(r):
    """单档判定: (结论, 原因列表)"""
    if not r or not r.get("req"):
        return "缺数据", ["该档没有有效结果"]
    if not r.get("valid"):
        return "无效", ["稳态段 0 请求(执行器提前退出)"]
    why = []
    err = r.get("err") or 0
    p90 = r.get("st_p90") or r.get("ttft_p90") or 0
    if err > 1.0:
        why.append(f"错误率 {err:.2f}% > 1%")
    if p90 > SLO_TTFT:
        why.append(f"TTFT p90 {p90:.0f}ms 破 SLO {SLO_TTFT:.0f}ms")
    full, steady = r.get("rps") or 0, r.get("st_rps") or 0
    if full and steady and steady < full * 0.9:
        why.append(f"稳态吞吐 {steady:.2f} 较整窗 {full:.2f} 跌 >10%")
    if why:
        return "不通过", why
    return "可用", [f"错误率 {err:.2f}%, TTFT p90 {p90:.0f}ms, 稳态吞吐 {steady:.2f} rps"]


def cost_in_out(key, in_tok, out_tok, cached):
    p = PRICES[key]
    paid_in = max(0, in_tok - (cached or 0))
    return paid_in / 1e6 * p["in"] + (cached or 0) / 1e6 * p["cache"] + out_tok / 1e6 * p["out"]


def fmt(v, nd=1):
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:,.{nd}f}"
    return f"{v:,}"


def row_md(key, pct, c, r):
    if not r:
        return f"| {pct} | {c} | - | - | - | - | - | - | - | - | - | - |"
    fee = cost_in_out(key, r["in_tok"], r["out_tok"], 0)
    io_ratio = (r["avg_in"] / r["avg_out"]) if (r.get("avg_in") and r.get("avg_out")) else None
    return ("| {pct} | {c} | {req:,} | {err}% | {rps} | {st_rps} | {ttft}ms | {p90}ms "
            "| {io} | {cache} | {in_tok:,} | {out_tok:,} | ￥{fee:.2f} |").format(
        pct=pct, c=c, req=r["req"], err=fmt(r["err"], 2), rps=fmt(r["rps"], 2),
        st_rps=fmt(r["st_rps"], 2), ttft=fmt(r["ttft_avg"], 0), p90=fmt(r["st_p90"] or r["ttft_p90"], 0),
        io=f"{io_ratio:.1f}:1" if io_ratio else "-", cache=(f"{r['cache_pct']:.1f}%" if r.get("cache_pct") is not None else "-"),
        in_tok=r["in_tok"], out_tok=r["out_tok"], fee=fee)


def model_page(m, rows, now):
    tiers = [round(m["water"] * p) for p in (0.3, 0.7, 0.9)]
    by_c = {r["conc"]: r for r in rows}
    L = [f"# {m['display']} Agent 形态水位验证报告", ""]
    L.append(f"> 生成时间: {now} · 生产网关 39.107.51.102:50002 · 数据源 S-{m['key']}-WATER_AGENT · "
             f"Agent 调用形态(固定系统 Prompt ~1600 字 + 多轮会话累加, max_tokens={m['max_tokens']})")
    L.append("")
    L.append(f"**数据集口径核定水位: {m['water']} 并发**(本报告验证它在 Agent 形态下是否仍成立)")
    L.append("")
    L.append("| 档位 | 并发 | 请求数 | 错误率 | RPS(整窗) | RPS(稳态) | TTFT avg | TTFT p90 | 输入:输出 | 前缀缓存命中 | 输入tok | 输出tok | 本档费用 |")
    L.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    total_fee = 0.0
    verdicts = []
    for p, c in zip(("30%", "70%", "90%"), tiers):
        r = by_c.get(c)
        L.append(row_md(m["key"], p, c, r))
        if r:
            total_fee += cost_in_out(m["key"], r["in_tok"], r["out_tok"], 0)
            verdicts.append((p, c, verdict(r)))
    L.append("")
    L.append(f"> 三档合计费用 ≈ ￥{total_fee:.2f}(1.5h)")
    L.append("")
    # 生产口径 19 项指标面板(2026-11-04 用户指示: 生产性能测试报告必备)
    items, labels = [], []
    for p, c in zip(("30%", "70%", "90%"), tiers):
        r = by_c.get(c)
        labels.append(f"{p} 档 c{c}")
        items.append(PM.from_agent(r["raw"]) if r else [None] * len(PM.SPEC))
    L.append(PM.md_table(items, labels))
    L.append("")
    L.append("## 判定")
    L.append("")
    for p, c, (v, why) in verdicts:
        L.append(f"- **{p} 档(c={c}): {v}** — " + "; ".join(why))
    L.append("")
    L.append("判定口径: 错误率 ≤1% · TTFT p90 ≤1035ms(SLO) · 稳态 RPS 相对整窗跌幅 ≤10%;")
    L.append("稳态段 = 整窗剔除前 10 分钟(热缓存与排队尚未稳定的 warmup 段)。")
    L.append("")
    path = os.path.join(OUT, f"{m['no']}_{m['display']}_Agent形态水位报告.md")
    os.makedirs(OUT, exist_ok=True)
    open(path, "w", encoding="utf-8").write("\n".join(L))
    print("写入:", path)


def chart(packs, now):
    import plotly.graph_objects as go
    fig = go.Figure()
    for key, rows in packs:
        done = [r for r in rows if r.get("valid")]
        if not done:
            continue
        x = [r["conc"] for r in done]
        fig.add_scatter(x=x, y=[r["st_p90"] or r["ttft_p90"] for r in done], name=f"{key} TTFT p90",
                        mode="lines+markers", line=dict(color=CLUSTER[key]))
        fig.add_scatter(x=x, y=[r["st_rps"] for r in done], name=f"{key} RPS(稳态)",
                        mode="lines+markers", line=dict(color=CLUSTER[key], dash="dash"), yaxis="y2")
    fig.add_hline(y=SLO_TTFT, line=dict(color="#dc2626", dash="dot"),
                  annotation_text="TTFT SLO 1035ms", annotation_position="bottom right")
    fig.update_layout(template="plotly_white", height=320,
                      title="三模型 · Agent 形态 30%→90% 档位 TTFT p90 vs 稳态 RPS",
                      margin=dict(l=60, r=60, t=50, b=45),
                      xaxis=dict(title="并发(worker)"),
                      yaxis=dict(title="TTFT p90 (ms)"),
                      yaxis2=dict(title="RPS", overlaying="y", side="right", showgrid=False),
                      legend=dict(orientation="h", y=-0.25))
    meta = f"生成时间: {now} · Agent 调用形态 · 30/70/90% × 30min · 每档剔除前 10min warmup"
    path = os.path.join(OUT, "00_三模型Agent水位_折线图.html")
    open(path, "w", encoding="utf-8").write(GH.PAGE.format(
        title="三模型 · Agent 形态水位验证", css=GH.CSS, meta=meta,
        body=GH.to_html(fig, True), foot=""))
    print("写入:", path)


def overview(packs, now):
    L = ["# 三模型 · Agent 调用形态水位验证 · 总览", ""]
    L.append(f"> 生成时间: {now} · 生产网关 39.107.51.102:50002 · 三模型 × 30/70/90% × 30min · "
             "Agent 形态(固定长系统 Prompt + 多轮会话累加, 前缀缓存为主)")
    L.append("")
    L.append("| 模型 | 档位 | 并发 | 请求数 | 错误率 | RPS(整窗) | RPS(稳态) | TTFT avg | TTFT p90 | 输入:输出 | 缓存命中 | 判定 |")
    L.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
    summ = []
    for m, rows in packs:
        tiers = [round(m["water"] * p) for p in (0.3, 0.7, 0.9)]
        by_c = {r["conc"]: r for r in rows}
        for p, c in zip(("30%", "70%", "90%"), tiers):
            r = by_c.get(c) or {}
            v, _ = verdict(r) if r else ("缺数据", [])
            io = (r.get("avg_in") / r.get("avg_out")) if (r.get("avg_in") and r.get("avg_out")) else None
            L.append(f"| {m['display']} | {p} | {c} | {fmt(r.get('req'), 0)} | {fmt(r.get('err'), 2)}% | "
                     f"{fmt(r.get('rps'), 2)} | {fmt(r.get('st_rps'), 2)} | {fmt(r.get('ttft_avg'), 0)}ms | "
                     f"{fmt(r.get('st_p90') or r.get('ttft_p90'), 0)}ms | {f'{io:.1f}:1' if io else '-'} | "
                     f"{fmt(r.get('cache_pct'), 1) if r else '-'}% | {v} |")
            summ.append((m["key"], p, c, v))
    L.append("")
    L.append("## 判读")
    L.append("")
    for m, rows in packs:
        by_c = {r["conc"]: r for r in rows}
        tiers = [round(m["water"] * p) for p in (0.3, 0.7, 0.9)]
        vs = [(p, c, verdict(by_c.get(c)) if by_c.get(c) else ("缺数据", [])) for p, c in
              zip(("30%", "70%", "90%"), tiers)]
        passed = [p for p, c, (v, _) in vs if v == "可用"]
        first_bad = next(((p, c, w) for p, c, (v, w) in vs if v not in ("可用",)), None)
        if len(passed) == 3:
            L.append(f"- **{m['display']}**: 三档全部可用, 数据集口径水位 {m['water']} 在 Agent 形态下成立。")
        elif passed:
            L.append(f"- **{m['display']}**: {('/'.join(passed))} 档可用;"
                     f" {first_bad[0]} 档(c={first_bad[1]})不通过 — {'; '.join(first_bad[2])}。"
                     f" Agent 形态建议水位取上一档。")
        else:
            L.append(f"- **{m['display']}**: 无一档通过, 需复核。")
    L.append("")
    path = os.path.join(OUT, "00_三模型Agent水位总览.md")
    open(path, "w", encoding="utf-8").write("\n".join(L))
    print("写入:", path)


def main():
    if "--no-fetch" not in sys.argv:
        fetch()
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    packs = []
    for m in MODELS:
        rows = tier_rows(m["key"])
        model_page(m, rows, now)
        packs.append((m, rows))
    overview(packs, now)
    chart(packs, now)


if __name__ == "__main__":
    main()
