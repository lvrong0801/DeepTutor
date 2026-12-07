#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把服务端监控指标按时间窗对齐到每一档压测结果（2026-11-06 用户指示）

为什么这么做:
    压测结果只有客户端视角（TTFT 3.2s、TPOT 18ms）。同一组数字可能是完全不同的病因:
      客户端 TTFT 高 + 服务端 num_queue_reqs > 0   → 排队，实例不够 / 并发超核定
      客户端 TTFT 高 + 队列≈0 且 GPU 忙             → 预填充算力不足（长 prompt 档典型）
      客户端 TPOT 抖 + retracted/paused 上升        → 显存不足触发 KV 回退，容量到边
      token_usage 逼近 100% + aborted 上升          → 真·池满，该档结论不可作为容量
    没有这层对照，报告里的"瓶颈在预填充"只是推测；有了它就是证据。

不实时采样、跑完再查:
    Prometheus 保留历史，tier_runner 已把每档 t_start/t_end 写进结果 JSON，
    因此跑完再按窗口回查即可 —— 不需要在压测进程旁边挂一个常驻采集器，
    也不会因为采集器崩了丢数据。

用法:
    python join_tiers.py --results ../sweep/results_prod_v2/DS_1K_1K --model DS
    python join_tiers.py --results-root ../sweep/results_prod_v2 --all
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import grafana_probe as G  # noqa: E402

# 结果目录前缀 → Prometheus model_name 标签
MODEL_LABEL = {"DS": "deepseek-v4.1-flash", "GLM": "glm-5.3", "KIMI": "kimi-k3"}
OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")

PREFIX = "sglang:"


def _get(expr, t, step=15):
    """单点查询（instant），返回 float 或 None。"""
    qs = urllib.parse.urlencode({"query": expr, "time": int(t)})
    res = G.api(f"/api/datasources/proxy/uid/{G._cred()['ds_uid']}/api/v1/query?{qs}", timeout=45)
    for s in res.get("data", {}).get("result", []):
        try:
            return float(s["value"][1])
        except (TypeError, ValueError, IndexError):
            continue
    return None


def _rng(expr, t0, t1, step=15):
    """区间查询，返回 [float]（把所有 series 摊平）。"""
    qs = urllib.parse.urlencode({"query": expr, "start": int(t0), "end": int(t1), "step": step})
    res = G.api(f"/api/datasources/proxy/uid/{G._cred()['ds_uid']}/api/v1/query_range?{qs}", timeout=60)
    vals = []
    for s in res.get("data", {}).get("result", []):
        for _, v in s.get("values", []):
            try:
                vals.append(float(v))
            except (TypeError, ValueError):
                continue
    return vals


def _mx(v):
    return max(v) if v else None


def _av(v):
    return sum(v) / len(v) if v else None


def _r(x, n=2):
    if x is None:
        return None
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    if f != f or f in (float("inf"), float("-inf")):   # NaN / Inf（无流量时 histogram_quantile 会给 NaN）
        return None
    return round(f, n)


def server_window(model, t0, t1):
    """取该模型在 [t0,t1] 内的服务端指标。"""
    m = MODEL_LABEL.get(model, model)
    sel = f'{{model_name="{m}"}}'
    w = f"{sel}[2m]"

    # 计数器走 increase：窗口太短时 rate 噪声大，用 increase 直接给增量
    def inc(name):
        return _get(f"sum(increase({PREFIX}{name}{w}))", t1)

    hq = lambda q: (f"histogram_quantile({q}, sum by (le) "
                    f"(rate({PREFIX}time_to_first_token_seconds_bucket{w})))")

    return {
        "token_usage_max": _r(_mx(_rng(f"max({PREFIX}token_usage{sel})", t0, t1)), 3),
        "token_usage_avg": _r(_av(_rng(f"avg({PREFIX}token_usage{sel})", t0, t1)), 3),
        "queue_max": _r(_mx(_rng(f"sum({PREFIX}num_queue_reqs{sel})", t0, t1)), 1),
        "queue_avg": _r(_av(_rng(f"sum({PREFIX}num_queue_reqs{sel})", t0, t1)), 1),
        "running_max": _r(_mx(_rng(f"sum({PREFIX}num_running_reqs{sel})", t0, t1)), 1),
        "paused_max": _r(_mx(_rng(f"sum({PREFIX}num_paused_reqs{sel})", t0, t1)), 1),
        "gen_tok_s_avg": _r(_av(_rng(f"sum({PREFIX}gen_throughput{sel})", t0, t1)), 0),
        "gen_tok_s_max": _r(_mx(_rng(f"sum({PREFIX}gen_throughput{sel})", t0, t1)), 0),
        "kv_cache_hit": _r(_av(_rng(f"avg({PREFIX}cache_hit_rate{sel})", t0, t1)), 3),
        # retracted 是 gauge（不是 counter），取窗口内峰值；有回退说明 KV 池吃紧
        "retracted_max": _r(_mx(_rng(f"sum({PREFIX}num_retracted_reqs{sel})", t0, t1)), 0),
        "aborted": _r(inc("num_aborted_requests_total"), 0),
        "srv_ttft_p95_s": _r(_av(_rng(hq(0.95), t0, t1, 30)), 3),
        "srv_ttft_p50_s": _r(_av(_rng(hq(0.50), t0, t1, 30)), 3),
        "srv_queue_s_avg": _r(_av(_rng(
            f"sum(rate({PREFIX}queue_time_seconds_sum{w})) / sum(rate({PREFIX}queue_time_seconds_count{w}))",
            t0, t1, 30)), 3),
    }


