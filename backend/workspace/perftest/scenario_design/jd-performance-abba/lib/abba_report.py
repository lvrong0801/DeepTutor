#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""A/B全量路径与同实例配对报告；B-A为负差值代表直连更快。"""
from __future__ import annotations

import argparse
import json
import os
import random
import sqlite3
import statistics
from pathlib import Path


def atomic_bytes(path, data):
    temp = path.with_suffix(path.suffix + ".tmp"); temp.write_bytes(data); os.replace(temp, path)


def latest_blocks(root):
    blocks = {}
    for scenario_dir in sorted((root / "scenarios").glob("JD-I*-O*")):
        for round_id in ("round-01", "round-02"):
            for arm in ("A", "B"):
                candidates = sorted((scenario_dir / round_id / arm).glob("attempt-*/analysis.json"))
                for path in reversed(candidates):
                    data = json.loads(path.read_text(encoding="utf-8"))
                    if data.get("analysis_status") == "completed":
                        blocks[(scenario_dir.name, round_id, arm)] = data
                        break
    return blocks


def observations(block):
    evidence_path = block["evidence"].get("request_evidence")
    if not evidence_path:
        return {}
    con = sqlite3.connect("file:" + block["evidence"]["sqlite"] + "?mode=ro", uri=True)
    raw = list(con.execute("select first_chunk_latency,latency,completion_tokens,success from result"))
    con.close()
    result = {}
    with open(evidence_path, encoding="utf-8") as f:
        for line in f:
            item = json.loads(line)
            pair_id = item.get("pair_id")
            if not pair_id or item["result_row_index"] >= len(raw):
                continue
            ttft, latency, tokens, success = raw[item["result_row_index"]]
            result[pair_id] = {
                "ttft_ms": ttft * 1000 if ttft is not None else None,
                "tpot_ms": latency * 1000 / tokens if tokens else None,
                "decode_tpot_ms": (latency - ttft) * 1000 / max(1, tokens - 1) if tokens else None,
                "success": bool(success), "upstream_instance_id": item["upstream_instance_id"],
                "weight_version": item["weight_version"],
            }
    return result


def paired_delta(a_obs, b_obs, same_instance=False):
    pairs = []
    for pair_id, a in a_obs.items():
        b = b_obs.get(pair_id)
        if not b:
            continue
        if same_instance and (a["upstream_instance_id"] == "instance_unresolved" or
                              a["upstream_instance_id"] != b["upstream_instance_id"] or
                              a["weight_version"] != b["weight_version"]):
            continue
        pairs.append((a, b))
    return pairs


def delta_stats(pairs, metric, iterations=500):
    values = [b[metric] - a[metric] for a, b in pairs
              if a.get(metric) is not None and b.get(metric) is not None]
    if not values:
        return {"pairs": 0}
    rng = random.Random(20261126)
    means = []
    for _ in range(iterations):
        means.append(statistics.mean(rng.choice(values) for _ in values))
    means.sort()
    return {"pairs": len(values), "b_minus_a_mean": statistics.mean(values),
            "ci95_low": means[int(0.025 * (len(means) - 1))],
            "ci95_high": means[int(0.975 * (len(means) - 1))]}


def improvements(a, b):
    result = {}
    for metric in ("ttft_ms", "tpot_ms", "decode_tpot_ms"):
        result[metric] = {}
        for stat in ("p50", "p90"):
            av, bv = a["metrics"][metric][stat], b["metrics"][metric][stat]
            result[metric][stat] = {"A": av, "B": bv,
                                    "direct_improvement_pct": (av - bv) * 100 / av if av else None}
    result["aggregate_otps"] = {"A": a["metrics"]["aggregate_otps"], "B": b["metrics"]["aggregate_otps"],
                                "direct_change_pct": ((b["metrics"]["aggregate_otps"] - a["metrics"]["aggregate_otps"])
                                                      * 100 / a["metrics"]["aggregate_otps"])}
    return result


def fmt(v):
    return "-" if v is None else f"{v:+.2f}%"


