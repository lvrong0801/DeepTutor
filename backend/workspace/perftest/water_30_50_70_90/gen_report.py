#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""水位四档(30/50/70/90%)报告生成器

输入: 本地 results_water_4t/<SID>/{c*.json, agent_c*.json, sweep_summary.json}(已从远端拉回)
输出: 桌面独立文件夹 water_30_50_70_90_report_<YYYYMMDD>/water_report_<MODEL>.html,每模型一份

内容三大块(按用户口径):
  ① 19 项性能面板(reuse sweep/prod_metrics_19.py 的 SPEC/from_evalscope/from_agent/html_table)
  ② token 消耗(in/out/cached 三分量 + cache 折算)
  ③ 费用(DS 2/8/0.04、GLM 8/28/2、KIMI 20/100/2 元/M tok)+ 拐点溯源
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
SWEEP = HERE.parent / "sweep"
sys.path.insert(0, str(SWEEP))

from prod_metrics_19 import SPEC, from_evalscope, from_agent, html_table, PANEL_FOOTNOTE  # noqa: E402

# 档位 → 百分比
PERCENTS = [0.30, 0.50, 0.70, 0.90]

# 定价(元/百万 tok) — PERFTEST_HANDOVER §2
PRICE = {
    "DS":   {"in": 2.0,  "out": 8.0,   "cached": 0.04},
    "GLM":  {"in": 8.0,  "out": 28.0,  "cached": 2.0},
    "KIMI": {"in": 20.0, "out": 100.0, "cached": 2.0},
}
MODEL_LABEL = {
    "DS":   "Deepseek-V4.1-Flash",
    "GLM":  "GLM-5.3",
    "KIMI": "Kimi-K3",
}

RESULTS = HERE / "results_water_4t"
OUT_DIR = Path(os.environ.get("WATER_4T_REPORT_DIR",
             str(Path.home() / "Desktop" / f"water_30_50_70_90_report_{datetime.now():%Y%m%d}")))
OUT_DIR.mkdir(parents=True, exist_ok=True)


def _num(x, d=0.0):
    try:
        return float(x)
    except Exception:
        return d


def read_tiers_ds(sid_dir: Path) -> list[dict]:
    """WATER_DS: c*.json,evalscope 浓缩件"""
    out = []
    for f in sorted(sid_dir.glob("c*.json"), key=lambda p: int(p.stem[1:])):
        row = json.loads(f.read_text(encoding="utf-8"))
        row["_file"] = f.name
        out.append(row)
    out.sort(key=lambda r: r.get("concurrency", 0))
    return out


def read_tiers_agent(sid_dir: Path) -> list[dict]:
    """WATER_AGENT: agent_c*.json,agent 浓缩件"""
    out = []
    for f in sorted(sid_dir.glob("agent_c*.json")):
        row = json.loads(f.read_text(encoding="utf-8"))
        row["_file"] = f.name
        out.append(row)
    out.sort(key=lambda r: r.get("concurrency", 0))
    return out


def tier_label(anchor: int, conc: int) -> str:
    """反推档位百分比并给出标签"""
    for p in PERCENTS:
        if round(anchor * p) == conc:
            return f"{int(p*100)}%"
    # 兜底:按最近比
    return f"{conc/anchor*100:.1f}%" if anchor else f"c{conc}"


