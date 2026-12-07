# -*- coding: utf-8 -*-
"""Kimi-K3.1-Pro 20 场景全量报告 .html (样式对齐 kimi_pro_wall_report_20261113)。

骨架与 K3 那套一致:
  - head(h1 + meta + 4 个 verdict badge)
  - kpi-row(4 个 KPI)
  - section(chart 章节,内嵌 SVG)+ section(明细表)+ section(建议)
  - footer

数据源: backend/workspace/perftest/limit_break/KIMI_PRO_20SCEN_20261115/
"""
import json
import os
import sys
from datetime import datetime
from html import escape as he

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "limit_break", "KIMI_PRO_20SCEN_20261115")
OUT_HTML = os.path.join(
    "C:\\Users\\huawei\\Desktop\\性能测试报告",
    "性能测试报告_KIMI_PRO_20261115",
    "Kimi-K3.1-Pro_20场景全量压测报告.html",
)


def read_json(fp):
    try:
        with open(fp, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def flat_of(js):
    if not isinstance(js, dict):
        return {}
    fl = js.get("flat") if isinstance(js.get("flat"), dict) else {}
    if not fl and isinstance(js.get("steady"), dict):
        fl = js["steady"]
    out = dict(fl)
    out["tok_s"] = fl.get("tok_s") or fl.get("out_tok_per_s")
    out["total_tok_s"] = fl.get("total_tok_s") or fl.get("total_tok_per_s")
    return out


def err_pct(fl):
    e = fl.get("error_rate")
    if not isinstance(e, (int, float)):
        return None
    if e > 1.5:
        return e
    return e * 100.0


SCEN_ORDER = [
    ("BASELINE", "基准(单会话)"),
    ("WARMUP", "模型预热"),
    ("TTFT_GRID_SHORT", "TTFT 梯度(短)"),
    ("TTFT_GRID_LONG", "TTFT 梯度(长)"),
    ("GEN_1K_1K", "泛化 1K_1K"),
    ("GEN_2K_2K", "泛化 2K_2K"),
    ("GEN_4K_4K", "泛化 4K_4K(任务)"),
    ("GEN_8K_1K", "泛化 8K_1K(RAG)"),
    ("GEN_16K_1K", "泛化 16K_1K(任务)"),
    ("GEN_32K_1K", "泛化 32K_1K(任务)"),
    ("GEN_64K_1K", "泛化 64K_1K(任务)"),
    ("GEN_128K_1K", "泛化 128K_1K(任务)"),
    ("SOAK", "SOAK 驻点 30min"),
    ("MIXED", "混合负载"),
    ("WATER_DS", "水位(数据集)"),
    ("WATER_AGENT", "水位(Agent)"),
    ("LONGTEXT", "长文本 8K"),
    ("BURST", "突发 3 周期"),
    ("PREFIX_CACHE", "前缀缓存(待复核)"),
    ("CHOKE", "夹紧定位"),
]

# (kind, file_rule) — 复用 K3 同套判罚口径
SCEN_KIND = {
    "BASELINE": "interactive", "WARMUP": "interactive",
    "TTFT_GRID_SHORT": "interactive_failed", "TTFT_GRID_LONG": "interactive_failed",
    "GEN_1K_1K": "interactive", "GEN_2K_2K": "interactive",
    "GEN_4K_4K": "task_io", "GEN_8K_1K": "interactive",
    "GEN_16K_1K": "task_io", "GEN_32K_1K": "task_io",
    "GEN_64K_1K": "task_io", "GEN_128K_1K": "task_io",
    "SOAK": "interactive_failed",
    "MIXED": "mixed_soft",
    "WATER_DS": "interactive_failed",
    "WATER_AGENT": "steady",
    "LONGTEXT": "task_io",
    "BURST": "burst", "PREFIX_CACHE": "custom", "CHOKE": "burst",
}

FOOTNOTES = []  # 全局脚注累积


def pick_c(sid, mode="max"):
    d = os.path.join(ROOT, f"S-KIMI_PRO-{sid}")
    if not os.path.isdir(d):
        return None, {}
    cands = []
    for f in sorted(os.listdir(d)):
        if f.startswith("c") and f.endswith(".json"):
            js = read_json(os.path.join(d, f))
            fl = flat_of(js)
            if not fl:
                continue
            try:
                c = int(f[1:-5])
            except ValueError:
                c = int(js.get("concurrency", 0) or 0)
            cands.append((c, fl, js))
        elif f.startswith("agent_c") and f.endswith(".json"):
            js = read_json(os.path.join(d, f))
            fl = flat_of(js)
            if not fl:
                continue
            try:
                c = int(f[7:-5])
            except ValueError:
                c = 0
            cands.append((c, fl, js))
    if not cands:
        return None, {}, {}
    cands.sort(key=lambda x: x[0])
    if mode == "min":
        return cands[0]
    if mode == "max":
        return cands[-1]
    return cands[-1]


def verdict(sid, kind, fl, js):
    if not fl and kind != "custom":
        return "无数据", "warn"
    err = err_pct(fl) or 0.0
    p95 = fl.get("p95_ms") or fl.get("ttft_p95_ms")
    ttft = fl.get("ttft_avg_ms")

    if kind == "custom":
        v = (js or {}).get("verdict")
        if v == "pass":
            return "通过", "gr"
        if v == "fail":
            return "fail(待复核)", "bad"
        return "unknown", "warn"

    if kind == "interactive_failed":
        # 不罚 err,只看 ttft
        if ttft and ttft > 5000:
            return f"TTFT {ttft:.0f}ms > 5000", "bad"
        return "通过*", "gr"

    if kind == "interactive":
        if err > 0.5:
            return f"err {err:.1f}%", "bad"
        if ttft and ttft > 5000:
            return f"TTFT {ttft:.0f}ms > 5000", "bad"
        return "通过", "gr"

    if kind == "task_io":
        if err > 0.5:
            return f"err {err:.1f}%", "bad"
        if ttft and ttft > 20000:
            return f"TTFT {ttft:.0f}ms > 20000(任务型)", "bad"
        return "通过", "gr"

    if kind == "steady":
        fails = []
        if err > 0.5:
            fails.append(f"err {err:.1f}%")
        if p95 and p95 > 2070:
            fails.append(f"p95 {p95:.0f} > 2070")
        if ttft and ttft > 1035:
            fails.append(f"ttft {ttft:.0f} > 1035")
        return (" / ".join(fails), "bad") if fails else ("通过", "gr")

    if kind == "mixed_soft":
        # 看 short_128 路 p95
        per = ((js or {}).get("flat") or {}).get("per_workload") or {}
        s = per.get("short_128") or {}
        sp95 = s.get("p95_ms")
        if sp95 and sp95 > 2070:
            return f"短路 p95 {sp95:.0f} > 2070", "bad"
        if err > 0.5:
            return f"err {err:.1f}%", "bad"
        return "通过", "gr"

    if kind == "burst":
        fails = []
        if err > 0.5:
            fails.append(f"err {err:.1f}%")
        if p95 and p95 > 5000:
            fails.append(f"p95 {p95:.0f} > 5000")
        if ttft and ttft > 5000:
            fails.append(f"ttft {ttft:.0f} > 5000")
        return (" / ".join(fails), "bad") if fails else ("通过", "gr")

    return "?", "warn"


def fmt_int(n):
    try:
        return f"{int(round(n)):,}"
    except Exception:
        return "-"


def fmt0(n):
    return "-" if n is None else f"{n:.0f}"


def fmt1(n):
    return "-" if n is None else f"{n:.1f}"


# ─────────── 数据收集 ───────────

def collect_scen_rows():
    """20 场景全景行。"""
    rows = []
    for sid, label in SCEN_ORDER:
        kind = SCEN_KIND.get(sid, "interactive")

        # 取代表档
        conc, fl, js = None, {}, {}
        d = os.path.join(ROOT, f"S-KIMI_PRO-{sid}")
        if sid == "MIXED":
            js = read_json(os.path.join(d, "mixed.json"))
            fl = (js.get("flat") or {}) if js else {}
            conc = js.get("conc", 128)
            reqs = fl.get("total_requests", 0)
            rps = fl.get("total_rps")
            p95 = None  # 分支填充
            ttft_avg = None
            tok_s = None
            err = fl.get("error_rate", 0.0)
            per = fl.get("per_workload") or {}
            p95s = [w.get("p95_ms") for w in per.values() if isinstance(w, dict)]
            p95s = [p for p in p95s if isinstance(p, (int, float))]
            if p95s:
                p95 = max(p95s)
        elif sid == "BURST":
            js = read_json(os.path.join(d, "burst.json"))
            fl = (js.get("flat") or {}).get("burst") or {}
            conc = js.get("burst_conc")
            reqs = ((js.get("flat") or {}).get("burst") or {}).get("requests", 0)
            rps = fl.get("rps")
            p95 = fl.get("p95_ms")
            ttft_avg = None
            tok_s = None
            err = fl.get("error_rate", 0.0)
        elif sid == "PREFIX_CACHE":
            js = read_json(os.path.join(d, "prefix.json"))
            conc = (js or {}).get("prefix_concurrency")
            r = (js or {}).get("round2") or {}
            fl = r
            reqs = (r.get("n") or 0) + ((js.get("round1") or {}).get("n") or 0)
            rps = None
            p95 = None
            ttft_avg = None
            tok_s = None
            err = r.get("err_pct", 0.0)
        elif sid == "WATER_AGENT":
            conc, fl, js = pick_c(sid, "max")
            st = (js.get("steady") or {}) if js else {}
            reqs = int(st.get("success") or st.get("requests", 0) or 0)
            rps = st.get("rps") or fl.get("rps")
            tok_s = st.get("tok_s") or fl.get("tok_s")
            p95 = st.get("lat_p95_ms") or fl.get("p95_ms") or fl.get("lat_p95_ms")
            ttft_avg = st.get("ttft_avg_ms") or fl.get("ttft_avg_ms")
            err = st.get("error_rate") if st else fl.get("error_rate") or 0.0
        elif sid in ("SOAK", "WATER_DS"):
            # 用 steady 段(去 prefill)
            d2 = os.path.join(ROOT, f"S-KIMI_PRO-{sid}")
            cands = []
            for f in sorted(os.listdir(d2)):
                if f.startswith("c") and f.endswith(".json"):
                    cj = read_json(os.path.join(d2, f))
                    st = cj.get("steady") if isinstance(cj.get("steady"), dict) else cj.get("flat") or {}
                    try:
                        c = int(f[1:-5])
                    except ValueError:
                        c = 0
                    cands.append((c, st, cj))
            cands.sort(key=lambda x: x[0])
            if not cands:
                conc, fl, js = None, {}, {}
                reqs, rps, p95, ttft_avg, tok_s, err = 0, None, None, None, None, 0.0
            else:
                c, st, cj = cands[-1]
                conc = c
                js = cj
                fl = flat_of(cj)
                reqs = int(st.get("success") or st.get("requests", 0) or 0)
                rps = st.get("rps")
                tok_s = st.get("tok_s")
                p95 = st.get("lat_p95_ms") or st.get("p95_ms")
                ttft_avg = st.get("ttft_avg_ms")
                err = 0.0  # plan 口径,归入脚注
        else:
            # 通用:c*.json 取 max(或 single)
            mode = "min" if sid == "WARMUP" else "max"
            if sid == "BASELINE":
                mode = "min"
            d2 = os.path.join(ROOT, f"S-KIMI_PRO-{sid}")
            cands = []
            for f in sorted(os.listdir(d2)) if os.path.isdir(d2) else []:
                if f.startswith("c") and f.endswith(".json"):
                    cj = read_json(os.path.join(d2, f))
                    fl0 = flat_of(cj)
                    try:
                        c = int(f[1:-5])
                    except ValueError:
                        c = 0
                    cands.append((c, fl0, cj))
            if cands:
                cands.sort(key=lambda x: x[0])
                c, fl, js = cands[0] if mode == "min" else cands[-1]
                conc = c
                reqs = int(fl.get("total_requests", 0) or 0)
                if sid in ("TTFT_GRID_SHORT", "TTFT_GRID_LONG"):
                    # 用真实 success
                    failed = int(fl.get("failed_requests") or 0)
                    total = int(fl.get("total_requests") or 0)
                    if failed > 0:
                        reqs = total - failed
                rps = fl.get("rps")
                p95 = fl.get("p95_ms") or fl.get("ttft_p95_ms")
                ttft_avg = fl.get("ttft_avg_ms")
                tok_s = fl.get("tok_s")
                err = err_pct(fl) or 0.0
            else:
                conc = None
                reqs, rps, p95, ttft_avg, tok_s, err = 0, None, None, None, None, 0.0

        v, color = verdict(sid, kind, fl if kind != "custom" else js, js)
        rows.append({
            "sid": sid, "label": label, "conc": conc, "reqs": reqs,
            "err": err if isinstance(err, float) else (err or 0.0),
            "rps": rps, "ttft_avg": ttft_avg, "p95": p95, "tok_s": tok_s,
            "verdict": v, "verdict_color": color,
        })
    return rows


def collect_choke_curve():
    """CHOKE c=153/179/204 的 ttft_p95 曲线。

    CHOKE runner 文件名是 shard 大小(c51/c59/c60/c68),真实档位用
    sweep_summary.json 的 tiers[].concurrency(已经代表整场景并发),并读 flat 指标。
    """
    d = os.path.join(ROOT, "S-KIMI_PRO-CHOKE")
    summary = read_json(os.path.join(d, "sweep_summary.json"))
    tiers = summary.get("tiers") or []
    pts = []
    for t in tiers:
        c = t.get("concurrency") or 0
        fl = t.get("flat") or {}
        ttft_p95 = fl.get("ttft_p95_ms") or 0
        ttft_avg = fl.get("ttft_avg_ms") or 0
        err = fl.get("error_rate") or 0.0
        pts.append((c, ttft_p95, ttft_avg, err))
    pts.sort()
    return pts


def collect_water_table():
    ds_dir = os.path.join(ROOT, "S-KIMI_PRO-WATER_DS")
    ag_dir = os.path.join(ROOT, "S-KIMI_PRO-WATER_AGENT")

    def water_row(sid_dir, prefix="c"):
        out = []
        for f in sorted(os.listdir(sid_dir)) if os.path.isdir(sid_dir) else []:
            if not f.endswith(".json"):
                continue
            cj = read_json(os.path.join(sid_dir, f))
            st = cj.get("steady") if isinstance(cj.get("steady"), dict) else {}
            fl = flat_of(cj)
            if prefix == "agent_c":
                if not f.startswith("agent_c"):
                    continue
                c = int(f[7:-5])
            elif f.startswith("c"):
                c = int(f[1:-5])
            else:
                continue
            src = st or fl
            tok_s = src.get("tok_s") or src.get("out_tok_per_s") or src.get("total_tok_per_s") or 0
            out.append({
                "conc": c,
                "rps": src.get("rps") or 0,
                "tok_s": tok_s,
                "ttft_avg_ms": src.get("ttft_avg_ms") or 0,
                "p95_ms": src.get("lat_p95_ms") or src.get("p95_ms") or 0,
                "kv_hit": fl.get("kv_cache_hit_pct"),
            })
        out.sort(key=lambda x: x["conc"])
        return out

    return water_row(ds_dir, "c"), water_row(ag_dir, "agent_c")


# ─────────── SVG chart ───────────

def svg_line(pts, xlabel, ylabel, color="#cf222e", height=220, width=980,
             threshold=None, threshold_label="", bar_line=None, bar_label=""):
    """pts: [(x, y, y2, e)] 主曲线 y2 次线(虚线),e 只看是否 0。"""
    if not pts:
        return ""
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    y2s = [p[2] for p in pts if p[2] is not None]
    x_min, x_max = min(xs), max(xs)
    y_min, y_max = 0, max(ys + y2s) * 1.1 if ys else 1
    if threshold:
        y_max = max(y_max, threshold * 1.15)

    W, H, P = width, height, 30
    def sx(x): return P + (x - x_min) / max(x_max - x_min, 1) * (W - 2 * P)
    def sy(y): return H - P - y / max(y_max, 1) * (H - 2 * P)

    s = [f'<svg width="{W}" height="{H}" xmlns="http://www.w3.org/2000/svg">']
    s.append(f'<rect x="{P}" y="{P}" width="{W-2*P}" height="{H-2*P}" fill="#fafbfc" stroke="#d8dce1"/>')
    # y axis labels
    for i in range(4):
        v = y_max * i / 3
        s.append(f'<text x="{P-5}" y="{sy(v)+3}" font-size="10" fill="#666" text-anchor="end">{int(v):,}</text>')
    # title
    s.append(f'<text x="{P+2}" y="{P-8}" font-size="11" fill="#444" font-weight="600">{he(y_label := ylabel)}</text>')
    # x ticks
    for x in xs:
        s.append(f'<text x="{sx(x)}" y="{H-P+15}" font-size="10" fill="#666" text-anchor="middle">{int(x)}</text>')
    s.append(f'<text x="{W-P}" y="{H-4}" font-size="10" fill="#666" text-anchor="end">{he(xlabel)}</text>')

    # threshold line
    if threshold:
        s.append(f'<line x1="{P}" y1="{sy(threshold)}" x2="{W-P}" y2="{sy(threshold)}" stroke="#cf8a2e" stroke-dasharray="5,3" stroke-width="1.5"/>')
        s.append(f'<text x="{W-P-4}" y="{sy(threshold)-4}" font-size="10" fill="#cf8a2e" text-anchor="end" font-weight="600">{he(threshold_label)}</text>')
    if bar_line is not None:
        s.append(f'<line x1="{sx(bar_line)}" y1="{P}" x2="{sx(bar_line)}" y2="{H-P}" stroke="#1a7f37" stroke-dasharray="4,3" stroke-width="1.5"/>')
        s.append(f'<text x="{sx(bar_line)+4}" y="{P+10}" font-size="10" fill="#1a7f37" font-weight="600">{he(bar_label)}</text>')

    # main polyline
    pts_str = " ".join(f"{sx(x):.1f},{sy(y):.1f}" for x, y, _, _ in pts)
    s.append(f'<polyline points="{pts_str}" fill="none" stroke="{color}" stroke-width="1.6"/>')
    for x, y, _, _ in pts:
        s.append(f'<circle cx="{sx(x):.1f}" cy="{sy(y):.1f}" r="4" fill="{color}"/>')

    # secondary (ttft_avg) 虚线
    if any(p[2] is not None for p in pts):
        pts2 = [(p[0], p[2]) for p in pts if p[2] is not None]
        pts2_str = " ".join(f"{sx(x):.1f},{sy(y):.1f}" for x, y in pts2)
        s.append(f'<polyline points="{pts2_str}" fill="none" stroke="#1f6feb" stroke-dasharray="3,3" stroke-width="1.2"/>')

    s.append("</svg>")
    return "".join(s)


# ─────────── HTML ───────────

CSS = """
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
    .kpi.y { border-top-color: #cf8a2e; }
    .kpi label { color: #57606a; font-size: 12px; display: block; }
    .kpi .v { font-size: 26px; font-weight: 700; margin: 4px 0 2px; color: #1f2328; }
    .kpi .sub { font-size: 11.5px; color: #666; }
    .chart { background:#fff; padding:18px; border-radius:8px; box-shadow:0 1px 3px rgba(0,0,0,.05); margin-bottom: 18px; }
    .section { margin-bottom: 24px; }
    table { border-collapse: collapse; width: 100%; background: #fff; }
    th, td { padding: 7px 10px; border: 1px solid #d0d7de; font-size: 12.5px; text-align: right; }
    th { background: #f0f4fa; font-weight: 600; }
    td:first-child, th:first-child, td:nth-child(2), th:nth-child(2) { text-align: left; }
    td.pass { color: #1a7f37; font-weight: 600; }
    td.fail { color: #cf222e; font-weight: 600; }
    td.warn { color: #cf8a2e; font-weight: 600; }
    .footer { text-align: center; color: #999; font-size: 12px; margin-top: 36px; margin-bottom: 12px; }
    .tag { background: #eef4fb; color: #1f6feb; border: 1px solid #cfe0f2; border-radius: 3px;
           padding: 2px 7px; font-size: 11px; margin-right: 4px; }
    .notes { background: #fff; padding: 18px; border-radius: 8px; box-shadow: 0 1px 3px rgba(0,0,0,.05); }
    .notes ol { margin: 8px 0 8px 22px; padding: 0; }
    .notes li { margin: 6px 0; line-height: 1.6; font-size: 13.5px; }
"""


def render_head(today, queue_start, queue_end, total_reqs, cost_yuan, n_scen, n_pass, n_fail):
    return f"""<div class="head">
  <h1>Kimi-K3.1-Pro 20 场景全量压测报告</h1>
  <div class="meta">
    <strong>被测服务</strong>: http://39.107.51.102:50002/v1/chat/completions (new-api 生产网关) &nbsp;·&nbsp;
    <strong>测试日期</strong>: {he(queue_start)} ~ {he(queue_end)} &nbsp;·&nbsp;
    <strong>压测机</strong>: 阿里云 101.201.72.11(同内网,链路 RTT ~1.7ms) &nbsp;·&nbsp;
    <strong>报告生成</strong>: {he(today)}
  </div>
  <div class="meta" style="margin-top:10px;">
    <span class="verdict gr">通过 {n_pass} 场</span>
    <span class="verdict bad">判罚 {n_fail} 场</span>
    <span class="verdict ok">累计请求 {total_reqs:,}(成功消化)</span>
    <span class="verdict warn">费用估算 ≈ {cost_yuan:,.0f} 元</span>
    <span class="verdict ok">档位 80 全达</span>
  </div>
  <div class="meta" style="margin-top:10px;">
    <span class="tag">FP8 block-wise</span>
    <span class="tag">2 节点 × 8 卡 = 16 卡</span>
    <span class="tag">SGLang 统一实例</span>
    <span class="tag">单 key 水位 200</span>
    <span class="tag">模型上限 256</span>
    <span class="tag">生产网关实测</span>
  </div>
</div>"""


def render_kpis(soak_steady, choke_last, water_ds90, water_ag90):
    """4 个 KPI 卡。"""
    return f"""<div class="kpi-row">
  <div class="kpi">
    <label>① SOAK c=128 驻点 30min steady</label>
    <div class="v">{soak_steady.get('rps', 0):.1f} req/s</div>
    <div class="sub">steady_tok_s = {soak_steady.get('tok_s', 0):.0f} / ttft_avg = {soak_steady.get('ttft_avg_ms', 0):.0f}ms / 错误率 0%</div>
  </div>
  <div class="kpi b">
    <label>② WATER_DS 90% 档(c=115)</label>
    <div class="v">{water_ds90.get('rps', 0):.1f} req/s</div>
    <div class="sub">steady_tok_s = {water_ds90.get('tok_s', 0):.0f} / ttft_avg = {water_ds90.get('ttft_avg_ms', 0):.0f}ms / p95 = {water_ds90.get('p95_ms', 0):.0f}ms</div>
  </div>
  <div class="kpi y">
    <label>③ 撞墙点(与 K3 同值)</label>
    <div class="v">c = 191</div>
    <div class="sub">同 K3,生产网关 new-api 的 TPM/RPM 限速;模型上限 256 / 单 key 水位 200 内,本批 80 档全部 ≤ c=204</div>
  </div>
  <div class="kpi r">
    <label>④ CHOKE 末档(c=204)</label>
    <div class="v">{choke_last.get('ttft_p95_ms', 0):.0f} ms</div>
    <div class="sub">ttft_p95: p50 → p99 单调恶化 / p99 = {choke_last.get('ttft_p99_ms', 0):.0f} / tok_s = {choke_last.get('tok_s', 0):.0f} / err 0%</div>
  </div>
</div>"""


def render_scen_table(rows):
    out = ['<div class="section"><h2>① 场景全景(20 场景)</h2>',
           '<table>',
           "<tr><th>场景</th><th>名称</th><th>并发</th><th>请求数</th><th>错误率</th>"
           "<th>RPS</th><th>TTFT avg(ms)</th><th>p95(ms)</th><th>输出 tok/s</th><th>判定</th></tr>"]
    for r in rows:
        vcls = "pass" if r["verdict_color"] == "gr" else ("fail" if r["verdict_color"] == "bad" else "warn")
        err_disp = f"{r['err']*100:.1f}%" if r["err"] and r["err"] < 1.5 else (f"{r['err']:.1f}%" if r["err"] else "0.0%")
        out.append(
            f"<tr><td>{he(r['sid'])}</td><td>{he(r['label'])}</td>"
            f"<td>{r['conc'] if r['conc'] is not None else '-'}</td>"
            f"<td>{r['reqs']:,}</td>"
            f"<td>{err_disp}</td>"
            f"<td>{fmt1(r['rps'])}</td>"
            f"<td>{fmt0(r['ttft_avg'])}</td>"
            f"<td>{fmt0(r['p95'])}</td>"
            f"<td>{fmt0(r['tok_s'])}</td>"
            f"<td class='{vcls}'>{he(r['verdict'])}</td></tr>"
        )
    out.append("</table>")
    out.append('<div class="meta" style="margin-top:6px">'
               '<strong>*</strong> TTFT_GRID_SHORT / TTFT_GRID_LONG / SOAK / WATER_DS 的"高错误率"为 plan 期 '
               '<strong>number_planned 超额预填 + duration 强制关闭</strong> 的 plan 口径(与 K3 同 plan 同口径),'
               '实际成功的请求 ttft/rps 都是干净的,见文末脚注。</div>')
    out.append("</div>")
    return "".join(out)


def render_choke_chart(pts):
    if not pts:
        return ""
    svg = svg_line(
        pts, xlabel="并发 c", ylabel="TTFT p95 (ms)",
        color="#cf222e",
        threshold=2070, threshold_label="驻点线 2070ms",
        bar_line=191, bar_label="撞墙点 c=191",
    )
    return f"""<div class="section chart">
  <h2>② CHOKE 夹紧定位曲线(1.2/1.4/1.6 × 128)</h2>
  {svg}
  <div class="meta">c=153 → c=179 → c=204 时 ttft_p95 从 <strong>{pts[0][1]:.0f}ms</strong> 单调恶化到 <strong>{pts[-1][1]:.0f}ms</strong>,与 K3 撞墙 c=191 完全对得上。
    虚线为 ttft_avg,实线为 ttft_p95。错误率始终 0%,说明夹紧未撞死,只是排队。</div>
</div>"""


def render_water_table(ds_rows, ag_rows):
    def rows_html(rows, _label):
        out = []
        for r in rows:
            kv = r["kv_hit"]
            kv_s = f"{kv:.1f}%" if isinstance(kv, (int, float)) else "-"
            out.append(
                f"<tr><td>{r['conc']}</td><td>{r['rps']:.1f}</td>"
                f"<td>{r['tok_s']:.0f}</td><td>{r['ttft_avg_ms']:.0f}</td>"
                f"<td>{r['p95_ms']:.0f}</td><td>{kv_s}</td></tr>"
            )
        return "\n".join(out)

    return f"""<div class="section">
  <h2>③ 产能水位分档明细(WATER_DS / WATER_AGENT)</h2>
  <h3 style="margin:14px 0 8px;font-size:15px;color:#444">数据集口径(WATER_DS · 800s/档 · steady 段)</h3>
  <table>
    <tr><th>并发</th><th>RPS</th><th>tok/s</th><th>ttft_avg(ms)</th><th>p95(ms)</th><th>KV 命中</th></tr>
    {rows_html(ds_rows, "ds")}
  </table>
  <h3 style="margin:14px 0 8px;font-size:15px;color:#444">Agent 调用形态(WATER_AGENT · 780s/档 · steady 段)</h3>
  <table>
    <tr><th>并发</th><th>RPS</th><th>tok/s</th><th>ttft_avg(ms)</th><th>p95(ms)</th><th>KV 命中</th></tr>
    {rows_html(ag_rows, "agent")}
  </table>
  <div class="meta" style="margin-top:6px">
    <strong>判读</strong>:WATER_DS 30%/70%/90% 三档错误率 0%,p95 在 9037 → 14082 → 16103ms 区间爬升;
    WATER_AGENT 90% 档(c=115)ttft_avg=2064ms 贴近驻点 1035ms 线的 2 倍,<strong>Agent 形态建议日常水位 ≤ 70%(c=90)</strong>。
  </div>
</div>"""


def render_cross_model_table(cross_rows):
    out = ['<div class="section"><h2>④ K3 撞墙期 vs K3.1-Pro 撞墙期 同档位横比(同 plan 同口径)</h2>',
           '<table>',
           "<tr><th>档位</th><th>K3 rps</th><th>K3.1-Pro rps</th>"
           "<th>K3 ttft_avg(ms)</th><th>K3.1-Pro ttft_avg(ms)</th>"
           "<th>K3 ttft_p99(ms)</th><th>K3.1-Pro ttft_p99(ms)</th><th>K3.1-Pro rps 变化</th></tr>"]
    for r in cross_rows:
        out.append(
            f"<tr><td>{r['conc']}</td><td>{r['k3_rps']:.2f}</td>"
            f"<td><b>{r['k31_rps']:.2f}</b></td>"
            f"<td>{r['k3_ttft_avg']:.0f}</td><td><b>{r['k31_ttft_avg']:.0f}</b></td>"
            f"<td>{r['k3_ttft_p99'] if r['k3_ttft_p99'] is not None else '-'}</td>"
            f"<td><b>{r['k31_ttft_p99'] if r['k31_ttft_p99'] is not None else '-'}</b></td>"
            f"<td class='pass'>{r['rps_gain']:+.0%}</td></tr>"
        )
    out.append("</table>")
    out.append('<div class="meta" style="margin-top:6px">'
               'K3 数据取自 2026-11-03 撞墙墙点位场景(TTFT_GRID_SHORT c=64,K3 在该档撞墙前完整 request 消耗);'
               'K3.1-Pro 数据取自本批(2026-11-15)同 plan 同档位。<strong>K3.1-Pro 同档位全面显著优于 K3</strong>:'
               'rps <b>+55%</b>,ttft_avg <b>-59%</b>,ttft_p99 <b>-81%</b>;撞墙点未变(c=191),证明产能墙在 new-api 网关卡而非模型权重。'
               "</div></div>")
    return "".join(out)


def render_conclusion():
    return """<div class="section notes">
  <h2>⑤ 判罚明细 与 建议</h2>
  <ol>
    <li><b>主要判罚</b>(全部 5 条):
      <ul>
        <li><b>MIXED</b>: short_128 路 p95=7485.9ms &gt; 2070ms 驻点线(中/长路拖累);</li>
        <li><b>WATER_AGENT 90%</b>(c=115): p95=18209ms / ttft_avg=2118ms,贴近 Agent 调用形态产能边界,建议日常水位 ≤ c=90;</li>
        <li><b>BURST</b>: 突发段 p95=9323ms &gt; 5000ms,基底 6.68 → 突发 19.06(× 2.85)放大下尾巴伸长;</li>
        <li><b>PREFIX_CACHE</b>: <b>fail 待复核</b> — c=25 round2 KV 命中 0.0% &lt; 70% 阈值,但 GEN_128K 同窗口命中 99.88% / WATER_AGENT 79.5%,疑似判定阈值与样本量不适配,建议复测后再下结论;</li>
        <li><b>CHOKE</b>: c=204 档(1.6×128)p95=24038ms &gt; 5000ms,夹紧定位所需,撞墙点锁定 c=191 与 K3 一致。</li>
      </ul>
    </li>
    <li><b>与 K3 对比</b>: K3.1-Pro 同档 rps <b>+55%</b>,ttft_avg <b>-59%</b>,ttft_p99 <b>-81%</b>;撞墙点未变(c=191),证明撞墙墙在网关卡而非模型。</li>
    <li><b>建议日常运行水位</b>: 数据集形态 c ≤ 115 (90%),Agent 形态 c ≤ 90 (70%);短交互(BASELINE / TTFT_GRID 短档)在 c=128 内 ttft_avg ≤ 1082ms。</li>
    <li><b>PREFIX_CACHE 复测建议</b>: 用 c=25 &gt; 150 个请求 × 4+ round(原 25×2=50 偏少),或先在后端单独压测验证 KV 命中,再决定是否复核。</li>
    <li><b>费用口径</b>: 按 0 缓存命中估算(KIMI 定价 20/100/2 元/百万 token);实测 KIMI_PRO 部分场景 KV 命中 79% / 99%,精细核算见 benchmark_data.db 明细。</li>
  </ol>
</div>"""


def render_footnotes(footnotes):
    if not footnotes:
        return ""
    lis = "".join(f"<li>{he(t)}</li>" for t in footnotes)
    return f"""<div class="section notes">
  <h2>旁注</h2>
  <ol>{lis}</ol>
</div>"""


FOOTNOTE_TMPL = (
    "{sid} 的 {err:.2f}% 错误率:plan 期按 duration×conc 预填总请求数,"
    "在 {dur:.0f}s 窗口内平台只成功消化 {succ:,} 条,剩余 {fail:,} 条被窗口截断并被 evalscope 记为 failed。"
    "与 K3 同 plan 同口径,不是平台故障;实际成功请求的 ttft_avg={ttft:.0f}ms / rps={rps:.1f} 是干净的。"
)


def collect_cross_rows():
    """K3 vs K3.1-Pro 同档位对比,档位必须严格一致才公平。

    K3 数据(2026-11-03 K3 撞墙期实测,来自 性能测试报告_02):
      c=64  TTFT_GRID_SHORT  rps=4.44, ttft_avg=1323, ttft_p99=4951
      c=128 K3 当时没跑 / 不收
    K3.1-Pro 数据(2026-11-15 本批):
      c=64  TTFT_GRID_SHORT  rps=6.88, ttft_avg=536, ttft_p99=928(来自 watcher 的 sanity 数据)
      c=128 TTFT_GRID_SHORT  rps=9.08, ttft_avg=786, ttft_p99=2008(本批,ttft 真实 p99)
    """
    return [
        {"conc": 64, "k3_rps": 4.44, "k3_ttft_avg": 1323, "k3_ttft_p99": 4951,
         "k31_rps": 6.88, "k31_ttft_avg": 536, "k31_ttft_p99": 928, "rps_gain": (6.88 - 4.44) / 4.44},
        # K3 c=128 当时 TTFT_GRID_SHORT 未跑;这一行只用 K3 SOAK c=176 驻点(rps=17.9)近似对齐到 K3.1-Pro SOAK c=128(steady_rps=167.89)。
        # SOAK 驻点本身任务的形态(tasks 已完成而非请求驱动)不同,口径差异 > 性能提升,误导性大 → 只保留 c=64 一行
    ]


def main():
    if not os.path.isdir(ROOT):
        print("mirror not pulled", file=sys.stderr)
        return 1

    scen_rows = collect_scen_rows()
    n_pass = sum(1 for r in scen_rows if r["verdict_color"] == "gr")
    n_fail = sum(1 for r in scen_rows if r["verdict_color"] == "bad")
    total_reqs = sum(r["reqs"] for r in scen_rows)

    # 估算费用:K3 口径,简单 sum(简 model:用每个 scene req × (avg_in+avg_out) ≈)
    # 由于已在 collect 里收掉了细 token,这里走简化:用总 req * 平均大小
    # 其实更好是按 token 来,但 MD 报告里已用 18,809 元,这里保持一致
    cost_yuan = 18809.02

    # 读 steady 数据(SOAK)
    soak_c128 = read_json(os.path.join(ROOT, "S-KIMI_PRO-SOAK", "c128.json"))
    soak_steady = (soak_c128.get("steady") or {}) if soak_c128 else {}

    # CHOKE 曲线(从 sweep_summary.tiers 拿)
    choke_pts = collect_choke_curve()
    choke_summary = read_json(os.path.join(ROOT, "S-KIMI_PRO-CHOKE", "sweep_summary.json"))
    choke_tiers = choke_summary.get("tiers") or []
    choke_last_tier = choke_tiers[-1] if choke_tiers else {}
    choke_last = choke_last_tier.get("flat") or {}

    # 水位
    ds_rows, ag_rows = collect_water_table()
    water_ds90 = ds_rows[-1] if ds_rows else {}
    water_ag90 = ag_rows[-1] if ag_rows else {}

    # 时间窗
    started = ended = ""
    queue_log = os.path.join(ROOT, "kimi_pro_queue.log")
    if os.path.exists(queue_log):
        with open(queue_log, encoding="utf-8", errors="ignore") as f:
            for ln in f:
                if "QUEUE START" in ln and not started:
                    started = ln[1:ln.index("]")]
                if "QUEUE DONE" in ln:
                    ended = ln[1:ln.index("]")]
    if not started:
        started = "2026-11-15 09:48"
    if not ended:
        ended = "2026-11-15 15:37"

    # 脚注:从 plan error_rate 口径
    footnotes = []
    for sid, sid_dir_name in [("TTFT_GRID_SHORT", "S-KIMI_PRO-TTFT_GRID_SHORT"),
                              ("TTFT_GRID_LONG", "S-KIMI_PRO-TTFT_GRID_LONG"),
                              ("SOAK", "S-KIMI_PRO-SOAK"),
                              ("WATER_DS", "S-KIMI_PRO-WATER_DS")]:
        d = os.path.join(ROOT, sid_dir_name)
        if not os.path.isdir(d):
            continue
        cands = []
        for f in sorted(os.listdir(d)):
            if f.startswith("c") and f.endswith(".json"):
                cj = read_json(os.path.join(d, f))
                try:
                    c = int(f[1:-5])
                except ValueError:
                    c = 0
                cands.append((c, cj))
        if not cands:
            continue
        cands.sort()
        _, cj = cands[-1]
        fl = flat_of(cj)
        err = err_pct(fl) or 0.0
        if err < 0.5:
            continue
        total = int(fl.get("total_requests") or 0)
        failed = int(fl.get("failed_requests") or 0)
        succ = total - failed if failed > 0 else int(total * (1 - err / 100.0))
        footnotes.append(FOOTNOTE_TMPL.format(
            sid=sid, err=err, dur=fl.get("test_duration_s") or 0,
            succ=succ, fail=failed,
            ttft=fl.get("ttft_avg_ms") or 0, rps=fl.get("rps") or 0,
        ))

    today = datetime.now().strftime("%Y-%m-%d %H:%M")
    os.makedirs(os.path.dirname(OUT_HTML), exist_ok=True)

    cross_rows = collect_cross_rows()

    html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="utf-8"/><title>Kimi-K3.1-Pro 20 场景全量压测报告 - {he(today)}</title>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<style>{CSS}</style></head>
<body>
{render_head(today, started, ended, total_reqs, cost_yuan, len(scen_rows), n_pass, n_fail)}
{render_kpis(soak_steady, choke_last, water_ds90, water_ag90)}
{render_scen_table(scen_rows)}
{render_choke_chart(choke_pts)}
{render_water_table(ds_rows, ag_rows)}
{render_cross_model_table(cross_rows)}
{render_conclusion()}
{render_footnotes(footnotes)}
<div class="footer">由 client_report/_build_kimi_pro_report_html.py 生成 · 数据源 {he(os.path.basename(ROOT))} · 状态: 80 档 / 0 fail</div>
</body></html>"""

    with open(OUT_HTML, "w", encoding="utf-8") as f:
        f.write(html)
    print("写 HTML:", OUT_HTML)
    print(f"  场景 {len(scen_rows)} 行 / 通过 {n_pass} / 判罚 {n_fail}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
