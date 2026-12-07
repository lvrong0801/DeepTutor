#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""昨夜（2026-11-04 18:40 → 11-05 00:19）复测中「通过」场景的报告生成

数据源（本地已拉回）: sweep/results_night_extend/
  results_extend/SWEEP-EXTEND-GLM-PROD      GLM R1 扫荡(8 档)
  results_extend/SWEEP-EXTEND-GLM-PROD-R2   GLM 门禁复跑 R2(8 档)
  results_extend/SWEEP-EXTEND-KIMI-PROD     KIMI 扫荡(7 档)
  NIGHT_*.json                              拐点/门禁/收官标记

判定口径:
  A 通过口径(与既有全场景报告 is_pass 一致): 错误率 ≤1% 且 平均 TTFT ≤1087ms(=1035×1.05)
  B 体验附加(只做标注, 不覆盖 A): TTFT p95 ≤1000ms 且 时延 P95 ≤10s
  数据有效性: 多 key 分片 ok_shards==total_shards 才算满负载有效, 否则按实际负载标注

输出: Desktop/性能测试报告_夜间复测通过场景_2026-11-05/
"""
from __future__ import annotations

import csv
import json
import os
import sys
from datetime import datetime

import analyze_sweep as A
import gen_html_reports as GH
import prod_metrics_19 as PM

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "results_night_extend", "results_extend")
DESK = r"C:\Users\huawei\Desktop\性能测试报告_夜间复测通过场景_2026-11-05"

ERR_MAX = 1.0
TTFT_AVG_MAX = 1035 * 1.05
TTFT_P95_MAX = 1000.0
P95_MAX = 10000.0

SETS = [
    ("GLM-R1", "GLM-5.3", "SWEEP-EXTEND-GLM-PROD", "R1 扩展扫荡（18:44-19:58）"),
    ("GLM-R2", "GLM-5.3", "SWEEP-EXTEND-GLM-PROD-R2", "R2 门禁复跑（23:11-00:19）"),
    ("KIMI", "Kimi-K3", "SWEEP-EXTEND-KIMI-PROD", "扩展扫荡（20:22-20:57）"),
]
ORDER = {"GLM-R1": "01", "GLM-R2": "02", "KIMI": "03"}


def load_tiers(dirname):
    p = os.path.join(SRC, dirname, "sweep_summary.json")
    s = json.load(open(p, encoding="utf-8"))
    out = []
    for t in s.get("tiers", []):
        fl = t.get("flat") or {}
        m = t.get("metrics") or {}
        mk = t.get("multi_key") or None
        total_shards = (mk or {}).get("total_shards") or 1
        ok_shards = (mk or {}).get("ok_shards") or (1 if mk is None else 0)
        eff_conc = int(t["concurrency"])
        if mk and total_shards:
            eff_conc = int(round(int(t["concurrency"]) * ok_shards / total_shards))
        err = fl.get("error_rate")
        ttft_avg = A.f(fl.get("ttft_avg_ms") or m.get("Avg TTFT (ms)"))
        ttft_p95 = A.f(fl.get("ttft_p95_ms"))
        p95 = A.f(fl.get("p95_ms"))
        full = (ok_shards == total_shards)
        passA = (err is not None and err <= ERR_MAX and ttft_avg is not None and ttft_avg <= TTFT_AVG_MAX)
        passB = (ttft_p95 is not None and ttft_p95 <= TTFT_P95_MAX and p95 is not None and p95 <= P95_MAX)
        out.append({
            "raw": t, "c": int(t["concurrency"]), "eff_conc": eff_conc,
            "status": t.get("status"), "total": fl.get("total_requests") or m.get("Total Requests"),
            "err": err, "rps": A.f(fl.get("rps") or m.get("Req Throughput (req/s)")),
            "tok_s": A.f(fl.get("tok_s") or m.get("Output Throughput (tok/s)")),
            "ttft_avg": ttft_avg, "ttft_p95": ttft_p95, "p95": p95,
            "shards": f"{ok_shards}/{total_shards}", "full": full,
            "passA": passA, "passB": passB,
        })
    return sorted(out, key=lambda r: r["c"])


def fmt(v, nd=1, suf=""):
    if v is None:
        return "-"
    if isinstance(v, (int, float)):
        return f"{v:,.{nd}f}{suf}"
    return str(v)


def build():
    data = {k: load_tiers(d) for k, _, d, _ in SETS}
    passing = []
    for k, disp, _, _ in SETS:
        for r in data[k]:
            if r["passA"]:
                passing.append((k, disp, r))
    return data, passing


# ---------------------------------------------------------------- HTML

def chart_kimi(rows):
    import plotly.graph_objects as go
    ok = [r for r in rows if r["rps"]]
    x = [r["c"] for r in ok]
    fig = go.Figure()
    fig.add_scatter(x=x, y=[r["rps"] for r in ok], name="吞吐 (req/s)", mode="lines+markers")
    fig.add_scatter(x=x, y=[r["tok_s"] for r in ok], name="生成吞吐 (tok/s)", mode="lines+markers", yaxis="y2")
    fig.add_scatter(x=x, y=[r["ttft_avg"] for r in ok], name="平均 TTFT (ms)", mode="lines+markers",
                    yaxis="y3", line=dict(color="#dc2626"))
    fig.add_hline(y=TTFT_AVG_MAX, line=dict(color="#dc2626", dash="dot", width=1),
                  annotation_text="TTFT 判定线 1087ms", annotation_position="top left", yref="y3")
    fig.update_layout(title="Kimi-K3 通过档位 · 吞吐与 TTFT 走势", template="plotly_white", height=320,
                      margin=dict(l=60, r=70, t=50, b=40), xaxis=dict(title="额定并发"),
                      yaxis=dict(title="req/s"),
                      yaxis2=dict(title="tok/s", overlaying="y", side="right", showgrid=False),
                      yaxis3=dict(title="TTFT(ms)", overlaying="y", side="right", position=0.9,
                                  showgrid=False, range=[0, 1400]),
                      legend=dict(orientation="h", y=-0.28))
    return GH.to_html(fig, True)


def chart_err(data):
    import plotly.graph_objects as go
    fig = go.Figure()
    for k, disp, _, _ in SETS:
        rows = data[k]
        fig.add_bar(x=[r["c"] for r in rows], y=[(r["err"] or 0) for r in rows],
                    name=f"{disp} {k}", text=[f"{r['err']:.1f}%" if r["err"] is not None else "-" for r in rows],
                    textposition="outside")
    fig.add_hline(y=ERR_MAX, line=dict(color="#16a34a", dash="dot", width=1),
                  annotation_text="通过线 1%", annotation_position="top left")
    fig.update_layout(title="全档错误率对照（GLM R1/R2 × KIMI）", template="plotly_white", height=340,
                      margin=dict(l=55, r=30, t=50, b=70), xaxis=dict(title="额定并发"),
                      yaxis=dict(title="错误率 %"), barmode="group",
                      legend=dict(orientation="h", y=-0.3))
    return GH.to_html(fig, False)


def tier_table(rows, show_pass=True):
    head = ("<tr><th>额定并发</th><th>实际有效并发</th><th>分片</th><th>请求数</th>"
            "<th>错误率</th><th>吞吐 req/s</th><th>tok/s</th><th>平均 TTFT</th>"
            "<th>TTFT p95</th><th>时延 p95</th>" + ("<th>判定</th>" if show_pass else "") + "</tr>")
    trs = []
    for r in rows:
        cls_ok = "ok" if r["passA"] else "hit"
        badge = "通过" if r["passA"] else "未通过"
        if r["passA"] and not r["full"]:
            badge = "通过(分片未满)"
        trs.append(
            f"<tr><td>{r['c']}</td><td>{r['eff_conc']}</td>"
            f"<td class={'hit' if not r['full'] else ''}>{r['shards']}</td>"
            f"<td>{fmt(r['total'],0)}</td>"
            f"<td class={'hit' if (r['err'] or 0) > ERR_MAX else 'ok'}>{fmt(r['err'],2,'%')}</td>"
            f"<td>{fmt(r['rps'],2)}</td><td>{fmt(r['tok_s'],0)}</td>"
            f"<td class={'hit' if (r['ttft_avg'] or 0) > TTFT_AVG_MAX else 'ok'}>{fmt(r['ttft_avg'],0,'ms')}</td>"
            f"<td class={'hit' if (r['ttft_p95'] or 0) > TTFT_P95_MAX else ''}>{fmt(r['ttft_p95'],0,'ms')}</td>"
            f"<td class={'hit' if (r['p95'] or 0) > P95_MAX else ''}>{fmt(r['p95'],0,'ms')}</td>"
            + (f"<td class='{cls_ok}'>{badge}</td>" if show_pass else "") + "</tr>")
    return f"<table><thead>{head}</thead><tbody>{''.join(trs)}</tbody></table>"


def kimi_page(data, passing):
    rows = data["KIMI"]
    body = ("<div class='banner knee' style='background:#dcfce7;color:#166534'>"
            "<b>Kimi-K3 是昨夜唯一有通过档位可交付的模型</b>"
            "<div class='sub'>通过档位 7 个（错误率 0%、平均 TTFT 617-661ms），其中 48 / 56 / 64 三档为"
            "满负载单 key 实测；80 / 96 / 112 / 128 四档因多 key 分片只跑成 1/2 片，实际有效并发"
            "40 / 48 / 56 / 64，标称值不可直接对外引用。</div></div>")
    body += "<h2>1. 逐档判定</h2>"
    body += tier_table(rows)
    body += ("<div class='sub'>通过口径：错误率 ≤1% 且 平均 TTFT ≤1087ms。"
             "TTFT p95 / 时延 p95 作体验附加项标注（红字表示超体验线：TTFT p95 1000ms、时延 p95 10s），"
             "不覆盖通过结论。</div>")
    body += "<h2>2. 吞吐与 TTFT 走势</h2>" + chart_kimi(rows)
    items = [PM.from_evalscope(r["raw"]) for r in rows]
    body += "<h2>3. 生产口径指标面板（19 项）</h2>"
    body += PM.html_table(items, [f"c{r['c']}" + ("" if r["full"] else f"(实{r['eff_conc']})") for r in rows])
    body += ("<h2>4. 结论与使用建议</h2><ul>"
             "<li><b>可用水位</b>：Kimi-K3 单会话并发 64 以内（48/56/64 三档满负载实测，错误率 0%，"
             "平均 TTFT 617-661ms，吞吐 4.79-5.49 req/s、2124-2472 tok/s）。</li>"
             "<li><b>不建议直接引用</b> 80/96/112/128 四档的标称并发，实际只承载了 40-64；"
             "如需 128 档数据，须补齐第二片 key 后复跑。</li>"
             "<li><b>体验侧提示</b>：全档 P95 时延 12.1-15.7s，已超 10s 体验线，"
             "长输出（平均 480-512 tokens/req）形态下尾部时延仍是短板。</li>"
             "<li>与旧水位 128 的关系：旧水位按分片达标口径核定，本次满负载有效数据只到 64，"
             "水位值本身不下调，但夜间复测未能给出 128 满负载的通过证据。</li></ul>")
    html = GH.PAGE.format(
        title="Kimi-K3 夜间复测 · 通过档位明细报告",
        css=GH.CSS,
        meta=("生成时间: " + datetime.now().strftime("%Y-%m-%d %H:%M") +
              " · 数据窗口: 2026-11-04 20:22-20:57 · 生产网关 http://39.107.51.102:50002"
              " · 压测机 101.201.72.11 · max_tokens=512 · 每档 100s 定窗"),
        body=body,
        foot=("数据源: /root/perftest/sweep/results_extend/SWEEP-EXTEND-KIMI-PROD · "
              "并发硬限: Kimi-K3 单 key 64 / 总 128 · 生产口径 19 项指标说明见面板脚注"))
    p = os.path.join(DESK, "01_Kimi-K3_通过档位明细报告.html")
    open(p, "w", encoding="utf-8").write(html)
    return p


def overview_page(data, passing):
    kimi = data["KIMI"]
    n_pass = len([1 for r in kimi if r["passA"]])
    n_full = len([1 for r in kimi if r["passA"] and r["full"]])
    strict = len([1 for r in kimi if r["passA"] and r["passB"]])
    body = f"""
