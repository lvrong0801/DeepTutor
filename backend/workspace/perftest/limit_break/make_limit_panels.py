"""limit_break 每档独立 19 项性能面板生成器 (V2 改造: 支持历史档合并)

读 limit_break/results_limit_break/<SID-LIMIT>/c{conc}.json / agent_c{conc}.json,
**可选**合并 water_30_50_70_90/results_water_v2/<SID-V2>/ 老档位, 按 conc 升序
出一份完整面板, 每档一张 HTML 19 项全表.

合并规则:
- 老档 (-V2) 在前, 新档 (-LIMIT) 在后, 同 conc 时新档覆盖老档 (新档口径更全)
- AGENT 形态前缀 agent_c{n}.json, DS 形态前缀 c{n}.json (两边一致)
- 老档的 sweep_summary.json / logs/ / evalscope/ / _stray_shards/ 自动忽略

multi-key 档已先经 fill_multi_key_shards.py 填了 flat.lat_avg_ms 等 6 项,
这里所有档都是"零 — 缺失"状态(只要 evalscope 数据全, 就不是估算而是实测)。

使用方法 (跑完 limit_break + pull + fill 后):
  make_limit_panels.py                            # 只画新档 (老行为)
  make_limit_panels.py --with-history             # + water_v2 老档合并 (默认路径)
  make_limit_panels.py --history-dir <path>       # + 自定义老档路径
  make_limit_panels.py --out <path>               # 指定输出
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SWEEP = HERE.parent / "sweep"
sys.path.insert(0, str(SWEEP))
from prod_metrics_19 import SPEC, from_evalscope, from_agent  # noqa: E402

RESULTS_ROOT = HERE / "results_limit_break_20261117"
DEFAULT_HISTORY = HERE.parent / "water_30_50_70_90" / "results_water_v2"
DEFAULT_OUT = HERE / "out_20261117" / "limit_break_panels_all.html"

PLANS = [
    ("DS",       "WATER_DS"), ("DS",       "WATER_AGENT"),
    ("KIMI",     "WATER_DS"), ("KIMI",     "WATER_AGENT"),
    ("KIMI_PRO", "WATER_DS"), ("KIMI_PRO", "WATER_AGENT"),
]

# (model_key, kind) → (limit_sid, history_sid)
def sid_limit(mk: str, kind: str) -> str:
    return f"S-{mk}-{kind}-LIMIT"

def sid_history(mk: str, kind: str) -> str:
    return f"S-{mk}-{kind}-V2"


def _conc_of(path: Path) -> int | None:
    """从 c144.json / agent_c144.json 提取 conc, 解析失败返回 None."""
    stem = path.stem
    if stem.startswith("agent_c"):
        stem = stem[len("agent_c"):]
    elif stem.startswith("c"):
        stem = stem[1:]
    else:
        return None
    try:
        return int(stem)
    except ValueError:
        return None


def collect_tiers(directory: Path, kind: str) -> dict[int, Path]:
    """收集一档目录下所有 c*.json / agent_c*.json 按 conc 建档.
    过滤 _stray_shards/ sweep_summary.json logs/ evalscope/ 等非档位文件."""
    out: dict[int, Path] = {}
    if not directory.is_dir():
        return out
    # 兼容 V1 agent_c{n}.json 命名 + V2 c{n}.json 命名
    # AGENT 优先 agent_ 前缀 (老档), c{n}.json 兜底 (V2 新档)
    patterns = ["agent_c*.json", "c*.json"] if kind == "WATER_AGENT" else ["c*.json"]
    for pat in patterns:
        for fp in directory.glob(pat):
            conc = _conc_of(fp)
            if conc is None:
                continue
            # 同 conc 时, agent_c 优先 (V1) 覆盖 c 命名 (V2), 但若 c 命名是 V2 则后跑覆盖先跑
            out[conc] = fp
    return out


def render_tier_panel(model_key: str, kind: str, tier_json: Path, tag: str) -> str:
    """单档一张 19 项全表. tag 用于标识档位来源 (历史 / LIMIT / etc.)"""
    js = json.loads(tier_json.read_text(encoding="utf-8"))
    conc = int(js.get("concurrency") or js.get("conc"))
    steady = js.get("steady") or {}
    window = f"有效窗{steady.get('window_s', 0):g}秒（预热{steady.get('discard_s', 180):g}秒排除）" if not steady.get("insufficient_window") else "全窗（有效窗不足，禁止作 C* 判定）"
    label = f"{model_key} / {kind.replace('WATER_', '')} / c{conc} · {window}"
    if tag:
        label += f' <span class="tag tag-{tag.lower()}">{tag}</span>'

    fn = from_agent if kind == "WATER_AGENT" else from_evalscope
    vals = fn(dict(js, use_steady=True))

    rows_html = ""
    for (name, unit, dp), v in zip(SPEC, vals):
        if v is None:
            cells = "—"
        elif isinstance(v, float):
            cells = f"{v:.{dp}f}" if dp else f"{v:.0f}"
        else:
            cells = str(v)
        u = f" {unit}" if unit else ""
        rows_html += f'<tr><td>{name}</td><td class="v">{cells}{u}</td></tr>\n'

    return f"""