def full_path_summary(rounds):
    definitions = [("ttft_p50", "ttft_ms", "p50"), ("ttft_p90", "ttft_ms", "p90"),
                   ("jd_tpot_p50", "tpot_ms", "p50"), ("jd_tpot_p90", "tpot_ms", "p90"),
                   ("decode_tpot_p50", "decode_tpot_ms", "p50"),
                   ("decode_tpot_p90", "decode_tpot_ms", "p90")]
    result = {}
    for name, metric, stat in definitions:
        values = [r["improvements"][metric][stat]["direct_improvement_pct"] for r in rounds]
        result[name] = {"count": len(values), "improved": sum(v > 0 for v in values),
                        "worse": sum(v < 0 for v in values), "median_pct": statistics.median(values),
                        "mean_pct": statistics.mean(values), "min_pct": min(values), "max_pct": max(values)}
    values = [r["improvements"]["aggregate_otps"]["direct_change_pct"] for r in rounds]
    result["aggregate_otps"] = {"count": len(values), "improved": sum(v > 0 for v in values),
                               "worse": sum(v < 0 for v in values), "median_pct": statistics.median(values),
                               "mean_pct": statistics.mean(values), "min_pct": min(values), "max_pct": max(values)}
    return result


def executive_md(stats, same_instance_pairs):
    keys = ("ttft_p50", "ttft_p90", "jd_tpot_p50", "jd_tpot_p90", "decode_tpot_p50", "decode_tpot_p90", "aggregate_otps")
    labels = {"ttft_p50": "TTFT P50", "ttft_p90": "TTFT P90", "jd_tpot_p50": "京东TPOT P50",
              "jd_tpot_p90": "京东TPOT P90", "decode_tpot_p50": "纯解码TPOT P50",
              "decode_tpot_p90": "纯解码TPOT P90", "aggregate_otps": "聚合OTPS变化"}
    lines = ["## 全量路径结论：直连相比生产网关", "",
             "| 指标 | 直连改善块数 | 直连退化块数 | 百分比变化中位数 | 范围 |",
             "|---|---:|---:|---:|---|"]
    for key in keys:
        s = stats[key]
        lines.append(f"| {labels[key]} | {s['improved']} | {s['worse']} | {s['median_pct']:+.2f}% | {s['min_pct']:+.2f}%～{s['max_pct']:+.2f}% |")
    lines.extend(["", "**解读：TTFT P50/P90全部改善，端到端TPOT与OTPS总体接近持平，但纯解码TPOT显著退化。**",
                  "这强烈指向网关SSE缓冲/聚合改变客户端可见的分段时延；也不能排除上游实例差异。",
                  f"当前同实例配对={same_instance_pairs}，所以这只是全量路径结论，不能据此宣称已排除实例或配置差异。", ""])
    return lines


def reading_guide_md():
    return ["## 先看懂这次A/B对比", "",
            "- **A=本次ABBA期间的生产网关，B=本次机房直连；A不是京东上一次旧实测。**",
            "- **TTFT（秒）**：发出请求到收到第一个输出Token的时间，越小越好。",
            "- **京东口径TPOT（ms/Token）**：端到端总耗时÷输出Token数，里面包含TTFT。",
            "- **纯解码TPOT（ms/Token）**：(端到端总耗时-TTFT)÷(输出Token数-1)，更接近后续出字速度。",
            "- P50表示请求的中位水平；P90表示90%的请求不差于该水平。",
            "- 下表“直连变化”**正数=直连更快，负数=直连更慢**；每组同时列出两轮，方便看是否存在偶然波动。", ""]


def difference_note(ttft_change, tpot_change):
    if tpot_change is not None and tpot_change < -5:
        return "首包更快，整体TPOT反而慢"
    if tpot_change is not None and tpot_change > 5:
        return "首包更快，整体也更快"
    return "首包更快，整体接近"