def ds_token_cost(row: dict) -> dict:
    """WATER_DS(evalscope 型)token + 费用换算
    evalscope flat 不含 in/out_tok_total,从 metrics 推算:
      out_total = Output Throughput (tok/s) × Test Duration (s)
      in_total  = Avg Input Tokens × Total Requests
      cached    = in_total × KV Cache Hit Rate(%)

    2026-11-09 multi_key 修复: 若 row.multi_key 存在(说明本档是 KIMI c72/c101/c130
    这类多 shard 合并档), metrics 字段是单 shard 的值,会严重低估费用,必须改用
    flat (orchestrator 已做 shard 求和/加权平均) 字段:
      total_requests  = flat.total_requests    (shard 求和)
      out_tok_per_s   = flat.tok_s             (shard 求和)
      avg_in_tokens   = flat.avg_in_tokens     (按请求数加权)
      duration        = flat.test_duration_s   (shard max)
    """
    flat = row.get("flat") or {}
    m = row.get("metrics") or {}
    is_merged = bool(row.get("multi_key"))
    # 优先试 flat(若 runner 输出含 in_tok_total)
    in_total = _num(flat.get("in_tok_total"))
    out_total = _num(flat.get("out_tok_total"))
    hit_pct = _num(flat.get("kv_cache_hit_pct"))

    if is_merged:
        # 多 shard 合并档: 用 flat 求和字段
        tot_req = _num(flat.get("total_requests"))
        tok_s = _num(flat.get("tok_s"))
        avg_in = _num(flat.get("avg_in_tokens"))
        dur = _num(flat.get("test_duration_s"))
        if in_total <= 0 and avg_in > 0 and tot_req > 0:
            in_total = avg_in * tot_req
        if out_total <= 0 and tok_s > 0 and dur > 0:
            out_total = tok_s * dur
        if hit_pct <= 0:
            # shard 没有 KV cache 字段时, 回退 metrics(单 shard 域内一致,可近似)
            hit_pct = _num(m.get("KV Cache Hit Rate (%)"))
    elif (in_total <= 0 or out_total <= 0) and m:
        out_tok_s = _num(m.get("Output Throughput (tok/s)"))
        dur = _num(m.get("Test Duration (s)"))
        avg_in = _num(m.get("Avg Input Tokens"))
        tot_req = _num(m.get("Total Requests"))
        if out_total <= 0 and out_tok_s > 0 and dur > 0:
            out_total = out_tok_s * dur
        if in_total <= 0 and avg_in > 0 and tot_req > 0:
            in_total = avg_in * tot_req
        if hit_pct <= 0:
            hit_pct = _num(m.get("KV Cache Hit Rate (%)"))
    in_cached = in_total * hit_pct / 100.0
    in_noncached = in_total - in_cached
    return {
        "in_total": in_total, "in_noncached": in_noncached,
        "in_cached": in_cached, "out_total": out_total,
        "hit_pct": hit_pct,
    }


def agent_token_cost(row: dict) -> dict:
    """WATER_AGENT(agent 型)token + 费用换算"""
    flat = row.get("flat") or {}
    in_total = _num(flat.get("in_tok_total"))
    out_total = _num(flat.get("out_tok_total"))
    in_cached = _num(flat.get("cached_tok_total"))
    in_noncached = in_total - in_cached
    hit_pct = (in_cached / in_total * 100.0) if in_total > 0 else 0.0
    return {
        "in_total": in_total, "in_noncached": in_noncached,
        "in_cached": in_cached, "out_total": out_total,
        "hit_pct": hit_pct,
    }


def cost_yuan(model_key: str, tok: dict) -> dict:
    """按 PERFTEST_HANDOVER §2 定价算钱"""
    p = PRICE[model_key]
    c_in = tok["in_noncached"] / 1e6 * p["in"]
    c_out = tok["out_total"] / 1e6 * p["out"]
    c_cached = tok["in_cached"] / 1e6 * p["cached"]
    total = c_in + c_out + c_cached
    return {"in": c_in, "out": c_out, "cached": c_cached, "total": total}


def section_inflection(model_key: str, kind: str, anchor: int, note: str, basis: str) -> str:
    caveat = ""
    if kind == "WATER_AGENT":
        caveat = """
  <p class="footnote" style="color:#a45;background:#fef5f5;padding:8px 10px;border-radius:6px;border-left:3px solid #d66;">
    ⚠️ <b>数据局限（WATER_AGENT 缓存命中）</b>：本批 8 档 agent 形态数据中
    <code>cached_tok_total</code> 全为 <b>0</b>，<u>并非真实缓存未命中</u>，而是采集 bug——
    <code>agent_runner.py</code> 旧版只读 <code>usage.cached_tokens</code> 顶层字段，未解析 OpenAI 标准嵌套字段
    <code>usage.prompt_tokens_details.cached_tokens</code>。经活实测（同 prompt 二次调用）确认网关真实返回嵌套字段，
    缓存命中率可达 <b>91%</b>。此 bug 已于 2026-11-08 修复并备份（agent_runner.py.bak_20261108_cached），
    但已落盘的 8 档数据<u>无法回填真实命中</u>，故本报告 WATER_AGENT 节"缓存命中"列视为 <b>数据缺失≠真实 0%</b>。
    WATER_DS 形态不受影响（evalscope 在网关层直接读 <code>usage</code>）。
  </p>
"""
    return f"""
<section class="card">
  <h2>产能拐点溯源 ({kind})</h2>
  <table class="kv">
    <tr><th>锚点并发</th><td><b>c{anchor}</b></td></tr>
    <tr><th>判据口径</th><td>{basis}</td></tr>
    <tr><th>判定依据</th><td>{note}</td></tr>
  </table>
  {caveat}
</section>
"""