def diagnose(row):
    """把服务端证据翻译成一句可写进报告的判断。"""
    cli = row.get("client") or {}
    s = row.get("server") or {}
    ttft = cli.get("ttft_p95_ms") or cli.get("ttft_avg_ms")
    errs = []
    if (s.get("queue_max") or 0) >= 1:
        errs.append("存在排队（queue≈%.0f），请求在等实例" % s["queue_max"])
    if (s.get("token_usage_max") or 0) >= 0.95:
        errs.append("KV 池接近打满（%.0f%%）" % (s["token_usage_max"] * 100))
    if (s.get("retracted_max") or 0) > 0:
        errs.append("触发 KV 回退 %d 次（显存压力）" % s["retracted_max"])
    if (s.get("aborted") or 0) > 0:
        errs.append("服务端主动中止 %d 次" % s["aborted"])
    if not errs:
        errs.append("服务端无排队、无回退、池占用 %.0f%%，时延来自计算本身不是资源争抢"
                    % ((s.get("token_usage_max") or 0) * 100))
    if ttft and (s.get("srv_ttft_p95_s") or 0) > 0:
        gap = s["srv_ttft_p95_s"] * 1000 - ttft
        if abs(gap) > max(50, ttft * 0.15):
            errs.append("客户端 TTFT p95 %.0fms 与服务端 %.0fms 差 %.0fms，差值为网关/网络开销"
                        % (ttft, s["srv_ttft_p95_s"] * 1000, gap))
    return "；".join(errs)


def collect_dir(d, model=None):
    files = sorted(glob.glob(os.path.join(d, "c*.json")),
                   key=lambda p: json.load(open(p, encoding="utf-8")).get("concurrency") or 0)
    if not files:
        return None
    if not model:
        base = os.path.basename(os.path.normpath(d))
        model = base.split("_")[0]
        # 目录名可能是 S-GLM-... / results_GEN_GLM_1K_1K 之类
        for k in MODEL_LABEL:
            if k in base.upper():
                model = k
                break
    rows = []
    for fp in files:
        r = json.load(open(fp, encoding="utf-8"))
        t0, t1 = r.get("t_start"), r.get("t_end")
        fl = r.get("flat") or {}
        row = {
            "concurrency": r.get("concurrency"),
            "client": {
                "ttft_avg_ms": fl.get("ttft_avg_ms"), "ttft_p95_ms": fl.get("ttft_p95_ms"),
                "p95_ms": fl.get("p95_ms"), "tpot_avg_ms": fl.get("tpot_avg_ms"),
                "tok_s": fl.get("tok_s"), "total_tok_s": fl.get("total_tok_s"),
                "error_rate": fl.get("error_rate"), "requests": fl.get("total_requests"),
            },
        }
        if t0 and t1:
            # 掐掉首尾各 10s：避免把上一档的尾巴和 cooldown 算进来
            row["server"] = server_window(model, t0 + 10, max(t0 + 12, t1 - 5))
            row["diagnosis"] = diagnose(row)
        else:
            row["server"] = {}
            row["diagnosis"] = "结果文件无 t_start/t_end（老数据），无法对齐监控"
        rows.append(row)
    return {"dir": d, "model": model, "rows": rows}


def md_table(res):
    if not res or not res.get("rows"):
        return ""
    h = ["并发", "客户端 TTFT p95(ms)", "客户端 p95(ms)", "服务端 TTFT p95(s)",
         "排队(max)", "运行(max)", "KV占用峰值", "生成(tok/s)", "回退", "中止", "判定"]
    lines = ["| " + " | ".join(h) + " |", "|" + "---|" * len(h)]
    def v(x, dash="0"):
        return dash if x is None else x

    for r in res["rows"]:
        c, s = r["client"], r["server"]
        lines.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            r["concurrency"],
            v(c.get("ttft_p95_ms"), "-"), v(c.get("p95_ms"), "-"),
            v(s.get("srv_ttft_p95_s"), "-"), v(s.get("queue_max")),
            v(s.get("running_max")),
            ("%.0f%%" % (s["token_usage_max"] * 100)) if s.get("token_usage_max") is not None else "-",
            v(s.get("gen_tok_s_avg")), v(s.get("retracted_max")),
            v(s.get("aborted")), r.get("diagnosis", "")))
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default="", help="单个结果目录")
    ap.add_argument("--results-root", default="", help="批量：结果根目录")
    ap.add_argument("--model", default="")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    targets = []
    if args.results:
        targets = [(args.results, args.model)]
    elif args.results_root:
        for d in sorted(glob.glob(os.path.join(args.results_root, "*"))):
            if os.path.isdir(d) and glob.glob(os.path.join(d, "c*.json")):
                targets = targets + [(d, "")]
    else:
        raise SystemExit("需要 --results 或 --results-root")

    os.makedirs(OUT_DIR, exist_ok=True)
    allres = []
    for d, m in targets:
        res = collect_dir(d, m or None)
        if not res:
            continue
        allres.append(res)
        print(f"\n### {os.path.basename(d)}（{res['model']}）")
        print(md_table(res))

    if args.out:
        json.dump(allres, open(args.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("\n已写:", args.out)


if __name__ == "__main__":
    main()
