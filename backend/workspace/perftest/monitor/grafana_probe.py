#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Grafana / Prometheus 侧指标采集器 —— 压测时与服务端监控对照（2026-11-06 用户指示）

为什么需要它（而不是只看客户端数字）:
    evalscope 只能告诉你"首包 3.2s"，不能告诉你"这 3.2s 花在排队、预填充还是 KV 回退"。
    对照服务端指标才能定性:
      客户端 TTFT 高 + 服务端 queue>0        → 排队，实例不够或并发超限
      客户端 TTFT 高 + 服务端 queue≈0 且 GPU 忙 → 预填充算力不足（长 prompt 档位典型）
      客户端 TPOT 抖 + retract/paused 上升    → 显存不足触发 KV 回退，容量已到边
      长稳后期吞吐掉 + GPU 功耗/温度下行        → 降频，不是模型问题
    这些结论直接决定报告里"该扩副本还是该加 P 实例"，也是定位异常的唯一客观依据。

指标名不靠猜:
    用 --discover 拉 dashboard JSON，从每个 panel 的 target.expr 提取真实指标名，
    落到 metrics_catalog.json；采集只采清单内的指标。写错指标名会静默返回空，
    在压测后才发现等于白采，所以必须先发现、后采集。

认证（凭据不写在代码里）:
    1) 环境变量 GRAFANA_TOKEN（Service Account token，优先）
       或 GRAFANA_USER / GRAFANA_PASS（基本认证）
    2) 本目录 .grafana_cred.json（本地私有文件，gitignore；键 base/user/pass/dash_uid/ds_uid）
    本文件不含任何明文凭据。

用法:
    python grafana_probe.py --discover                     # 拉 dashboard，生成指标清单
    python grafana_probe.py --preset core --since 10m      # 采最近 10 分钟核心指标
    python grafana_probe.py --metrics 'xxx' --since 30m
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# ── 面板与数据源（用户 2026-11-06 提供的地址，uid 取自 URL）──
GRAFANA_BASE = os.environ.get("GRAFANA_BASE", "http://10.99.134.3:3000")
DASH_UID = os.environ.get("GRAFANA_DASH_UID", "sglang-gpustack")
DS_UID = os.environ.get("GRAFANA_DS_UID", "ceu9kgva7teyod")
MODEL_VAR = os.environ.get("GRAFANA_MODEL", "deepseek-v4.1-flash")

OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")
CRED_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".grafana_cred.json")
_cred_cache = None


def _cred():
    """环境变量优先，其次本地 .grafana_cred.json。返回 dict。"""
    global _cred_cache
    if _cred_cache is not None:
        return _cred_cache
    c = {"base": GRAFANA_BASE, "dash_uid": DASH_UID, "ds_uid": DS_UID,
         "user": os.environ.get("GRAFANA_USER", "").strip(),
         "pass": os.environ.get("GRAFANA_PASS", ""),
         "token": os.environ.get("GRAFANA_TOKEN", "").strip()}
    if not (c["token"] or (c["user"] and c["pass"])) and os.path.exists(CRED_FILE):
        try:
            f = json.load(open(CRED_FILE, encoding="utf-8"))
            # 环境变量留空的字段用文件补齐（环境变量优先）
            for k in ("base", "dash_uid", "ds_uid", "user", "pass", "token"):
                if not c.get(k) and f.get(k):
                    c[k] = f[k]
        except Exception as e:
            raise SystemExit(f"读取 {CRED_FILE} 失败: {e}")
    _cred_cache = c
    return c


# ────────────────────────── 认证与请求 ──────────────────────────
def _headers():
    c = _cred()
    if c.get("token"):
        return {"Authorization": f"Bearer {c['token']}"}
    if c.get("user") and c.get("pass"):
        raw = f"{c['user']}:{c['pass']}".encode()
        return {"Authorization": "Basic " + base64.b64encode(raw).decode()}
    raise SystemExit("缺少 Grafana 凭据: 设置 GRAFANA_TOKEN 或 GRAFANA_USER/GRAFANA_PASS，"
                     f"或写 {CRED_FILE}")


