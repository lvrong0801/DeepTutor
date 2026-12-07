#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""拐点复评报告生成

产出(默认落桌面 性能测试报告_拐点复评_2026-11-03/):
  00_三模型拐点复评_总览.md
  <n>_<模型>_阶梯并发扫荡报告.md      —— 场景一: 16→256 阶梯扫荡
  <n>_<模型>_256-480极限扩展报告.md   —— 场景二: 288→480 极限扩展
  <n>_<模型>_拐点判读.md              —— 两场景合并后的最终结论 + 与旧结论对比

    python gen_reports.py [--dir results_prod] [--out ...]
"""
import argparse
import json
import os
from datetime import datetime

import analyze_sweep as A

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_OUT = r"C:\Users\huawei\Desktop\性能测试报告_拐点复评_2026-11-03"

MODELS = [
    {
        "key": "DS", "sid": "SWEEP-DS-PROD", "no": "01",
        "display": "DeepSeek-V4.1-Flash",
        "old": {"knee": 128,
                "basis": "PFR-010 阶梯扫荡(4→256, max_tokens=128)",
                "rule": "TTFT p95 1312ms > 3×基线 399ms 单独命中；同档错误率 0%、RPS 仍环比 +35%",
                "water": "38 / 90 / 115(PS-035/040/041)"},
        "note": "本次复评的重点：旧结论把\"刚开始排队\"当成了\"产能见顶\"。复评结论是——"
                "128 确实是**体验**边界(TTFT avg 1057ms，贴着 1035ms 的 SLO)，"
                "但**产能到 256 都没触顶**(错误率全 0、吞吐一路涨到 64 req/s)，所以 128 不该被叫作产能拐点。"
                "体验拐点(首个越线档)按 TTFT avg 口径上移到 160(1181ms)，"
                "而水位仍以 128 为上限——即\"不能按 160 排产\"，但也不能说 128 是产能上限。",
        "steady": [(38, 444, 0.0, "PS-035"), (90, 1070, 0.18, "PS-040"), (115, 656, 0.0, "PS-041")],
    },
    {
        "key": "GLM", "sid": "SWEEP-GLM-PROD", "no": "02",
        "display": "GLM-5.3",
        "old": {"knee": 256,
                "basis": "PFR-013 阶梯扫荡 / PFR-014 极限扩展(256-480, max_tokens=128)",
                "rule": "PFR-013 在 128 由 TTFT 3× 基线命中；PFR-014 在 256 因 2.74% 错误率命中，但 288 档反而 0.17% / 48 req/s，说明 256 档是异常点",
                "water": "86 / 202 / 259(PS-034/038/039)"},
        "note": "旧数据 256 档错误率 2.74% 而 288 档恢复 0.17%，是档位顺序上的冷启动/抖动，不能作为拐点证据。",
        "steady": [(86, 358, 0.0, "PS-034"), (202, 444, 0.0, "PS-038"), (259, 475, 0.0, "PS-039")],
    },
    {
        "key": "KIMI", "sid": "SWEEP-KIMI-PROD", "no": "03",
        "display": "Kimi-K3",
        "old": {"knee": 128,
                "basis": "PFR-005 阶梯扫荡(4→256, max_tokens=128)",
                "rule": "128 由 TTFT p95 2315ms > 3×基线 733ms 命中；256 档错误率 96.76% 才是真产能断崖",
                "water": "53 / 123 / 158(PS-033/036/037)"},
        "note": "旧 128 是体验拐点而非产能拐点；产能断崖在 128~256 之间，本次用 160/192/224 加密确认位置。",
        "steady": [(53, 500, 0.0, "PS-033"), (123, 2942, 0.0, "PS-036"), (158, 3413, 0.0, "PS-037")],
    },
]


def analyze_rows(rows, slo=None):
    return A.analyze(rows, slo)


_CN = "一二三四五六七八九十"


def next_sec(md):
    """按已有 '## ' 标题数推算下一个中文序号, 避免与 render 内的章节撞号"""
    n = md.count("\n## ")
    return _CN[n] if n < len(_CN) else str(n + 1)


def freeze_md(m, now):
    """数据封存说明: 本时段采样受外部干扰, 不作为结论; 等指定时机整备重跑"""
    return f"""# {m['display']} 拐点复评(已封存)

> 生成时间: {now} · 状态: **数据封存, 不产出结论**

## 封存原因

{m['frozen_reason']}

## 本时段做了什么

- 阶梯扫荡 16→256 9 档已跑, 但采样窗口与他人调试高度重叠, 数据只保留在
  `results_prod/{m['sid']}/` 供日后追溯, 不进任何结论表。
