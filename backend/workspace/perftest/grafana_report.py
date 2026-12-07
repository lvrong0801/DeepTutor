# -*- coding: utf-8 -*-
"""把 Grafana 服务端实测数据做成报告附录（客户端 / 服务端交叉对账）

产出: <out>/Grafana实测_<KEY>.md 与 .html
每行一个场景档位，左右并列：
    客户端（压测机视角）  vs  服务端（Grafana/Prometheus 视角）
差值最能说明问题的地方：服务端 TTFT 明显低于客户端 → 网关+网络开销；
服务端实时并发 != 客户端并发 → 排队/限流；retract>0 → 后端已经在丢 KV 重算（真饱和）。

用法:
    python grafana_report.py --results <本地结果目录> --out <输出目录>
"""
from __future__ import annotations

import argparse
import glob
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
CAP_DIR = os.path.join(HERE, "sweep", "grafana_capture")


def _f(v, nd=1, unit=""):
    if v is None:
        return "—"
    try:
        s = f"{float(v):,.{nd}f}"
    except (TypeError, ValueError):
        return str(v)
    return f"{s}{unit}"


def load_client_tier(results_dir, sid, conc):
    for pat in (f"c{conc}.json", f"agent_c{conc}.json"):
        fp = os.path.join(results_dir, sid, pat)
        if os.path.exists(fp):
            try:
                js = json.load(open(fp, encoding="utf-8"))
            except Exception:
                return {}
            fl = js.get("flat") or {}
            if not fl and js.get("metrics"):
                fl = js["metrics"]
            return js.get("flat") or {}
    return {}


def build_row(results_dir, sid, tier, cap):
    srv = tier.get("server") or {}
    fl = load_client_tier(results_dir, sid, tier.get("conc"))
    c_ttft = fl.get("ttft_avg_ms")
    s_ttft = srv.get("ttft_ms_avg")
    gw = None
    if c_ttft is not None and s_ttft is not None:
        gw = float(c_ttft) - float(s_ttft)
    return {
        "conc": tier.get("conc"),
        "c_ttft": c_ttft, "s_ttft": s_ttft, "gw_overhead": gw,
        "c_tok_s": fl.get("tok_s"), "s_tok_s": srv.get("gen_tok_s_avg"),
        "run_avg": srv.get("run_reqs_avg"), "run_max": srv.get("run_reqs_max"),
        "queue_max": srv.get("queue_reqs_max"),
        "kv_pct": (srv.get("kv_usage_max") or 0) * 100 if srv.get("kv_usage_max") is not None else None,
        "cache_pct": (srv.get("cache_hit_avg") or 0) * 100 if srv.get("cache_hit_avg") is not None else None,
        "queue_ms": srv.get("queue_ms_avg"), "itl": srv.get("itl_ms_avg"),
        "retract": srv.get("retract_max"), "paused": srv.get("paused_max"),
        "pool": srv.get("kv_pool_max"),
    }


HEAD = ["并发", "客户端TTFT", "服务端TTFT", "网关开销", "客户端tok/s", "服务端tok/s",
        "实时并发 avg/max", "排队max", "KV峰值", "缓存命中", "排队时延", "retract"]


def fmt_row(r):
    return [
        str(r["conc"]),
        _f(r["c_ttft"], 0, " ms"), _f(r["s_ttft"], 0, " ms"),
        _f(r["gw_overhead"], 0, " ms") if r["gw_overhead"] is not None else "—",
        _f(r["c_tok_s"], 0), _f(r["s_tok_s"], 0),
        f"{_f(r['run_avg'],1)} / {_f(r['run_max'],0)}",
        _f(r["queue_max"], 0),
        _f(r["kv_pct"], 1, "%"), _f(r["cache_pct"], 1, "%"),
        _f(r["queue_ms"], 0, " ms"), _f(r["retract"], 0),
    ]


def build(key, results_dir, caps):
    """caps: {sid: capture_json}"""
    sids = sorted(s for s, c in caps.items() if c.get("model_key") == key)
    if not sids:
        return None
    md = [f"# {key} · 服务端实测对账（Grafana / Prometheus）", "",
          "客户端数据来自 evalscope 压测结果；服务端数据来自 Grafana 上 sglang 指标"
          f"（Prometheus 逐 {caps[sids[0]].get('step', 15)}s 采样，每档剔除开头 "
          f"{caps[sids[0]].get('ramp_s_excluded', 45)}s 爬坡）。", "",
          "读法：**服务端TTFT 明显低于客户端TTFT** = 网关转发+网络占掉的那部分；"
          "**实时并发 < 客户端并发** = 请求在网关或队列里排着，没真正压到卡上；"
          "**retract > 0** = 后端 KV 池不够、在丢请求重算，此时已进入饱和区。", ""]
    html = [f"<h1>{key} · 服务端实测对账（Grafana / Prometheus）</h1>",
            "<p class='sub'>服务端数据来自 Grafana sglang 指标；每档剔除开头爬坡段后取均值/峰值。</p>"]
    for sid in sids:
        cap = caps[sid]
        rows = [build_row(results_dir, sid, t, cap) for t in cap.get("tiers", [])]
        rows = [r for r in rows if r["conc"] is not None]
        if not rows:
            continue
        md.append(f"## {sid}（{len(rows)} 档）")
        md.append("")
        md.append("| " + " | ".join(HEAD) + " |")
        md.append("|" + "---|" * len(HEAD))
        for r in rows:
            md.append("| " + " | ".join(fmt_row(r)) + " |")
        md.append("")
        html.append(f"<h3>{sid}（{len(rows)} 档）</h3><table><thead><tr>"
                    + "".join(f"<th>{h}</th>" for h in HEAD) + "</tr></thead><tbody>")
        for r in rows:
            html.append("<tr>" + "".join(f"<td>{c}</td>" for c in fmt_row(r)) + "</tr>")
        html.append("</tbody></table>")
    return "\n".join(md), ("<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'>"
                           "<style>body{font-family:-apple-system,'Segoe UI',sans-serif;margin:32px;color:#1c2530}"
                           "table{border-collapse:collapse;margin:10px 0 26px;font-size:13px}"
                           "th,td{border:1px solid #d8dee6;padding:5px 8px;text-align:right}"
                           "th{background:#f2f5f9}td:first-child{text-align:left}.sub{color:#67727f;font-size:12px}"
                           "</style></head><body>" + "\n".join(html) + "</body></html>")