def api(path, method="GET", body=None, timeout=30):
    url = _cred()["base"].rstrip("/") + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        **_headers(), "Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        detail = e.read().decode()[:400]
        raise RuntimeError(f"HTTP {e.code} {path}: {detail}") from None


# ────────────────────────── 发现：dashboard → 指标清单 ──────────────────────────
_METRIC_RE = re.compile(r"\b([a-zA-Z_:][a-zA-Z0-9_:]*)\s*(?:\{|\[)|\b([a-zA-Z_:][a-zA-Z0-9_:]{3,})\b")
# 这些是 PromQL 函数/关键字，不是指标
_PROMQL_FUNCS = {
    "sum", "avg", "min", "max", "count", "rate", "irate", "increase", "delta", "idelta",
    "histogram_quantile", "histogram_sum", "histogram_count", "quantile", "by", "without",
    "on", "ignoring", "group_left", "group_right", "le", "offset", "bool", "and", "or",
    "unless", "topk", "bottomk", "clamp_min", "clamp_max", "abs", "ceil", "floor", "round",
    "label_replace", "label_join", "sort", "sort_desc", "time", "vector", "scalar", "absent",
    "avg_over_time", "max_over_time", "min_over_time", "sum_over_time", "count_over_time",
    "stddev", "stdvar", "deriv", "predict_linear", "changes", "resets", "timestamp",
}


def _walk_panels(node, acc):
    """dashboard JSON 里 panel 可以嵌套在 row.panels 里，递归收 expr。"""
    if isinstance(node, dict):
        if node.get("expr"):
            acc.append({"title": node.get("legendFormat") or "", "expr": node["expr"]})
        for v in node.values():
            _walk_panels(v, acc)
    elif isinstance(node, list):
        for v in node:
            _walk_panels(v, acc)


def extract_metrics(expressions):
    """从 PromQL 里抽指标名（去掉函数、标签值、聚合关键字）。"""
    found = {}
    for e in expressions:
        expr = e["expr"]
        # 先剥掉 label 值里的字符串，避免把 "model" 之类当指标
        stripped = re.sub(r'"[^"]*"', '""', expr)
        for m in _METRIC_RE.finditer(stripped):
            name = m.group(1) or m.group(2)
            if not name or name.lower() in _PROMQL_FUNCS:
                continue
            if name.startswith("__"):
                continue
            found.setdefault(name, set()).add(expr)
    return found


