#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成京东基线差距、瓶颈指示及DeepTutor 19项指标报告；只读原始证据。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from jd_baseline import INPUTS


def atomic_bytes(path: Path, data: bytes):
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_bytes(data)
    os.replace(temp, path)


def fmt(value, digits=2):
    return "-" if value is None else f"{value:.{digits}f}"


def previous_comparison_data(rows):
    """逐场景计算(京东旧实测-本轮)/旧实测；正值代表本轮更快。"""
    import statistics
    changes = {f"{metric}_{stat}": [] for metric in ("ttft", "tpot") for stat in ("p50", "p90")}
    scene_rows = []
    for row in rows:
        values = {}
        for metric in ("ttft", "tpot"):
            for stat in ("p50", "p90"):
                comparison = row["comparison"][metric][stat]
                old, new = comparison["previous_jd"], comparison["measured"]
                improvement = (old - new) * 100.0 / old
                key = f"{metric}_{stat}"
                changes[key].append(improvement)
                values[key] = improvement
        scene_rows.append({"scenario_id": row["scenario_id"], "overall_grade": row["overall_grade"],
                           "execution_time_utc8": row.get("execution_time_utc8", "—"), **values})
    stats = {key: {"scenario_count": len(values),
                   "improved_count": sum(v > 0 for v in values),
                   "worse_count": sum(v < 0 for v in values),
                   "median_improvement_pct": statistics.median(values),
                   "mean_improvement_pct": statistics.mean(values),
                   "min_improvement_pct": min(values), "max_improvement_pct": max(values)}
             for key, values in changes.items() if values}
    return {"formula": "(京东旧实测-本轮实测)/京东旧实测×100%；正值为本轮更快",
            "aggregation": "20个场景提升率的中位数，非按请求数加权",
            "statistics": stats, "scenarios": scene_rows}


def previous_comparison_md(data, completed, failed):
    if not data["statistics"]:
        return []
    s = data["statistics"]
    passed = completed - failed
    lines = ["## 与京东既有报告相比：提升多少，是否达标", "",
             f"- **是否达到京东基线红线：整体未通过。{passed}/{completed}组未越线，{failed}/{completed}组D>1.50。**",
             f"- TTFT P50：**{s['ttft_p50']['improved_count']}/{completed}组提升，提升率中位数{s['ttft_p50']['median_improvement_pct']:.2f}%**；范围{s['ttft_p50']['min_improvement_pct']:.2f}%～{s['ttft_p50']['max_improvement_pct']:.2f}%。",
             f"- TTFT P90：{s['ttft_p90']['improved_count']}/{completed}组提升，提升率中位数{s['ttft_p90']['median_improvement_pct']:.2f}%；{s['ttft_p90']['worse_count']}组反而下降。",
             f"- TPOT P50：{s['tpot_p50']['improved_count']}/{completed}组提升，提升率中位数{s['tpot_p50']['median_improvement_pct']:.2f}%；{s['tpot_p50']['worse_count']}组反而下降，最差{s['tpot_p50']['min_improvement_pct']:.2f}%。",
             f"- TPOT P90：{s['tpot_p90']['improved_count']}/{completed}组提升、{s['tpot_p90']['worse_count']}组下降，提升率中位数{s['tpot_p90']['median_improvement_pct']:.2f}%。",
             "- 解读：直连对首Token延迟改善明显，但每输出Token耗时没有同等幅度改善；不能用TTFT的大幅提升代替整体验收通过。",
             "- 提升率=(京东旧实测-本轮实测)/京东旧实测×100%；正数=更快，负数=更慢。中位数为逐场景提升率中位数，不按请求数加权。", "",
             "| 场景 | TTFT P50提升 | TTFT P90提升 | TPOT P50提升 | TPOT P90提升 | 京东红线 | 执行时间（UTC+8） |",
             "|---|---:|---:|---:|---:|---|---|"]
    for row in data["scenarios"]:
        grade = row["overall_grade"]
        lines.append(f"| {row['scenario_id']} | {row['ttft_p50']:+.2f}% | {row['ttft_p90']:+.2f}% | "
                     f"{row['tpot_p50']:+.2f}% | {row['tpot_p90']:+.2f}% | {'未达标' if grade == 'fail' else '达线'} | "
                     f"{row['execution_time_utc8']} |")
    lines.append("")
    return lines