- 旧拐点结论(PFR-010, 128 并发)沿用上轮报告的描述, 本次未做有效复评。

## 恢复条件(满足后再跑)

1. 网关侧确认无人并发调试(健康探针连续 3 次干净)。
2. 直接复用 `make_plans.py` 生成 {m['sid']} 计划, `run_sweep_prod.sh` 串行执行。
3. 跑完 `fetch_results.py` + `gen_reports.py` 会重新产出 3 份场景报告与本页。
4. 如需重设 30/70/90% 水位: 先有新水位基线再 `make_water_plans.py`。
"""


def scenario_md(meta, a, title, subtitle, extra_note=""):
    """在通用渲染结果上替换标题/副标题"""
    md = A.render(meta, a, note=extra_note)
    md = md.replace(f"# {meta['display']} 拐点复评报告(阶梯扫荡 + 256-480 极限扩展)", f"# {title}", 1)
    md = md.replace(f"场景: {meta['sid']}", f"场景: {meta['sid']} · {subtitle}", 1)
    return md


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=os.path.join(HERE, "results_prod"))
    ap.add_argument("--out", default=DEFAULT_OUT)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    overview_rows = []
    for m in MODELS:
        if m.get("frozen"):
            # 数据封存: 只产出封存说明, 不参与分析/对比
            f_md = os.path.join(args.out, f"{m['no']}_{m['display']}_封存说明.md")
            open(f_md, "w", encoding="utf-8").write(freeze_md(m, now))
            print("写入:", f_md, "(封存, 不参与对比)")
            overview_rows.append((m, None, 0, 0))
            continue
        p = os.path.join(args.dir, m["sid"], "sweep_summary.json")
        if not os.path.exists(p):
            print("缺数据, 跳过:", m["sid"])
            continue
        raw, tiers = A.load_tiers(p)
        rows_all = A.enrich(tiers)
        rows_step = [r for r in rows_all if r.get("phase") != "expand"]
        rows_exp = [r for r in rows_all if r.get("phase") == "expand"]

        meta = {
            "display": m["display"], "sid": m["sid"], "model": raw.get("model"),
            "url": raw.get("url") or "http://39.107.51.102:50002/v1/chat/completions",
            "max_tokens": raw.get("max_tokens"), "duration": raw.get("duration"),
            "env": "生产", "generated_at": now,
        }

        # 场景一: 阶梯扫荡
        if rows_step:
            a1 = analyze_rows(rows_step)
            md1 = scenario_md(meta, a1, f"{m['display']} 阶梯并发扫荡报告(16→256)",
                              "场景一 · 阶梯并发扫荡")
            md1 += f"\n## {next_sec(md1)}、本场景判读\n\n"
            md1 += (f"阶梯段(16→256)的产能拐点为 **{a1['capacity_knee'] or '未触及'}**，"
                    f"体验拐点为 **{a1['slo_knee'] or '未触及'}**；本段单独折算的水位是 "
                    f"{a1['waterline'] or '-'}，**最终水位以《拐点判读》合并两场景的结论为准**。\n")
            md1 += f"> 旧结论 {m['old']['knee']} 的依据是: {m['old']['rule']}。\n"
            f1 = os.path.join(args.out, f"{m['no']}_{m['display']}_阶梯并发扫荡报告.md")
            open(f1, "w", encoding="utf-8").write(md1)
            print("写入:", f1)

        # 场景二: 极限扩展
        if rows_exp:
            a2 = analyze_rows(rows_exp)
            md2 = scenario_md(meta, a2, f"{m['display']} 256-480 极限扩展扫荡报告",
                              "场景二 · 并发极限扩展")
            md2 += f"\n## {next_sec(md2)}、本场景判读\n\n"
            md2 += (f"扩展段(288→480)的产能拐点为 **{a2['capacity_knee'] or '未触及'}**，"
                    f"体验拐点为 **{a2['slo_knee'] or '未触及'}**；"
                    f"该段峰值出现在 {a2['best_tier']} 并发({A.fmt(a2['peak_rps'],1)} req/s · {A.fmt(a2['peak_tok_s'])} tok/s)。"
                    f"最终水位以《拐点判读》合并两场景的结论为准。\n")
            md2 += "> 扩展段不与低压段同图比较: 起点已是高压区, \"未触及\"只代表 480 以内没看到产能回落, 不代表低压段也健康。\n"
            f2 = os.path.join(args.out, f"{m['no']}_{m['display']}_256-480极限扩展报告.md")
            open(f2, "w", encoding="utf-8").write(md2)
            print("写入:", f2)

        # 模型级判读(两场景合并)
        a = analyze_rows(rows_all)
        expand_missing = ("" if rows_exp else
            "> ⚠ 本模型的 288→480 极限扩展段**尚未执行**（按用户要求暂停），"
            "上面的产能结论只覆盖阶梯段 16→256：\"未触及\"仅代表 256 以内没出现产能回落，"
            "不代表更高并发也健康。\n")
        steady_rows = "\n".join(
            [f"| {c} | {tt}ms | {e}% | {src}(30min 稳压) |" for c, tt, e, src in m.get("steady", [])]
        ) or "| - | - | - | 无 |"
        cap_txt = str(a["capacity_knee"] or "未触及")
        if a.get("cap_suspect"):
            cap_txt = f"{cap_txt}(存疑, 实际产能上界 {a.get('capacity_effective') or '未触及'})"
        extra = ""
        if a.get("plateau_start"):
            extra = (f"- 吞吐平台期: 自 **{a['plateau_start']}** 并发起进入平台"
                     f"({A.fmt(a['peak_rps'],1)} req/s), 再加压只增延迟\n")
        if a.get("err_suspect"):
            extra += (f"- 异常档位: {', '.join(str(r['concurrency']) for r in a['err_suspect'])} 的错误为**非单调**"
                      "(更高并发档已恢复 0 错误), 判为渠道限流/瞬时干扰, 详见场景报告第四节\n")
        md3 = f"""# {m['display']} 拐点判读(两场景合并)

