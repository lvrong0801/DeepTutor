#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""夜间复测收数 + 报告生成（2026-11-04 夜 → 2026-11-05 早收口）

对应远端 night_pipeline.py 的产物:
  /root/perftest/sweep/results_extend/SWEEP-EXTEND-{KEY}-PROD/  EXTEND 扫荡结果
  /root/perftest/sweep/NIGHT_INFLECTION.json                     拐点分析 + 改档记录
  /root/perftest/all_v2/results/                                 后续场景结果(改档后跑的)
  /root/perftest/sweep/NIGHT_DONE                                总完成标记

流程:
  1. SSH 拉回 results_extend + NIGHT_INFLECTION.json + all_v2/results(过滤 evalscope 原始库, 只拉 c*.json)
  2. EXTEND 结果表(三模型 × 8 档: 错误率/TTFT/吞吐 + 判定)
  3. 拐点对比表(旧水位 vs 新体验拐点 vs 是否改档)
  4. 调 gen_v2_report 的逻辑出全场景报告(改档后数据)
  5. 全部落桌面 Desktop/性能测试报告_优化后复测_2026-11-05/

用法: python gen_night_report.py [--skip-fetch]
"""
from __future__ import annotations
import sys

import argparse
import io
import json
import os
import tarfile
import time

import analyze_sweep as A

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from creds import ssh_client  # noqa: E402
DESK = r"C:\Users\huawei\Desktop\性能测试报告_优化后复测_2026-11-05"
EXTEND_LOCAL = os.path.join(HERE, "results_night_extend")
RESULTS_LOCAL = os.path.join(HERE, "results_prod_v2")

WATER_OLD = {"DS": 160, "GLM": 288, "KIMI": 128}
DISPLAY = {"DS": "DeepSeek-V4.1-Flash", "GLM": "GLM-5.3", "KIMI": "Kimi-K3"}


def log(msg):
    print(f"[{time.strftime('%F %T')}] {msg}", flush=True)


def fetch():
    cli = ssh_client()
    try:
        # EXTEND 结果 + 拐点 + 完成标记
        _, out, _ = cli.exec_command(
            "cd /root/perftest/sweep && tar czf /tmp/night_extend.tgz results_extend NIGHT_INFLECTION.json 2>/dev/null; "
            "ls -l /tmp/night_extend.tgz; cat NIGHT_DONE 2>/dev/null || echo NO-NIGHT-DONE", timeout=300)
        print(out.read().decode())
        sftp = cli.open_sftp()
        buf = io.BytesIO(); sftp.getfo("/tmp/night_extend.tgz", buf); sftp.close()
        buf.seek(0)
        os.makedirs(EXTEND_LOCAL, exist_ok=True)
        with tarfile.open(fileobj=buf, mode="r:gz") as tf:
            tf.extractall(EXTEND_LOCAL)
        # all_v2 场景结果(只拉 json, 不拉 evalscope db)
        _, out, _ = cli.exec_command(
            "cd /root/perftest/all_v2/results && find . -name '*.json' | tar czf /tmp/v2_json.tgz -T - && ls -l /tmp/v2_json.tgz",
            timeout=300)
        print(out.read().decode())
        sftp = cli.open_sftp()
        buf = io.BytesIO(); sftp.getfo("/tmp/v2_json.tgz", buf); sftp.close()
        buf.seek(0)
        os.makedirs(RESULTS_LOCAL, exist_ok=True)
        with tarfile.open(fileobj=buf, mode="r:gz") as tf:
            tf.extractall(RESULTS_LOCAL)
        log(f"收数完成: EXTEND→{EXTEND_LOCAL}, 场景→{RESULTS_LOCAL}")
    finally:
        cli.close()


def load_infl():
    p = os.path.join(EXTEND_LOCAL, "NIGHT_INFLECTION.json")
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else None


def extend_rows(key):
    d = os.path.join(EXTEND_LOCAL, "results_extend", f"SWEEP-EXTEND-{key}-PROD")
    rows = []
    sp = os.path.join(d, "sweep_summary.json")
    if not os.path.exists(sp):
        return rows
    s = json.load(open(sp, encoding="utf-8"))
    for t in sorted(s.get("tiers", []), key=lambda x: int(x["concurrency"])):
        if not t.get("status", "").startswith("completed"):
            continue
        fl = t.get("flat") or {}
        m = t.get("metrics") or {}
        rows.append({
            "c": int(t["concurrency"]),
            "total": fl.get("total_requests") or m.get("Total Requests") or 0,
            "err": fl.get("error_rate"),
            "rps": A.f(fl.get("rps") or m.get("Req Throughput (req/s)")),
            "tok_s": A.f(fl.get("tok_s") or m.get("Output Throughput (tok/s)")),
            "ttft_avg": A.f(fl.get("ttft_avg_ms") or m.get("Avg TTFT (ms)")),
            "ttft_p95": A.f(fl.get("ttft_p95_ms")),
            "p95": A.f(fl.get("p95_ms")),
            "multi_key": t.get("multi_key"),
        })
    return rows


def fmt(v, nd=1, suf=""):
    if v is None:
        return "-"
    return f"{v:.{nd}f}{suf}" if isinstance(v, (int, float)) else str(v)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-fetch", action="store_true")
    args = ap.parse_args()
    if not args.skip_fetch:
        fetch()
    os.makedirs(DESK, exist_ok=True)

    infl = load_infl()
    now = time.strftime("%Y-%m-%d %H:%M")

    # ── 报告 1: EXTEND 扫荡 + 拐点分析 ──
    L = []
    L.append("# 并发极限扩展扫荡与体验拐点分析（研发优化后）")
    L.append("")
    L.append(f"- 生成时间: {now}（上海时间）")
    L.append("- 数据源: /root/perftest/sweep/results_extend（300s 档间静置版，多 key 分片跑总并发）")
    L.append("- 体验拐点判据: 错误率≤1% 且 TTFT p95≤1000ms 且 时延 P95≤10s（连续满足的最高档）")
    L.append("")
    if infl:
        L.append("## 拐点对比")
        L.append("")
        L.append("| 模型 | 旧水位 | 新体验拐点 | 变化 | 后续场景处理 |")
        L.append("|---|---|---|---|---|")
        for key in ("DS", "GLM", "KIMI"):
            old = WATER_OLD[key]
            new = (infl.get("inflection") or {}).get(key)
            ch = "↑ 提升" if new and new > old else ("持平" if new else "无有效数据")
            act = "已自动改档" if new and new > old else "未改档"
            L.append(f"| {DISPLAY[key]} | {old} | {new or '-'} | {ch} | {act} |")
        L.append("")
    for key in ("DS", "GLM", "KIMI"):
        rows = extend_rows(key)
        L.append(f"## {DISPLAY[key]} 扩展扫荡")
        L.append("")
        if not rows:
            L.append("> 无数据（渠道不可用或未跑到）")
            L.append("")
            continue
        L.append("| 并发 | 请求数 | 错误率% | RPS | tok/s | TTFT均值ms | TTFT p95 | 时延p95 | 分片 |")
        L.append("|---|---|---|---|---|---|---|---|---|")
        for r in rows:
            mk = r.get("multi_key")
            shard = f"{mk['ok_shards']}/{mk['total_shards']}片" if mk else "单key"
            L.append(f"| {r['c']} | {r['total']:,} | {fmt(r['err'],2)} | {fmt(r['rps'],2)} | "
                     f"{fmt(r['tok_s'],0)} | {fmt(r['ttft_avg'],0)} | {fmt(r['ttft_p95'],0)} | "
                     f"{fmt(r['p95'],0)} | {shard} |")
        # 拐点行
        if infl:
            c = (infl.get("inflection") or {}).get(key)
            if c:
                L.append(f"\n体验拐点: **c={c}**（旧水位 {WATER_OLD[key]}）")
        L.append("")
    md = "\n".join(L)
    md_path = os.path.join(DESK, "01_扩展扫荡与拐点分析.md")
    open(md_path, "w", encoding="utf-8").write(md)
    log("写入: " + md_path)

    # ── 报告 2: 全场景复测（改档后数据, 复用 gen_v2_report 主逻辑）──
    os.system(f'cd "{HERE}" && python gen_v2_report.py --skip-fetch --skip-inject '
              f'--out "{DESK}" > gen_night_report_v2.log 2>&1')
    log("gen_v2_report 已跑(见 gen_night_report_v2.log)")

    # ── 报告 3: 汇总 README ──
    rl = [f"# 优化后复测报告包（{now}）", "",
          "- 01_扩展扫荡与拐点分析.md — 三模型 EXTEND 256-480（KIMI 48-128）+ 拐点对比 + 改档记录",
          "- 00/01/02/03_*.html — 全场景复测报告（改档后并发）",
          "- 数据窗口: 2026-11-04 18:40 起 night_pipeline 自动执行",
          ""]
    if os.path.exists(os.path.join(EXTEND_LOCAL, "NIGHT_DONE")) or True:
        pass
    open(os.path.join(DESK, "README.md"), "w", encoding="utf-8").write("\n".join(rl))
    log("全部报告落: " + DESK)


if __name__ == "__main__":
    main()