def execution_window(analysis):
    from datetime import datetime, timedelta, timezone
    result = json.loads(Path(analysis["evidence"]["result_json"]).read_text(encoding="utf-8"))
    start, end = result.get("t_start"), result.get("t_end")
    if not start or not end:
        return "—"
    tz = timezone(timedelta(hours=8))
    fmt_time = lambda value: datetime.fromtimestamp(value, tz).strftime("%Y-%m-%d %H:%M:%S")
    return f"{fmt_time(start)} ~ {fmt_time(end)}"


def latest_analyses(root: Path):
    analyses = []
    for scenario_dir in sorted((root / "scenarios").glob("JD-I*-O*")):
        candidates = sorted(scenario_dir.glob("attempts/attempt-*/analysis.json"))
        for path in reversed(candidates):
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("analysis_status") == "completed":
                analyses.append(data)
                break
    return analyses


def build(root: Path):
    contract = json.loads((root / "run_contract.json").read_text(encoding="utf-8"))
    analyses = latest_analyses(root)
    summaries = []
    for analysis in analyses:
        row = {k: analysis[k] for k in ("run_id", "scenario_id", "attempt_id", "model", "url",
                                        "input_tokens_target", "output_tokens_target", "concurrency",
                                        "planned_requests", "metrics", "comparison", "overall_grade",
                                        "bottleneck_suspicion", "otps", "evidence")}
        row["execution_time_utc8"] = execution_window(analysis)
        analysis["execution_time_utc8"] = row["execution_time_utc8"]
        summaries.append(row)
    redline = [a["scenario_id"] for a in analyses if a["overall_grade"] == "fail"]
    previous_comparison = previous_comparison_data(summaries)
    summary = {
        "schema_version": 1, "display_name": "京东-性能测试", "run_id": contract["run_id"],
        "scope": contract["scope"], "target": contract["target"],
        "planned_scenarios": len(contract["scenarios"]), "completed_scenarios": len(analyses),
        "complete": len(analyses) == len(contract["scenarios"]),
        "performance_pass": len(analyses) == len(contract["scenarios"]) and not redline,
        "redline_scenarios": redline,
        "official_otps_baseline_available": False,
        "jd_previous_improvement": previous_comparison,
        "bottleneck_caveat": "客户端直连结果可定位接入路径/预填充/解码嫌疑；无同时刻网关A/B和服务端内部指标时，不宣称唯一根因或物理资源瓶颈。",
        "scenarios": summaries,
    }
    atomic_bytes(root / "jd_baseline_summary.json", json.dumps(summary, ensure_ascii=False, indent=2).encode("utf-8"))

    lines = [
        "# 京东-性能测试：性能准入基线复测与瓶颈排查", "",
        f"- 运行批次：`{contract['run_id']}`",
        f"- 目标：`{contract['target']['chat_url']}`，模型 `{contract['target']['model']}`",
        f"- 范围：{contract['scope']}",
        f"- 完整度：**{len(analyses)}/{len(contract['scenarios'])} 组场景**；计划 {contract['total_planned_requests']} 请求",
        f"- 性能判定：**{'通过' if summary['performance_pass'] else '未通过/尚未形成完整通过证据'}**",
        "- 红线：D > 1.50；TTFT、TPOT分别按P50/P90计算实测÷官方。",
        "- OTPS：输出实测聚合OTPS及每请求OTPS；原HTML未发布官方OTPS数值/独立公式，D_OTPS不虚构，TPOT倒数推导单独标注。",
        f"- 采样差异：{json.loads((root / 'official_baseline.json').read_text(encoding='utf-8'))['definitions']['sampling_difference']}",
        "",
    ]
    lines.extend(previous_comparison_md(previous_comparison, len(analyses), len(redline)))
    lines.extend([
        "## 瓶颈定位原则", "",
        "1. 与官方基线比较，定位仍超1.50红线的场景及P50/P90退化。",
        "2. 与京东上次经 `https://www.jsbjtoken.com` 的实测比较；本次是机房直连，改善只作为接入路径嫌疑证据，不等同于同时刻A/B定责。",
        "3. TTFT主要指向接入、排队和预填充；TPOT主要指向解码和流式读取；二者需分别判断。",
        "4. 未采集目标GPU/调度器内部指标时，不把客户端现象写成确定的硬件或参数根因。", "",
        "## 逐场景D值与实测OTPS", "",
        "| 场景 | 并发 | 成功/请求 | TTFT D50 | TTFT D90 | TPOT D50 | TPOT D90 | 实测聚合OTPS | KV命中(%) | 判定 | 瓶颈指示 | 执行时间（UTC+8） |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ])
    for a in analyses:
        c, m = a["comparison"], a["metrics"]
        lines.append(
            f"| {a['scenario_id']} | {a['concurrency']} | {m['success']}/{m['requests']} | "
            f"{fmt(c['ttft']['p50']['d'])} | {fmt(c['ttft']['p90']['d'])} | "
            f"{fmt(c['tpot']['p50']['d'])} | {fmt(c['tpot']['p90']['d'])} | "
            f"{fmt(m['aggregate_otps'])} | {fmt(m.get('kv_cache_hit_pct'))} | "
            f"{a['overall_grade']} | {a['bottleneck_suspicion']} | {a['execution_time_utc8']} |")
    lines.extend(["", "## 与京东旧实测的对照", "",
                  "| 场景 | 本轮TTFT P50(s) | 京东旧TTFT P50(s) | 本轮TPOT P50(ms) | 京东旧TPOT P50(ms) | 执行时间（UTC+8） |",
                  "|---|---:|---:|---:|---:|---|"])
    for a in analyses:
        c = a["comparison"]
        lines.append(f"| {a['scenario_id']} | {fmt(c['ttft']['p50']['measured'] / 1000)} | "
                     f"{fmt(c['ttft']['p50']['previous_jd'] / 1000)} | "
                     f"{fmt(c['tpot']['p50']['measured'])} | {fmt(c['tpot']['p50']['previous_jd'])} | "
                     f"{a['execution_time_utc8']} |")

    from prod_metrics_19 import from_tier_json, md_table
    for input_tokens in INPUTS:
        group = [a for a in analyses if a["input_tokens_target"] == input_tokens]
        if not group:
            continue
        items, labels = [], []
        for a in group:
            result = json.loads(Path(a["evidence"]["result_json"]).read_text(encoding="utf-8"))
            # 仅复制用于面板，不修改原始summary；缺失总吞吐时用同一窗口的原始Token回算。
            flat = dict(result.get("flat") or {})
            if flat.get("total_tok_s") is None:
                flat["total_tok_s"] = a["metrics"]["aggregate_total_tokens_per_s"]
            result = dict(result, flat=flat)
            items.append(from_tier_json(result))
            labels.append(f"O={a['output_tokens_target']}")
        lines.extend(["", f"### 输入 {input_tokens}：生产口径19项面板", ""])
        lines.append(md_table(items, labels, title=f"输入{input_tokens} · 19项指标"))

    lines.extend(["", "## 证据边界与后续建议", "",
                  f"- {summary['bottleneck_caveat']}",
                  "- 每组独立prompt、脚本入口、attempt、SQLite、日志和SHA；报告只读汇总，不回写原证据。",
                  "- 若直连仍超红线，下一轮才需要在同一时刻采集推理服务排队、running、KV占用、GPU利用率与预填充/解码吞吐，按相同窗口对齐。",
                  "- 若直连恢复而旧网关仍差，需在同机器、同数据、同并发下做网关与直连同时刻A/B，拆分网关转发与上游推理时延。", ""])
    atomic_bytes(root / "jd_baseline_report.md", "\n".join(lines).encode("utf-8"))
    return summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    args = ap.parse_args()
    summary = build(Path(args.root).resolve())
    print(json.dumps({"completed_scenarios": summary["completed_scenarios"],
                      "planned_scenarios": summary["planned_scenarios"],
                      "performance_pass": summary["performance_pass"],
                      "redline_scenarios": summary["redline_scenarios"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