<div class="banner knee" style="background:#ecfdf5;color:#065f46">
  <b>昨夜复测结论：通过场景 1 个（Kimi-K3 扩展扫荡），通过档位 {n_pass} 个，其中满负载可信 {n_full} 个。</b>
  <div class="sub">GLM-5.3 两轮扫荡全档未通过且门禁判定 SKIP-ALL-GLM；DeepSeek-V4.1-Flash 渠道全程 503，整段缺席。
  全场景复测（11 场景）昨夜未产生新数据，未纳入本次交付。</div>
</div>
<h2>1. 执行清单（2026-11-04 18:40 → 11-05 00:19）</h2>
<table><thead><tr><th>阶段</th><th>模型</th><th>内容</th><th>结果</th></tr></thead><tbody>
<tr><td>P1</td><td>GLM-5.3</td><td>R1 扩展扫荡 256-480（8 档）</td><td class="hit">全档错误率 77.27%-91.30%，未通过</td></tr>
<tr><td>P1</td><td>Kimi-K3</td><td>扩展扫荡 48-128（7 档）</td><td class="ok">错误率全档 0%，通过 {n_pass} 档</td></tr>
<tr><td>P1</td><td>DeepSeek-V4.1-Flash</td><td>扩展扫荡</td><td class="hit">渠道 503，20:57-22:57 共 12 轮重探失败，缺席</td></tr>
<tr><td>P5</td><td>GLM-5.3</td><td>R2 门禁复跑（多 key 分片）</td><td class="hit">门禁档 c256 错误率 83.36% &gt; 5%，判定 SKIP-ALL-GLM</td></tr>
<tr><td>P4</td><td>全模型</td><td>全场景复测</td><td class="hit">未产生新数据（拐点均为 null、DS 缺席，改档与复测未触发）</td></tr>
</tbody></table>
<div class="sub">收官标记：NIGHT_DONE 2026-11-05 00:19:38，ds_skipped=true，glm_verdict=SKIP-ALL-GLM，inflection={{KIMI:null, GLM:null}}</div>