<section class="card">
  <h3>{label}</h3>
  <table class="num">
    <thead><tr><th>指标</th><th style="width:40%;">值</th></tr></thead>
    <tbody>{rows_html}</tbody>
  </table>
</section>"""


def render_head() -> str:
    return """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8"><title>limit_break 19 项性能面板</title>
<style>
  :root { --line:rgba(0,0,0,.12); --ink:#1d1d1f; --mut:#6e6e73; --b:#185FA5; --bg-blue:#E6F1FB;
          --bg-hist:#fdf6e8; --ink-hist:#7b6a4a; --bg-limit:#e8f5e8; --ink-limit:#3a6b3a; }
  *{box-sizing:border-box}
  body{font-family:"Microsoft YaHei","PingFang SC",sans-serif;max-width:980px;margin:0 auto;padding:22px 14px;font-size:13px;color:var(--ink);background:#f7f6f3;line-height:1.6}
  h1{font-size:20px;font-weight:600;margin-bottom:4px}
  .sub{font-size:12px;color:var(--mut);margin-bottom:18px}
  .card{background:#fff;border:.5px solid var(--line);border-radius:10px;padding:14px 16px;margin:14px 0}
  .card h3{font-size:14px;color:var(--b);margin:0 0 10px 0;font-weight:600;border-bottom:.5px solid #eee;padding-bottom:6px}
  table{width:100%;border-collapse:collapse;table-layout:fixed;font-size:12.5px}
  th,td{border:.5px solid var(--line);padding:5px 8px;text-align:left}
  th{background:var(--bg-blue);font-weight:600}
  td.v{text-align:right;font-variant-numeric:tabular-nums;color:var(--b);font-weight:600}
  .note{color:var(--mut);font-size:11.5px;margin-top:8px}
  .tag{display:inline-block;padding:1px 7px;border-radius:3px;font-size:11px;font-weight:600;margin-left:8px;vertical-align:middle}
  .tag-hist{background:var(--bg-hist);color:var(--ink-hist)}
  .tag-limit{background:var(--bg-limit);color:var(--ink-limit)}
</style></head><body>"""


def render_foot(history_used: bool) -> str:
    hist_note = ""
    if history_used:
        hist_note = """
历史档位 (带 <span class="tag tag-hist">HIST</span> 徽标) 来自 <code>water_30_50_70_90/results_water_v2/</code>,
与 limit_break 新档 (<span class="tag tag-limit">LIMIT</span>) 同 conc 时**以新档为准**,
因新档口径更全 (V2 自适应 + Grafana 服务端嵌入).
"""
    return f"""
<div class="note">
口径与生产平台监控面板一致(19 项)。生成速率 = 平均输出 tokens ÷ 端到端平均时延; 总吞吐 = 输入+输出 tokens ÷ 测试窗口。
multi-key 档 (KIMI c144/160/192 与 KIMI-AGENT c128/160/192) 的 lat_avg/p50/min/max/tok_s/kv 命中
已用 evalscope benchmark_data.db **shard 原始样本重合并** (路径 _merge_shards_fill6.py→fill_multi_key_shards.py), 非单 shard 估算值。
{hist_note}
</div>
</body></html>"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT, help=f"输出 HTML (default: {DEFAULT_OUT})")
    ap.add_argument("--with-history", action="store_true",
                    help=f"合并老档, 默认路径 {DEFAULT_HISTORY}")
    ap.add_argument("--history-dir", type=Path, default=None,
                    help="自定义老档根目录 (其下应是 S-*-V2/ 子目录)")
    ap.add_argument("--results-dir", type=Path, default=RESULTS_ROOT,
                    help=f"limit_break 结果根目录 (default: {RESULTS_ROOT})")
    args = ap.parse_args()

    history_root = args.history_dir or (DEFAULT_HISTORY if args.with_history or args.history_dir else None)

    if not args.results_dir.is_dir() and not history_root:
        print(f"[skip] {args.results_dir} 不存在, 先 pull_limit_results.py")
        return

    parts = [render_head()]
    title_suffix = "+ water_v2 历史档" if history_root else ""
    parts.append(f"<h1>limit_break 每档 19 项性能面板 {title_suffix}</h1>")
    subtitle = "三模型 × 两形态 × 全档位 · 数据源 results_limit_break"
    if history_root:
        subtitle += f" + {history_root.name}"
    subtitle += " · 全部为实测 (multi-key 档已做 shard-raw 合并)"
    parts.append(f'<div class="sub">{subtitle}</div>')

    total = 0
    summary_rows = []
    for model_key, kind in PLANS:
        # ── 1) 收集老档 (-V2) ──
        hist_tiers: dict[int, Path] = {}
        if history_root:
            hist_dir = history_root / sid_history(model_key, kind)
            hist_tiers = collect_tiers(hist_dir, kind)

        # ── 2) 收集新档 (-LIMIT) ──
        limit_dir = args.results_dir / sid_limit(model_key, kind)
        limit_tiers = collect_tiers(limit_dir, kind)

        # ── 3) 合并: 老档在前, 新档覆盖同 conc ──
        merged: dict[int, tuple[Path, str]] = {}   # conc → (path, tag)
        for c, p in sorted(hist_tiers.items()):
            merged[c] = (p, "HIST")
        for c, p in sorted(limit_tiers.items()):
            merged[c] = (p, "LIMIT")  # 新档覆盖老档同 conc

        if not merged:
            parts.append(f'<div class="card"><h3>{model_key}/{kind}</h3>'
                          f'<p style="color:#999">无数据 (老档 {len(hist_tiers)} 档, 新档 {len(limit_tiers)} 档)</p></div>')
            summary_rows.append((model_key, kind, len(hist_tiers), len(limit_tiers), 0))
            continue

        parts.append(f'<h2 style="font-size:16px;margin-top:18px;color:#444">'
                      f'{model_key} · {kind} '
                      f'<span style="font-weight:400;color:#999;font-size:12px">'
                      f'(老 {len(hist_tiers)} + 新 {len(limit_tiers)} = 合并 {len(merged)} 档)</span></h2>')
        for conc in sorted(merged):
            p, tag = merged[conc]
            parts.append(render_tier_panel(model_key, kind, p, tag))
            total += 1
        summary_rows.append((model_key, kind, len(hist_tiers), len(limit_tiers), len(merged)))

    parts.append(render_foot(history_used=bool(history_root)))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("\n".join(parts), encoding="utf-8")
    print(f"[write] {args.out}  (共 {total} 档)")
    print()
    print("档数明细:")
    print(f"  {'model':<6} {'kind':<13} {'hist':>5} {'limit':>6} {'merged':>7}")
    for mk, kd, h, l, m in summary_rows:
        print(f"  {mk:<6} {kd:<13} {h:>5} {l:>6} {m:>7}")


if __name__ == "__main__":
    main()