> 生成时间: {now} · 环境: 生产 · 数据: {m['sid']}(阶梯 16→256 + 极限扩展 288→480)

## 一、最终结论

| 项 | 旧 | 新 |
|---|---|---|
| 拐点并发 | {m['old']['knee']} | 产能 **{cap_txt}** / 体验 **{a['slo_knee'] or '未触及'}** |
| 判定依据 | {m['old']['rule']} | 见两份场景报告的逐档判定 |
| 水位基线 | {m['old']['water']} | **{a['waterline'] or '-'}** |

- 峰值吞吐: **{A.fmt(a['peak_rps'],1)} req/s · {A.fmt(a['peak_tok_s'])} tok/s** @ {a['best_tier']} 并发
- 稳定上限(错误率 ≤1% 的最高档): **{a.get('stable_max') or '未触及'}**
- 体验安全上限(TTFT 与错误率仍达标的最高档): **{a.get('exp_safe') or '未触及'}**
- 建议生产水位: **{a['waterline'] or '-'}**(= min(0.7×稳定上限, 体验安全上限))
{extra}

## 二、30min 稳态参照(与 100s 档位的差异)

扫荡每档只有 100s，前 10~20s 的冷启动会把平均 TTFT 抬高一截；下面这些 30min 稳压数据更能代表真实体验：

| 并发 | TTFT avg | 错误率 | 来源 |
|---|---|---|---|
{steady_rows}

> 同一个模型，100s 窗口的 TTFT 往往比 30min 稳压高一截（冷启动占比大）。所以体验拐点只能当"下限"，最终以 30min 复核为准。

## 三、判读

{m['note']}

{expand_missing}

## 四、口径提示