def section_panel(title: str, raw_tiers: list[dict], kind: str, tier_labels: list[str]) -> str:
    """19 项面板 — prod_metrics_19.html_table(tiers_items, tier_labels, title)
    from_evalscope/from_agent 直接返回与 SPEC 等长的 list(19 项值)
    """
    conv = from_evalscope if kind == "WATER_DS" else from_agent
    tiers_items = [conv(t) for t in raw_tiers]
    return f"""
<section class="card">
  <h2>{title}</h2>
  {html_table(tiers_items, tier_labels, title)}
</section>
"""


def section_tokens_cost(title: str, model_key: str, rows: list[dict], kind: str) -> str:
    """token 消耗 + 费用核算表"""
    head = """
  <table class="num">
    <thead><tr>
      <th>档位</th><th>并发</th><th>持续(s)</th>
      <th>输入 tok</th><th>其中缓存 tok</th><th>非缓存输入 tok</th><th>输出 tok</th>
      <th>缓存命中率</th>
      <th>输入费用(¥)</th><th>输出费用(¥)</th><th>缓存费用(¥)</th><th>合计(¥)</th>
    </tr></thead><tbody>
"""
    body = ""
    sum_in = sum_out = sum_cached = sum_total = 0.0
    sum_in_tok = sum_out_tok = sum_cached_tok = 0.0
    for r in rows:
        conc = r["conc"]
        label = r["label"]
        dur = r["duration_s"]
        t = r["tokens"]
        c = cost_yuan(model_key, t)
        sum_in += c["in"]; sum_out += c["out"]; sum_cached += c["cached"]; sum_total += c["total"]
        sum_in_tok += t["in_noncached"]; sum_out_tok += t["out_total"]; sum_cached_tok += t["in_cached"]
        body += (
            f"<tr><td>{label}</td><td>{conc}</td><td>{dur:.0f}</td>"
            f"<td>{t['in_total']:,.0f}</td><td>{t['in_cached']:,.0f}</td>"
            f"<td>{t['in_noncached']:,.0f}</td><td>{t['out_total']:,.0f}</td>"
            f"<td>{t['hit_pct']:.1f}%</td>"
            f"<td>{c['in']:.4f}</td><td>{c['out']:.4f}</td><td>{c['cached']:.4f}</td>"
            f"<td><b>{c['total']:.4f}</b></td></tr>\n"
        )
    foot = f"""
    </tbody>
    <tfoot><tr>
      <td><b>合计</b></td><td>—</td><td>—</td>
      <td>{sum_in_tok+sum_cached_tok:,.0f}</td><td>{sum_cached_tok:,.0f}</td>
      <td>{sum_in_tok:,.0f}</td><td>{sum_out_tok:,.0f}</td><td>—</td>
      <td>{sum_in:.4f}</td><td>{sum_out:.4f}</td><td>{sum_cached:.4f}</td>
      <td><b>{sum_total:.4f}</b></td>
    </tr></tfoot>
  </table>
"""
    caveat_extra = ""
    if kind == "WATER_AGENT":
        caveat_extra = (
            '<b style="color:#a45;">⚠️ 本表"缓存命中 tok"及"缓存费用"均为 0 ≠ 真实命中 0，'
            '系 agent_runner 采集 bug（详见上方"产能拐点溯源"节警示框）。'
            '真实命中率经活实测可达 ~91%（同 prompt 二次调用）。</b><br>'
        )
    note = (
        f'<p class="footnote">{caveat_extra}'
        f'定价（{MODEL_LABEL[model_key]}，元/百万 tok）：输入 ¥{PRICE[model_key]["in"]} / '
        f'输出 ¥{PRICE[model_key]["out"]} / 缓存命中 ¥{PRICE[model_key]["cached"]}（PERFTEST_HANDOVER §2）。'
        + ("evalscope 型按 KV 缓存命中率折算缓存量；agent 型直接读 cached_tok_total。" if kind == "WATER_DS"
           else "agent 型直接读 cached_tok_total；evalscope 型按 KV 缓存命中率折算缓存量。")
        + "</p>"
    )
    return f"""
<section class="card">
  <h2>{title}</h2>
  {head}
  {body}
  {foot}
  {note}
</section>
"""