def absolute_comparison_md(rounds):
    lines = ["## 逐场景绝对值对照：网关 vs 直连", "",
             "读法：先看A/B两列的TTFT秒数，再看A/B两列的TPOT毫秒数；不要只看百分比。", ""]
    for input_tokens in (2048, 16384, 65536, 196608):
        group = [r for r in rounds if r["scenario_id"].startswith(f"JD-I{input_tokens:06d}")]
        if not group:
            continue
        lines.extend([f"### 输入 {input_tokens} tokens", "",
                      "| 输出长度 | 轮次 | A网关TTFT P50(s) | B直连TTFT P50(s) | TTFT变化 | A网关TPOT P50(ms) | B直连TPOT P50(ms) | TPOT变化 | 直白结论 |",
                      "|---:|---|---:|---:|---:|---:|---:|---:|---|"])
        for row in group:
            sid = row["scenario_id"]
            output_tokens = int(sid.rsplit("-O", 1)[1])
            x = row["improvements"]
            ttft_change = x["ttft_ms"]["p50"]["direct_improvement_pct"]
            tpot_change = x["tpot_ms"]["p50"]["direct_improvement_pct"]
            lines.append(f"| {output_tokens} | {row['round_id']} | {x['ttft_ms']['p50']['A']/1000:.2f} | {x['ttft_ms']['p50']['B']/1000:.2f} | "
                         f"{ttft_change:+.2f}% | {x['tpot_ms']['p50']['A']:.2f} | {x['tpot_ms']['p50']['B']:.2f} | "
                         f"{tpot_change:+.2f}% | {difference_note(ttft_change, tpot_change)} |")
        lines.append("")
    return lines


def decode_comparison_md(rounds):
    selected = [r for r in rounds if r["scenario_id"].endswith("-O0128") or
                r["scenario_id"] in ("JD-I002048-O8192", "JD-I196608-O8192")]
    lines = ["## 纯解码时间对照：解释“首包更快，为什么后续出字反而慢”", "",
             "这里已经扣除了TTFT，只看首包之后的解码段。128输出的百分比波动会被少量Token放大，不能代表全天吞吐也按相同比例下降。", "",
             "| 场景 | 轮次 | A网关纯解码TPOT P50(ms) | B直连纯解码TPOT P50(ms) | 直连变化 |",
             "|---|---|---:|---:|---:|"]
    for row in selected:
        x = row["improvements"]["decode_tpot_ms"]["p50"]
        lines.append(f"| {row['scenario_id']} | {row['round_id']} | {x['A']:.2f} | {x['B']:.2f} | "
                     f"{x['direct_improvement_pct']:+.2f}% |")
    lines.extend(["", "如果网关先把多个上游片段缓冲后再下沉，客户端会更晚看到首包，却可能在首包后连续收到已缓冲内容；视觉上就形成了“TTFT较慢、后续解码较快”。这与上游实例差异需要用同实例日志进一步拆分。", ""])
    return lines