def build_overview(results_dir, caps):
    """跨模型总览：网关开销、并发达成率、饱和信号（retract/paused/排队）。"""
    rows = []
    for sid, cap in sorted(caps.items()):
        for t in cap.get("tiers", []):
            r = build_row(results_dir, sid, t, cap)
            if r["conc"] is None:
                continue
            r["sid"] = sid
            r["key"] = cap.get("model_key")
            rows.append(r)
    if not rows:
        return None

    def agg(key, fld):
        vals = [r[fld] for r in rows if r["key"] == key and r.get(fld) is not None]
        if not vals:
            return None, 0
        vals.sort()
        mid = vals[len(vals) // 2]
        return mid, len(vals)

    md = ["# 服务端实测总览（Grafana / Prometheus）", "",
          f"覆盖 {len(caps)} 个场景 / {len(rows)} 个档位。客户端 = 压测机视角，服务端 = Grafana sglang 指标视角。", "",
          "| 模型 | 档位数 | 网关开销(中位) | 并发达成率(中位) | 出现 retract 的档位 | KV 峰值中位 | 缓存命中中位 |",
          "|---|---|---|---|---|---|---|"]
    for key in ("DS", "GLM", "KIMI"):
        sub = [r for r in rows if r["key"] == key]
        if not sub:
            continue
        gw, _ = agg(key, "gw_overhead")
        ratios = [(r["run_max"] / r["conc"]) for r in sub if r.get("run_max") and r.get("conc")]
        ratios.sort()
        ratio_mid = ratios[len(ratios) // 2] if ratios else None
        retracts = [r for r in sub if (r.get("retract") or 0) > 0]
        kv, _ = agg(key, "kv_pct")
        ch, _ = agg(key, "cache_pct")
        md.append(f"| {key} | {len(sub)} | {_f(gw,0,' ms')} | "
                  f"{(f'{ratio_mid*100:.0f}%' if ratio_mid is not None else '—')} | "
                  f"{len(retracts)} | {_f(kv,1,'%')} | {_f(ch,1,'%')} |")
    md += ["", "> 并发达成率 = 服务端实时并发峰值 ÷ 客户端设定并发。接近 100% 说明并发真的压到了卡上；"
               "明显偏低说明请求堵在网关或排队队列。", ""]
    html = ["<h1>服务端实测总览（Grafana / Prometheus）</h1>",
            f"<p class='sub'>覆盖 {len(caps)} 个场景 / {len(rows)} 个档位</p>",
            "<table><thead><tr><th>模型</th><th>档位数</th><th>网关开销(中位)</th><th>并发达成率(中位)</th>"
            "<th>出现 retract 的档位</th><th>KV 峰值中位</th><th>缓存命中中位</th></tr></thead><tbody>"]
    for line in md[4:]:
        if line.startswith("| ") and not line.startswith("|---") and "模型" not in line:
            cells = [c.strip() for c in line.strip("|").split("|")]
            html.append("<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
    html.append("</tbody></table>")
    return "\n".join(md), ("<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'>"
                           "<style>body{font-family:-apple-system,'Segoe UI',sans-serif;margin:32px;color:#1c2530}"
                           "table{border-collapse:collapse;margin:12px 0;font-size:13px}"
                           "th,td{border:1px solid #d8dee6;padding:6px 10px;text-align:right}"
                           "th{background:#f2f5f9}.sub{color:#67727f;font-size:12px}</style></head><body>"
                           + "\n".join(html) + "</body></html>")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--models", default="DS,GLM,KIMI")
    a = ap.parse_args()

    caps = {}
    for fp in glob.glob(os.path.join(CAP_DIR, "S-*.json")):
        try:
            d = json.load(open(fp, encoding="utf-8"))
        except Exception:
            continue
        caps[d["sid"]] = d
    if not caps:
        print("没有 Grafana 采集数据（grafana_capture.py 还没跑过？）")
        return 1

    os.makedirs(a.out, exist_ok=True)
    written = []
    ov = build_overview(a.results, caps)
    if ov:
        md, html = ov
        mp = os.path.join(a.out, "Grafana实测_总览.md")
        hp = os.path.join(a.out, "Grafana实测_总览.html")
        open(mp, "w", encoding="utf-8").write(md)
        open(hp, "w", encoding="utf-8").write(html)
        written += [mp, hp]
        print(f"写 {mp}")
    for key in [k.strip() for k in a.models.split(",") if k.strip()]:
        built = build(key, a.results, caps)
        if not built:
            continue
        md, html = built
        mp = os.path.join(a.out, f"Grafana实测_{key}.md")
        hp = os.path.join(a.out, f"Grafana实测_{key}.html")
        open(mp, "w", encoding="utf-8").write(md)
        open(hp, "w", encoding="utf-8").write(html)
        written += [mp, hp]
        print(f"写 {mp}")
    print(f"共 {len(written)} 个文件，覆盖 {len(caps)} 个场景")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