<h2>2. 通过清单</h2>
<table><thead><tr><th>模型</th><th>档位</th><th>实际有效并发</th><th>错误率</th><th>吞吐 req/s</th>
<th>tok/s</th><th>平均 TTFT</th><th>数据可信度</th></tr></thead><tbody>
""" + "".join(
        f"<tr><td>{disp}</td><td>{r['c']}</td><td>{r['eff_conc']}</td>"
        f"<td class='ok'>{fmt(r['err'],2,'%')}</td><td>{fmt(r['rps'],2)}</td><td>{fmt(r['tok_s'],0)}</td>"
        f"<td>{fmt(r['ttft_avg'],0,'ms')}</td>"
        f"<td class={'ok' if r['full'] else 'hit'}>{'满负载有效' if r['full'] else '1/2 分片，按实际并发计'}</td></tr>"
        for k, disp, r in passing) + """
</tbody></table>
<div class="sub">判定口径：错误率 ≤1% 且 平均 TTFT ≤1087ms（与既有全场景复测报告 is_pass 一致）。
若叠加体验线（TTFT p95 ≤1000ms 且 时延 p95 ≤10s），通过档位为 """ + str(strict) + """ 个 —— 昨夜无档位满足尾部时延要求。</div>

<h2>3. 未通过与缺席</h2>
<table><thead><tr><th>模型</th><th>范围</th><th>关键数据</th><th>定性</th></tr></thead><tbody>
<tr><td>GLM-5.3</td><td>R1 256-480</td><td>错误率 77.27%-91.30%，RPS 15.1-24.7，TTFT avg 3.0-15.0s</td><td class="hit">未通过</td></tr>
<tr><td>GLM-5.3</td><td>R2 256-480（分片）</td><td>c256 83.36%；288/320/352 错误率 0% 但 TTFT avg 1604-2281ms 且仅 1/2 分片；384-480 错误率 78.68%-90.21%</td><td class="hit">门禁 SKIP-ALL-GLM</td></tr>
<tr><td>DeepSeek-V4.1-Flash</td><td>全场景</td><td>渠道 503（No available channel）</td><td class="hit">缺席，无数据</td></tr>
</tbody></table>

