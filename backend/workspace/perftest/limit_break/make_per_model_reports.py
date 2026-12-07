"""三个模型各自一份 HTML: **一张大表** 横轴=并发档 (c128..c512), 纵轴=指标 (DS+AGENT 合一).

表格布局:
  行 = 指标 (19 项 SPEC + err + rps + wall)
  列 = 并发 c128 c144 c160 ... c512
  列簇:  每个并发下 2 列 (DS 形态 | AGENT 形态), 缺档位置为 "—"

输出: C:\\Users\\huawei\\Desktop\\water_30_50_70_90_report_20261108\\water_report_{DS,GLM,KIMI}.html (覆写旧版)
跑法:
  python make_per_model_reports.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SWEEP = HERE.parent / "sweep"
sys.path.insert(0, str(SWEEP))

from prod_metrics_19 import SPEC, from_evalscope, from_agent, _fmt  # noqa: E402

RESULTS_ROOT = HERE / "results_limit_break"
OUT_DIR = Path(r"C:/Users/huawei/Desktop/water_30_50_70_90_report_20261109")

MODELS = [
    ("DS",   "DeepSeek-V4.1-Flash"),
    ("GLM",  "GLM-5.3"),
    ("KIMI", "Kimi-K3"),
]
KINDS = [("WATER_DS", "DS 形态"), ("WATER_AGENT", "AGENT 形态")]


def collect_tiers(sid: str) -> dict[int, Path]:
    """同 make_limit_panels, 但精简: 只找 c*.json (V2 命名), 不要 agent_c*.json (V1 老档本报不上)."""
    out: dict[int, Path] = {}
    d = RESULTS_ROOT / sid
    if not d.is_dir():
        return out
    for fp in d.glob("c*.json"):
        try:
            conc = int(fp.stem.lstrip("c"))
            out[conc] = fp
        except ValueError:
            continue
    return out


def load_metrics(tier_json: Path, kind: str) -> tuple[list[Any], dict]:
    """读档位 json, 返回 (SPEC 值 list, 原 flat)."""
    js = json.loads(tier_json.read_text(encoding="utf-8"))
    # V2 AGENT 落盘也是 evalscope 形态 (metrics+percentiles), 按内容识别
    fn = from_evalscope if (js.get("metrics") or js.get("percentiles")) else from_agent
    vals = fn(js)
    return vals, js.get("flat", {})


def head(model_label: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8">
<title>{model_label} · limit_break 19 项指标汇总</title>
<style>
  *{{box-sizing:border-box}}
  body{{font-family:"Microsoft YaHei","PingFang SC",sans-serif;margin:18px;font-size:12.5px;color:#1d1d1f;background:#fff}}
  h1{{font-size:19px;margin-bottom:4px;color:#185FA5}}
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
  code{{background:#f0f0f0;padding:1px 4px;border-radius:2px;font-size:11px}}
</style></head><body>
<h1>{model_label} · limit_break 19 项性能指标</h1>
<div class="sub">阶梯递增 · DS 形态 + AGENT 形态同表 · 数据源 <code>results_limit_break/S-{{model}}-WATER_*-LIMIT/</code> · V2 整夜跑批 + 8:30 补测</div>
"""


FOOT = """
<div class="note">
口径与生产平台监控面板一致(19 项): 总请求/成功/失败/错误率/吞吐/平均时延/P50/P95/P99/最小/最大/平均 TTFT/P95 TTFT/生成速率/生成 tokens/平均 TPOT/平均 ITL/总吞吐/KV 缓存命中.<br>
<b>生成速率</b> = 平均输出 tokens ÷ 端到端平均时延; <b>总吞吐</b> = 输入+输出 tokens ÷ 测试窗口.<br>
所有档数据源为 <b>V2 实测</b>(含 multi-key 池化档, 已自动按数据形态识别 extractor).<br>
<span class="bad" style="padding:1px 6px;border-radius:2px">红底</span>=错误率 &gt;50% 或平均 TTFT &gt;5s (撞墙档);
<span class="warn" style="padding:1px 6px;border-radius:2px">黄底</span>=错误率 5-50% 或平均 TTFT 2-5s (预警档).
</div>
</body></html>"""


def build_conc_grid(tiers_by_kind: dict[str, dict[int, Path]]) -> list[int]:
    """合并 DS+AGENT 两边的 conc, 升序."""
    concs: set[int] = set()
    for tiers in tiers_by_kind.values():
        concs.update(tiers.keys())
    return sorted(concs)