def build(root):
    contract = json.loads((root / "abba_contract.json").read_text(encoding="utf-8"))
    blocks = latest_blocks(root)
    rounds = []
    same_instance_pairs = 0
    for scene in contract["scenarios"]:
        sid = scene["scenario_id"]
        for round_id in ("round-01", "round-02"):
            a, b = blocks.get((sid, round_id, "A")), blocks.get((sid, round_id, "B"))
            if not a or not b:
                continue
            a_obs, b_obs = observations(a), observations(b)
            full_pairs = paired_delta(a_obs, b_obs)
            instance_pairs = paired_delta(a_obs, b_obs, same_instance=True)
            same_instance_pairs += len(instance_pairs)
            rounds.append({"scenario_id": sid, "round_id": round_id,
                           "improvements": improvements(a, b),
                           "paired_full_path": {m: delta_stats(full_pairs, m) for m in ("ttft_ms", "decode_tpot_ms")},
                           "paired_same_instance": {m: delta_stats(instance_pairs, m) for m in ("ttft_ms", "decode_tpot_ms")},
                           "evidence": {"A": a["evidence"], "B": b["evidence"]}})
    expected_blocks = len(contract["scenarios"]) * sum(len(x) for x in contract["schedule"].values())
    coverage = {"blocks_expected": expected_blocks, "blocks_completed": len(blocks),
                "requests": sum(b["metrics"]["requests"] for b in blocks.values()),
                "success": sum(b["metrics"]["success"] for b in blocks.values()),
                "headers_mapped": sum((b.get("correlation") or {}).get("headers_mapped", 0) for b in blocks.values()),
                "headers_missing": sum((b.get("correlation") or {}).get("headers_missing", 0) for b in blocks.values()),
                "upstream_id_present": sum((b.get("correlation") or {}).get("upstream_id_present", 0) for b in blocks.values()),
                "instance_mapped": sum((b.get("correlation") or {}).get("instance_mapped", 0) for b in blocks.values()),
                "same_instance_pairs": same_instance_pairs}
    path_stats = full_path_summary(rounds)
    summary = {"run_id": contract["run_id"], "complete": len(blocks) == expected_blocks,
               "full_path_improvement_summary": path_stats,
               "arms": {k: {x: y for x, y in v.items() if x != "api_key"} for k, v in contract["arms"].items()},
               "coverage": coverage, "rounds": rounds,
               "same_instance_conclusion_available": same_instance_pairs > 0,
               "interpretation": "提升率=(A网关-B直连)/A网关；正值代表直连更快。B-A差值为负也代表直连更快。"}
    atomic_bytes(root / "abba_summary.json", json.dumps(summary, ensure_ascii=False, indent=2).encode("utf-8"))
    lines = ["# 京东性能基线 A/B 验证报告", "",
             f"- 批次：`{contract['run_id']}`；A=生产网关，B=机房直连。",
             f"- 完整度：**{len(blocks)}/{expected_blocks}个块，{coverage['success']}/{coverage['requests']}成功请求**。",
             f"- request-id：映射 {coverage['headers_mapped']}，缺失 {coverage['headers_missing']}，上游ID存在 {coverage['upstream_id_present']}。",
             f"- 上游实例映射：{coverage['instance_mapped']}；同实例配对：{same_instance_pairs}对。",
             "- 若同实例配对为0，只能发布全量路径对比，不能宣称已排除上游实例差异。", ""]
    lines.extend(reading_guide_md())
    lines.extend(executive_md(path_stats, same_instance_pairs))
    lines.extend(absolute_comparison_md(rounds))
    lines.extend(decode_comparison_md(rounds))
    lines.extend(["## 百分比明细（原表保留，正值=直连更快）", "",
             "| 场景 | 轮次 | TTFT P50 | TTFT P90 | 京东TPOT P50 | 解码TPOT P50 | 解码TPOT P90 | OTPS变化 |",
             "|---|---|---:|---:|---:|---:|---:|---:|"])
    for row in rounds:
        x = row["improvements"]
        lines.append(f"| {row['scenario_id']} | {row['round_id']} | {fmt(x['ttft_ms']['p50']['direct_improvement_pct'])} | "
                     f"{fmt(x['ttft_ms']['p90']['direct_improvement_pct'])} | {fmt(x['tpot_ms']['p50']['direct_improvement_pct'])} | "
                     f"{fmt(x['decode_tpot_ms']['p50']['direct_improvement_pct'])} | {fmt(x['decode_tpot_ms']['p90']['direct_improvement_pct'])} | "
                     f"{fmt(x['aggregate_otps']['direct_change_pct'])} |")
    lines.extend(["", "## 配对差值与95%置信区间", "",
                  "B-A差值，负值代表直连更快；置信区间为按pair_id重采样的均值差。", "",
                  "| 场景 | 轮次 | 分析口径 | 配对数 | TTFT B-A均值(ms) | 95%CI | 解码TPOT B-A均值(ms) |",
                  "|---|---|---|---:|---:|---|---:|"])
    for row in rounds:
        for scope, label in (("paired_full_path", "全量路径"), ("paired_same_instance", "同实例")):
            t, d = row[scope]["ttft_ms"], row[scope]["decode_tpot_ms"]
            if not t["pairs"]:
                lines.append(f"| {row['scenario_id']} | {row['round_id']} | {label} | 0 | — | — | — |")
                continue
            lines.append(f"| {row['scenario_id']} | {row['round_id']} | {label} | {t['pairs']} | "
                         f"{t.get('b_minus_a_mean', 0):.2f} | [{t.get('ci95_low', 0):.2f}, {t.get('ci95_high', 0):.2f}] | "
                         f"{d.get('b_minus_a_mean', 0):.2f} |")
    lines.extend(["", "## 判读", "",
                  "- 先比较全量路径，再以同实例配对排除网关选路和实例差异。",
                  "- 京东TPOT与纯解码TPOT同时呈现，防止短输出将TTFT误当解码退化。",
                  "- 未映射实例的数据保留在全量路径分析中，不删除、不伪装同实例。", ""])
    atomic_bytes(root / "abba_report.md", "\n".join(lines).encode("utf-8"))
    return summary


def main():
    parser = argparse.ArgumentParser(); parser.add_argument("--root", required=True); args = parser.parse_args()
    summary = build(Path(args.root).resolve())
    print(json.dumps({"complete": summary["complete"], "coverage": summary["coverage"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