<h2>4. 全档错误率对照</h2>
""" + chart_err(data) + """
<h2>5. 交付物</h2>
<ul>
<li><b>01_Kimi-K3_通过档位明细报告.html</b> —— 通过场景完整报告（逐档判定 + 19 项生产口径指标 + 走势图）</li>
<li><b>02_通过档位数据附表.csv</b> —— 通过档位原始指标，可直接进 Excel</li>
<li><b>03_未通过与缺席清单.md</b> —— GLM 两轮全档数据、DS 缺席记录（留档用）</li>
</ul>
"""
    html = GH.PAGE.format(
        title="夜间复测 · 通过场景总览（2026-11-05）",
        css=GH.CSS,
        meta=("生成时间: " + datetime.now().strftime("%Y-%m-%d %H:%M") +
              " · 数据窗口 2026-11-04 18:40 - 11-05 00:19 · 生产网关 http://39.107.51.102:50002"
              " · 压测机 101.201.72.11"),
        body=body,
        foot="数据源: /root/perftest/sweep/results_extend · 本地副本 sweep/results_night_extend/")
    p = os.path.join(DESK, "00_夜间复测通过场景总览.html")
    open(p, "w", encoding="utf-8").write(html)
    return p


# ---------------------------------------------------------------- md / csv

def write_md(data, passing):
    kimi = data["KIMI"]
    L = ["# 夜间复测 · 通过场景总览（2026-11-05）", "",
         f"- 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
         "- 数据窗口: 2026-11-04 18:40 → 11-05 00:19（night_pipeline v2 自动执行）",
         "- 生产网关: http://39.107.51.102:50002 · 压测机 101.201.72.11",
         "- 判定口径: 错误率 ≤1% 且 平均 TTFT ≤1087ms（沿用既有全场景复测报告 is_pass）", "",
         "## 结论", "",
         f"- 通过场景 1 个: **Kimi-K3 扩展扫荡**；通过档位 {len(passing)} 个，其中满负载可信 "
         f"{len([1 for r in kimi if r['passA'] and r['full']])} 个。",
         "- GLM-5.3: R1/R2 两轮全档未通过，门禁判定 SKIP-ALL-GLM，全部场景复测未执行。",
         "- DeepSeek-V4.1-Flash: 渠道 503 贯穿全场，整段缺席，无数据。",
         "- 全场景（11 场景）复测昨夜未产生新数据，故本次不交付场景级报告。", "",
         "## 通过清单", "",
         "| 模型 | 额定并发 | 实际有效并发 | 错误率 | 吞吐 req/s | tok/s | 平均 TTFT | 数据可信度 |",
         "|---|---|---|---|---|---|---|---|"]
    for k, disp, r in passing:
        L.append(f"| {disp} | {r['c']} | {r['eff_conc']} | {fmt(r['err'],2,'%')} | {fmt(r['rps'],2)} | "
                 f"{fmt(r['tok_s'],0)} | {fmt(r['ttft_avg'],0,'ms')} | "
                 f"{'满负载有效' if r['full'] else '1/2 分片，按实际并发计'} |")
    L += ["", "## 使用建议", "",
          "- Kimi-K3 单会话并发 64 以内有满负载实测证据（48/56/64，错误率 0%，平均 TTFT 617-661ms）。",
          "- 80/96/112/128 四档标称值不可直接对外引用（实际只承载 40-64），需补齐第二片 key 后复跑。",
          "- 全档 P95 时延 12.1-15.7s 超 10s 体验线，长输出形态尾部时延仍是短板。", ""]
    open(os.path.join(DESK, "00_夜间复测通过场景总览.md"), "w", encoding="utf-8").write("\n".join(L))

    K = ["# Kimi-K3 夜间复测 · 通过档位明细", "",
         "- 场景: 并发极限扩展扫荡（48-128，每档 100s 定窗，max_tokens=512）",
         "- 数据窗口: 2026-11-04 20:22-20:57", "",
         "## 逐档判定", "",
         "| 额定并发 | 实际有效并发 | 分片 | 请求数 | 错误率 | 吞吐 req/s | tok/s | 平均 TTFT | TTFT p95 | 时延 p95 | 判定 |",
         "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in kimi:
        K.append(f"| {r['c']} | {r['eff_conc']} | {r['shards']} | {fmt(r['total'],0)} | {fmt(r['err'],2,'%')} | "
                 f"{fmt(r['rps'],2)} | {fmt(r['tok_s'],0)} | {fmt(r['ttft_avg'],0,'ms')} | "
                 f"{fmt(r['ttft_p95'],0,'ms')} | {fmt(r['p95'],0,'ms')} | "
                 f"{'通过' if r['passA'] else '未通过'}{'' if r['full'] or not r['passA'] else '(分片未满)'} |")
    K.append("")
    K.append(PM.md_table([PM.from_evalscope(r["raw"]) for r in kimi],
                         [f"c{r['c']}" for r in kimi]))
    open(os.path.join(DESK, "01_Kimi-K3_通过档位明细.md"), "w", encoding="utf-8").write("\n".join(K))

    F = ["# 未通过与缺席清单（2026-11-04 夜）", "", "## GLM-5.3 R1（18:44-19:58）", "",
         "| 并发 | 分片 | 请求数 | 错误率 | 吞吐 req/s | 平均 TTFT | TTFT p95 | 时延 p95 |",
         "|---|---|---|---|---|---|---|---|"]
    for r in data["GLM-R1"]:
        F.append(f"| {r['c']} | {r['shards']} | {fmt(r['total'],0)} | {fmt(r['err'],2,'%')} | {fmt(r['rps'],2)} | "
                 f"{fmt(r['ttft_avg'],0,'ms')} | {fmt(r['ttft_p95'],0,'ms')} | {fmt(r['p95'],0,'ms')} |")
    F += ["", "## GLM-5.3 R2 门禁复跑（23:11-00:19）", "",
          "| 并发 | 分片 | 请求数 | 错误率 | 吞吐 req/s | 平均 TTFT | TTFT p95 | 时延 p95 |",
          "|---|---|---|---|---|---|---|---|"]
    for r in data["GLM-R2"]:
        F.append(f"| {r['c']} | {r['shards']} | {fmt(r['total'],0)} | {fmt(r['err'],2,'%')} | {fmt(r['rps'],2)} | "
                 f"{fmt(r['ttft_avg'],0,'ms')} | {fmt(r['ttft_p95'],0,'ms')} | {fmt(r['p95'],0,'ms')} |")
    F += ["", "> 门禁: c256 错误率 83.36% > 5% → verdict=SKIP-ALL-GLM（NIGHT_GLM_GATE.json）。",
          "> 288/320/352 三档错误率 0% 但平均 TTFT 1604-2281ms 超判定线，且仅 1/2 分片跑成，不能作为通过证据。", "",
          "## DeepSeek-V4.1-Flash", "",
          "- 渠道 503（No available channel），20:57-22:57 共 12 轮 10min 重探全部失败，段缺席。",
          "- NIGHT_DONE 记录 ds_skipped=true。研发侧渠道调整恢复后需单独补跑。", ""]
    open(os.path.join(DESK, "03_未通过与缺席清单.md"), "w", encoding="utf-8").write("\n".join(F))


def write_csv(passing):
    p = os.path.join(DESK, "02_通过档位数据附表.csv")
    with open(p, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["模型", "额定并发", "实际有效并发", "分片", "总请求", "成功", "失败", "错误率%",
                    "吞吐req/s", "平均时延ms", "P50ms", "P95ms", "P99ms",
                    "最小ms", "最大ms", "平均TTFTms", "P95TTFTms", "生成速率tok/s",
                    "生成tokens", "平均TPOTms", "平均ITLms", "总吞吐tok/s", "KV命中%"])
        for k, disp, r in passing:
            v = PM.from_evalscope(r["raw"])
            w.writerow([disp, r["c"], r["eff_conc"], r["shards"]] +
                       ["" if x is None else (round(x, 2) if isinstance(x, float) else x) for x in v])


def main():
    os.makedirs(DESK, exist_ok=True)
    data, passing = build()
    print("通过档位:", [(k, r["c"], r["eff_conc"]) for k, _, r in passing])
    print(overview_page(data, passing))
    print(kimi_page(data, passing))
    write_md(data, passing)
    write_csv(passing)
    readme = ["# 夜间复测通过场景报告包（2026-11-05）", "",
              "昨夜（11-04 18:40 → 11-05 00:19）复测中，唯一产生通过数据的是 Kimi-K3 扩展扫荡。", "",
              "- 00_夜间复测通过场景总览.html / .md —— 执行清单、通过清单、未通过与缺席",
              "- 01_Kimi-K3_通过档位明细报告.html / .md —— 通过场景完整报告（19 项生产口径指标）",
              "- 02_通过档位数据附表.csv —— 原始指标，可直接进 Excel",
              "- 03_未通过与缺席清单.md —— GLM R1/R2 全档数据、DS 503 缺席留档", "",
              "判定口径: 错误率 ≤1% 且 平均 TTFT ≤1087ms；叠加体验线（TTFT p95 ≤1000ms、时延 p95 ≤10s）则通过 0 档。", ""]
    open(os.path.join(DESK, "README.md"), "w", encoding="utf-8").write("\n".join(readme))
    print("落盘:", DESK)


if __name__ == "__main__":
    main()