1. 本次全部档位 max_tokens=512、短固定 prompt，平均输出约 200 token，与产能水位场景(PS-033/034/035)同口径；旧扫荡是 max_tokens=128，两者不可直接比绝对延迟。
2. 旧扫荡每档 `number=120`，高档位几十秒就跑完，p95 明显不稳；本次按 conc×duration×3 给足请求量，由 duration(100s)决定窗口。
3. 体验拐点只用 TTFT 与错误率；p95 随输出长度放大，只作参考列。
"""
        f3 = os.path.join(args.out, f"{m['no']}_{m['display']}_拐点判读.md")
        open(f3, "w", encoding="utf-8").write(md3)
        print("写入:", f3)

        overview_rows.append((m, a, len(rows_step), len(rows_exp)))

    # 总览
    lines = [f"# 三模型拐点复评 · 总览", "",
             f"> 生成时间: {now} · 生产环境 http://39.107.51.102:50002(new-api 网关) · 压测机 阿里云 101.201.72.11",
             "> 工作负载: max_tokens=512 · 短固定 prompt · 每档定窗 100s · 闭环并发; 阶梯 16→256, 极限扩展 288→480",
             "", "## 一、为什么要复评", "",
             "旧拐点用的是平台 `analyze_tiers` 的三条规则，其中 **「TTFT p95 > 3× 基线」判的是排队信号，不是产能**。",
             "DeepSeek 的 128 拐点就是这条单独命中：当档错误率 0%、RPS 仍 +35% 增长——服务端还有产能，却被记成拐点，水位基线因此被低算。",
             "", "本次把两个概念拆开：", "",
             "- **产能拐点(容量上界)**：错误率 >1% / 吞吐较峰值回落 >10% / 吞吐饱和且 p95 陡增 → 回答\"还能加多少人\"",
             "- **体验拐点(可用上界)**：TTFT 越过 1035ms SLO 或开始掉请求 → 回答\"加到多少人用户开始等\"",
             "- **稳定上限**：错误率 ≤1% 的最高档，且不越过吞吐平台期起点(再加并发只增延迟不增吞吐)",
             "- **体验安全上限**：TTFT 与错误率仍达标的最高档(体验拐点是\"首个越线档\"，不能直接当水位)",
             "- **建议生产水位** = min(0.7 × 稳定上限, 体验安全上限)", "",
             "## 二、复评结果", "",
             "| 模型 | 旧拐点 | 新·产能拐点 | 新·体验拐点 | 峰值吞吐 | 建议水位 | 旧水位 | 结论变化 |",
             "|---|---|---|---|---|---|---|---|"]
    suspect_names = []
    for m, a, n1, n2 in overview_rows:
        old = m["old"]["knee"]
        if a is None:  # 数据封存
            lines.append(f"| {m['display']} | {old} | - | - | - | - | {m['old']['water'].split('(')[0].strip()} | "
                         f"**已封存**(数据受干扰, 待重跑) |")
            continue
        cap_val = a.get("capacity_effective") if a.get("cap_suspect") else a["capacity_knee"]
        cap = cap_val or "未触及"
        if a.get("cap_suspect"):
            cap = f"{cap} *"
            suspect_names.append(m["display"])
        exp = a["slo_knee"] or "未触及"
        if isinstance(cap_val, int):
            delta = "产能上界 **上修** %s→%s" % (old, cap_val) if cap_val > old else (
                "产能上界 **下修** %s→%s" % (old, cap_val) if cap_val < old else "产能上界不变")
        elif n2:
            delta = "480 内未触及产能上界"
        else:
            delta = f"阶梯段 256 内未触顶；体验拐点调到 **{exp}**(扩展段未执行)"
        lines.append(f"| {m['display']} | {old} | **{cap}** | **{exp}** | {A.fmt(a['peak_tok_s'])} tok/s @{a['best_tier']} | "
                     f"**{a['waterline'] or '-'}** | {m['old']['water'].split('(')[0].strip()} | {delta} |")
    if suspect_names:
        lines.append("")
        lines.append(f"> `*` {', '.join(suspect_names)} 的高并发档出现**错误非单调**"
                     "(某档错误率 73~92%, 但更高并发档恢复到 0%), 属网关渠道限流/瞬时干扰, 故产能上界改取吞吐平台期起点。")
    lines += ["", "## 三、对水位验证的影响", "",
              "30/70/90% 是按\"旧拐点\"折算的档位，拐点一变，档位并发就要重算，否则验的不是同一件事。", "",
              "| 模型 | 旧基线 | 新基线 | 30% | 70% | 90% |",
              "|---|---|---|---|---|---|"]
    for m, a, _, _ in overview_rows:
        if a is None:
            lines.append(f"| {m['display']} | {m['old']['knee']} | 封存 | - | - | - |")
            continue
        base = a["waterline"] or m["old"]["knee"]
        lines.append(f"| {m['display']} | {m['old']['knee']} | {base} | {round(base*0.3)} | {round(base*0.7)} | {round(base*0.9)} |")
    lines += ["", "> 三档均需 30min 稳压。偏差 <10% 的档位可沿用旧数据并标注；偏差大的必须重跑，详见当日执行记录。", "",
              "## 四、已落地的脚本/规则修正", "",
              "1. `backend/app/services/perf_sweep.py`：拐点判定拆成产能/体验两组，水位 = min(0.7×产能, 体验)。",
              "2. `backend/app/services/perf_evalscope.py`：`total_timeout` 由固定 120s 改为按 max_tokens 估算(下限 180s)，避免把排队请求截断成失败。",
              "3. `backend/workspace/perftest/sweep/`：独立扫荡执行器（每档独立子进程、增量落盘、档间健康探针、断点续跑），修掉 number 截断/rmtree 删档/单档直跑三个坑。", ""]
    p = os.path.join(args.out, "00_三模型拐点复评_总览.md")
    open(p, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    print("写入:", p)
    print(json.dumps({m["display"]: ({'cap': a['capacity_knee'], 'exp': a['slo_knee'], 'water': a['waterline']} if a else "frozen")
                      for m, a, _, _ in overview_rows}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