def discover():
    dash = api(f"/api/dashboards/uid/{_cred()['dash_uid']}")
    d = dash.get("dashboard", {})
    targets = []
    _walk_panels(d.get("panels", []), targets)
    # 模板变量里也常带指标（如 label_values(...)）
    for v in d.get("templating", {}).get("list", []):
        q = v.get("query")
        if isinstance(q, str) and q:
            targets.append({"title": f"var:{v.get('name')}", "expr": q})
        elif isinstance(q, dict) and q.get("query"):
            targets.append({"title": f"var:{v.get('name')}", "expr": str(q["query"])})

    metrics = extract_metrics(targets)
    catalog = {
        "dashboard": d.get("title"),
        "uid": _cred()["dash_uid"],
        "ds_uid": _cred()["ds_uid"],
        "model_var": MODEL_VAR,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "metric_count": len(metrics),
        "metrics": {k: sorted(v)[:3] for k, v in sorted(metrics.items())},
        "panels": targets,
    }
    os.makedirs(OUT_DIR, exist_ok=True)
    fp = os.path.join(OUT_DIR, "metrics_catalog.json")
    json.dump(catalog, open(fp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"dashboard: {catalog['dashboard']}  指标 {len(metrics)} 个 / expr {len(targets)} 条 → {fp}")
    for k in sorted(metrics):
        print(f"  {k}")
    return catalog


# ────────────────────────── 查询 ──────────────────────────
def query_range(expr, start_s, end_s, step_s=15):
    """走 Grafana 数据源代理查 Prometheus 区间数据，返回 [(ts, value), ...]。"""
    qs = urllib.parse.urlencode({"query": expr, "start": int(start_s),
                                 "end": int(end_s), "step": int(step_s)})
    res = api(f"/api/datasources/proxy/uid/{_cred()['ds_uid']}/api/v1/query_range?{qs}", timeout=45)
    if res.get("status") != "success":
        raise RuntimeError(f"查询失败: {str(res)[:300]}")
    out = []
    for series in res.get("data", {}).get("result", []):
        for ts, val in series.get("values", []):
            try:
                out.append((float(ts), float(val)))
            except (TypeError, ValueError):
                continue
    return out


def stat(values):
    if not values:
        return None
    vals = sorted(v for _, v in values)
    n = len(vals)

    def pct(p):
        idx = min(n - 1, max(0, int(round(p * (n - 1)))))
        return vals[idx]
    return {"n": n, "min": round(vals[0], 3), "avg": round(sum(vals) / n, 3),
            "p50": round(pct(0.50), 3), "p95": round(pct(0.95), 3),
            "max": round(vals[-1], 3), "last": round(values[-1][1], 3)}


def collect(metrics, start_s, end_s, step_s=15, quiet=False):
    """逐指标采集并汇总，返回 {metric: {stat..., 'samples': n}}。"""
    out = {}
    for m in metrics:
        try:
            vals = query_range(m, start_s, end_s, step_s)
        except Exception as e:
            if not quiet:
                print(f"  [WARN] {m}: {str(e)[:120]}", file=sys.stderr)
            out[m] = {"error": str(e)[:200]}
            continue
        s = stat(vals)
        out[m] = s or {"error": "empty"}
        if not quiet:
            tag = "空" if not s else f"avg={s['avg']} max={s['max']}"
            print(f"  {m:<58} {tag}")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--discover", action="store_true", help="拉 dashboard 生成指标清单")
    ap.add_argument("--metrics", default="", help="逗号分隔的 PromQL 或指标名")
    ap.add_argument("--preset", default="", choices=["", "core"],
                    help="core = 清单里预置的一组关键指标")
    ap.add_argument("--since", default="10m", help="起始时间，如 10m / 2h / ISO 时间")
    ap.add_argument("--to", default="", help="结束时间（默认现在）")
    ap.add_argument("--step", type=int, default=15)
    ap.add_argument("--out", default="")
    ap.add_argument("--model", default="", help="覆盖 model 标签过滤值")
    args = ap.parse_args()

    if args.discover:
        discover()
        return

    model = args.model or MODEL_VAR
    if args.metrics:
        exprs = [x.strip() for x in args.metrics.split(",") if x.strip()]
        # 裸指标名自动补 model 过滤，避免混入别的模型
        exprs = [e if ("{" in e or "(" in e) else f'{e}{{model=~"{model}"}}' for e in exprs]
    elif args.preset == "core":
        fp = os.path.join(OUT_DIR, "metrics_catalog.json")
        if not os.path.exists(fp):
            raise SystemExit("先跑 --discover 生成清单")
        cat = json.load(open(fp, encoding="utf-8"))
        exprs = [p["expr"] for p in cat["panels"]][:40]
    else:
        raise SystemExit("需要 --metrics / --preset core / --discover 之一")

    end = time.time() if not args.to else _parse_time(args.to)
    start = end - _parse_duration(args.since) if args.since[0].isdigit() and args.since[-1] in "smh" \
        else _parse_time(args.since)

    print(f"窗口: {time.strftime('%H:%M:%S', time.localtime(start))} → "
          f"{time.strftime('%H:%M:%S', time.localtime(end))}  步长 {args.step}s  指标 {len(exprs)} 个")
    res = collect(exprs, start, end, args.step)
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        json.dump({"from": start, "to": end, "step": args.step, "model": model, "data": res},
                  open(args.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("已写:", args.out)


def _parse_duration(s):
    unit = {"s": 1, "m": 60, "h": 3600}
    return int(s[:-1]) * unit[s[-1]]


def _parse_time(s):
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%m-%d %H:%M"):
        try:
            t = time.strptime(s, fmt)
            return time.mktime(t)
        except ValueError:
            continue
    raise SystemExit(f"无法解析时间: {s}")


if __name__ == "__main__":
    main()