def render_kind_table(kind_tag: str, kind_label: str,
                      cells: dict[tuple[str, int], tuple[list[Any], dict]]) -> str:
    """单形态一张大表: 横轴=conc, 纵轴=19 项 + 4 项附加."""
    concs = sorted(c for (k, c) in cells if k == kind_tag)
    if not concs:
        return f"<div class='section'>{kind_label}: 无数据</div>"

    # 表头
    hdr = ['<tr><th style="text-align:left">指标</th><th style="text-align:left">单位</th>']
    for c in concs:
        hdr.append(f'<th class="conc">c{c}</th>')
    hdr.append("</tr>")
    header = "".join(hdr)

    # 19 项 SPEC
    body_rows = []
    for i, (name, unit, nd) in enumerate(SPEC):
        row = [f'<td class="metric">{name}</td>',
               f'<td class="unit">{unit or ""}</td>']
        for c in concs:
            vals, _fl = cells[(kind_tag, c)]
            v = vals[i] if i < len(vals) else None
            txt = _fmt(v, unit, nd)
            cls = ' class="na"' if v is None else ""
            if v is not None and name == "错误率":
                try:
                    fv = float(v)
                    if fv > 50:
                        cls = ' class="bad"'
                    elif fv > 5:
                        cls = ' class="warn"'
                except (TypeError, ValueError):
                    pass
            if v is not None and name == "平均 TTFT":
                try:
                    fv = float(v)
                    if fv > 5000:
                        cls = ' class="bad"'
                    elif fv > 2000:
                        cls = ' class="warn"'
                except (TypeError, ValueError):
                    pass
            row.append(f"<td{cls}>{txt}</td>")
        body_rows.append("<tr>" + "".join(row) + "</tr>")

    # 4 项附加
    extra_specs = [
        ("测试窗口 (s)",  "s",  lambda fl: fl.get("test_duration_s")),
        ("输入 tokens 平均", "tok", lambda fl: fl.get("avg_in_tokens")),
        ("输出 tokens 平均", "tok", lambda fl: fl.get("avg_out_tokens")),
        ("输出吞吐 (tok/s)", "tok/s", lambda fl: fl.get("tok_s")),
    ]
    extra_rows = []
    for label, unit, f in extra_specs:
        row = [f'<td class="metric">{label}</td>',
               f'<td class="unit">{unit}</td>']
        for c in concs:
            _, fl = cells[(kind_tag, c)]
            v = f(fl)
            if v is None:
                row.append('<td class="na">—</td>')
            elif isinstance(v, float):
                row.append(f"<td>{v:,.1f}</td>")
            else:
                row.append(f"<td>{v:,}</td>")
        extra_rows.append("<tr>" + "".join(row) + "</tr>")

    table = (f"<table><thead>{header}</thead>"
             f"<tbody>{''.join(body_rows)}{''.join(extra_rows)}</tbody></table>")
    return f'<div class="section">{kind_label} · {len(concs)} 档 · c{concs[0]}..c{concs[-1]}</div>{table}'


def render_one_model(model_key: str, model_label: str) -> str:
    # 1. 收集两形态
    tiers_by_kind = {}
    for kind_tag, _ in KINDS:
        sid = f"S-{model_key}-{kind_tag}-LIMIT"
        tiers_by_kind[kind_tag] = collect_tiers(sid)

    all_concs = build_conc_grid(tiers_by_kind)
    if not all_concs:
        return head(model_label) + f"<p style='color:#c00'>无数据</p>{FOOT}"

    # 2. 加载所有档 (避免每 cell 重复 IO)
    cells: dict[tuple[str, int], tuple[list[Any], dict]] = {}
    for kind_tag, tiers in tiers_by_kind.items():
        for conc, p in tiers.items():
            cells[(kind_tag, conc)] = load_metrics(p, kind_tag)

    # 3. DS + AGENT 各一张表
    ds_table = render_kind_table("WATER_DS",   "DS 形态 (single-turn prompts)", cells)
    ag_table = render_kind_table("WATER_AGENT", "AGENT 形态 (multi-turn agent loops)", cells)

    n_ds = sum(1 for k in cells if k[0] == "WATER_DS")
    n_ag = sum(1 for k in cells if k[0] == "WATER_AGENT")
    intro = (f'<div class="section">{n_ds + n_ag} 档总计 · DS {n_ds} 档 + AGENT {n_ag} 档 · '
             f'{len(SPEC)} 项指标 + 4 项附加</div>')

    return head(model_label) + intro + ds_table + '<hr style="margin:24px 0;border:none;border-top:1px solid #ddd">' + ag_table + FOOT


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for key, label in MODELS:
        html = render_one_model(key, label)
        out = OUT_DIR / f"water_report_{key}.html"
        out.write_text(html, encoding="utf-8")
        print(f"[write] {out}")


if __name__ == "__main__":
    main()