CSS = """
body { font-family: -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
       margin: 24px auto; max-width: 1280px; color: #1c2340; background: #f7f8fb; }
h1 { margin: 0 0 6px 0; }
.sub { color: #667; margin-bottom: 20px; }
.card { background: #fff; border-radius: 10px; padding: 20px 24px; margin: 18px 0;
        box-shadow: 0 1px 6px rgba(30,40,80,.06); }
h2 { margin-top: 0; font-size: 19px; color: #2a3; color:#25406b; border-left: 4px solid #4a7cd6; padding-left: 10px;}
table { border-collapse: collapse; width: 100%; font-size: 13px; }
table.kv th, table.kv td { text-align: left; }
th, td { padding: 7px 9px; border-bottom: 1px solid #eaeef5; }
th { background: #f0f4fb; font-weight: 600; color: #2a3a5d; }
table.num td { text-align: right; font-variant-numeric: tabular-nums; }
table.num td:first-child, table.num td:nth-child(2) { text-align: center; }
tfoot td { background: #fafbfd; border-top: 2px solid #d5deeb; }
.footnote { color: #667; font-size: 12px; margin-top: 10px; }
"""


def gen_report_for_model(model_key: str) -> Path:
    """汇总某模型两份形态(DS+AGENT)写一份 HTML"""
    plan_dir = HERE / "plans" / model_key
    sections = []
    for kind in ["WATER_DS", "WATER_AGENT"]:
        plan_file = plan_dir / f"S-{model_key}-{kind}-4T.json"
        plan = json.loads(plan_file.read_text(encoding="utf-8"))
        sid = plan["sid"]
        anchor = plan["inflection"]["anchor"]
        note = plan["inflection"]["note"]
        basis = plan["inflection"]["judgment_basis"]
        sid_dir = RESULTS / sid
        if not sid_dir.exists():
            sections.append(f'<section class="card"><h2>{kind} — 数据缺失</h2><p>结果目录 {sid_dir} 不存在,跳过。</p></section>')
            continue
        if kind == "WATER_DS":
            raw_tiers = read_tiers_ds(sid_dir)
            tok_fn = ds_token_cost
            title_p = "19 项性能面板（数据集形态 WATER_DS）"
            title_t = "token 消耗与费用（数据集形态 WATER_DS）"
        else:
            raw_tiers = read_tiers_agent(sid_dir)
            tok_fn = agent_token_cost
            title_p = "19 项性能面板（Agent 形态 WATER_AGENT）"
            title_t = "token 消耗与费用（Agent 形态 WATER_AGENT）"

        # 档位百分比标签
        tier_labels = [tier_label(anchor, r.get("concurrency", 0)) for r in raw_tiers]
        sections.append(section_inflection(model_key, kind, anchor, note, basis))
        sections.append(section_panel(title_p, raw_tiers, kind, tier_labels))

        tok_rows = []
        for raw in raw_tiers:
            conc = raw.get("concurrency", 0)
            label = tier_label(anchor, conc)
            flat = raw.get("flat") or {}
            dur = _num(flat.get("window_s") or raw.get("wall_s") or raw.get("elapsed_s") or plan.get("duration", 1800))
            tok_rows.append({
                "conc": conc, "label": label, "duration_s": dur,
                "tokens": tok_fn(raw),
            })
        sections.append(section_tokens_cost(title_t, model_key, tok_rows, kind))

    html = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>水位线压测报告 · {MODEL_LABEL[model_key]}</title>
<style>{CSS}</style>
</head><body>
<h1>水位线压测报告 · {MODEL_LABEL[model_key]}</h1>
<div class="sub">
  模型: {MODEL_LABEL[model_key]} ｜ 场景: 30% / 50% / 70% / 90% × 30min ｜
  形态: 数据集(WATER_DS) + Agent(WATER_AGENT) ｜ 报告时间: {datetime.now():%Y-%m-%d %H:%M:%S}
</div>
{''.join(sections)}
</body></html>
"""
    out = OUT_DIR / f"water_report_{model_key}.html"
    out.write_text(html, encoding="utf-8")
    print(f"[write] {out}  ({out.stat().st_size/1024:.1f} KB)")
    return out


def main() -> int:
    written = []
    for mk in ["DS", "GLM", "KIMI"]:
        written.append(gen_report_for_model(mk))
    print(f"\n[done] {len(written)} reports → {OUT_DIR}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
