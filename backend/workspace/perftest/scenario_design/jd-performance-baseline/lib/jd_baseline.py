#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""京东性能基线报告解析与统一指标口径；无网络依赖。"""
from __future__ import annotations

import hashlib
import json
import math
import re
from html.parser import HTMLParser
from pathlib import Path

INPUTS = (2048, 16384, 65536, 196608)
OUTPUTS = (128, 384, 1024, 3072, 8192)
CONCURRENCY = {2048: 50, 16384: 20, 65536: 10, 196608: 5}
REDLINE = 1.50


class ReportText(HTMLParser):
    """提取报告文本，忽略 CSS/JS，并保留 SVG title 的场景边界。"""

    def __init__(self):
        super().__init__()
        self.parts = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script"):
            self.skip += 1
        elif not self.skip and tag in ("title", "p", "div", "tr", "h1", "h2", "h3", "li", "br"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("style", "script") and self.skip:
            self.skip -= 1
        elif not self.skip and tag in ("title", "p", "div", "tr", "h1", "h2", "h3", "li"):
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def scenario_id(input_tokens: int, output_tokens: int) -> str:
    return f"JD-I{input_tokens:06d}-O{output_tokens:04d}"


def request_count(input_tokens: int) -> int:
    """至少30个样本且至少两个满并发波次；20组合计1000请求。"""
    return max(30, 2 * CONCURRENCY[input_tokens])


def extract_report(report_path) -> dict:
    report_path = Path(report_path)
    raw = report_path.read_bytes()
    parser = ReportText()
    parser.feed(raw.decode("utf-8"))
    text = "\n".join(x.strip() for x in "".join(parser.parts).splitlines() if x.strip())
    job = re.search(r"官方性能基线 · (JOB_[A-Z0-9_]+)", text)
    sections = {
        "ttft": text.split("TTFT P50 / P90", 1)[1].split("TPOT P50 / P90", 1)[0],
        "tpot": text.split("TPOT P50 / P90", 1)[1].split("请求成功率", 1)[0],
        "success": text.split("请求成功率", 1)[1],
    }
    scenes = {scenario_id(i, o): {
        "scenario_id": scenario_id(i, o), "input_tokens": i, "output_tokens": o,
        "concurrency": CONCURRENCY[i], "planned_requests": request_count(i),
        "official": {"ttft_ms": {}, "tpot_ms": {}, "success_rate_pct": None},
        "jd_previous": {"ttft_ms": {}, "tpot_ms": {}, "success_rate_pct": None},
    } for i in INPUTS for o in OUTPUTS}
    pattern = re.compile(
        r"输入\s*([\d,]+)\s*/\s*输出\s*([\d,]+)\s*·\s*(基线|实测)\s*"
        r"(P50|P90|成功率)：\s*([\d.]+)\s*(秒|ms/token|%)?")
    for metric, section in sections.items():
        for match in pattern.finditer(section):
            i = int(match.group(1).replace(",", ""))
            o = int(match.group(2).replace(",", ""))
            sid = scenario_id(i, o)
            if sid not in scenes:
                continue
            target = scenes[sid]["official" if match.group(3) == "基线" else "jd_previous"]
            stat, value, unit = match.group(4), float(match.group(5)), match.group(6)
            if metric == "success" and stat == "成功率":
                target["success_rate_pct"] = value
            elif stat in ("P50", "P90"):
                field = "ttft_ms" if metric == "ttft" else "tpot_ms"
                target[field][stat.lower()] = value * 1000.0 if unit == "秒" else value
    problems = []
    for sid, scene in scenes.items():
        for source in ("official", "jd_previous"):
            for metric in ("ttft_ms", "tpot_ms"):
                if set(scene[source][metric]) != {"p50", "p90"}:
                    problems.append(f"{sid}:{source}:{metric}")
    if problems:
        raise ValueError("基线提取不完整: " + ", ".join(problems[:10]))
    return {
        "schema_version": 1,
        "report_name": report_path.name,
        "report_sha256": hashlib.sha256(raw).hexdigest(),
        "official_job_id": job.group(1) if job else None,
        "scope": "仅性能准入基线测试，不包含契约、错误契约或其他分组",
        "target_model": "kimi-k3.1-pro",
        "previous_supplier_model": "Kimi-K3.1-Pro",
        "previous_endpoint": "https://www.jsbjtoken.com",
        "definitions": {
            "ttft_ms": "流式首Token延迟；P50/P90采用线性插值分位数",
            "tpot_ms": "每请求端到端latency÷completion_tokens，与既有DeepTutor固定IO口径及报告数值形态一致",
            "d_ttft": "实测TTFT÷官方TTFT，分别计算P50和P90",
            "d_tpot": "实测TPOT÷官方TPOT，分别计算P50和P90",
            "aggregate_otps": "成功请求completion_tokens合计÷(最后完成时间-最早开始时间)",
            "request_otps": "每请求completion_tokens÷latency；其退化系数与TPOT互为倒数",
            "d_otps": "报告未发布官方OTPS数值或独立公式，不虚构官方差距；只输出实测OTPS与可明确标注的TPOT倒数推导",
            "percentile": "排序后按(n-1)*p线性插值",
            "redline": "D>1.50为未通过；1.25<D≤1.50为告警；1.05<D≤1.25为关注；D<1.05为持平",
            "sampling_difference": "京东报告总计645请求但未公开每组样本数；本轮1000请求，保证每组至少30样本且不少于2个满并发波次",
        },
        "scenarios": list(scenes.values()),
    }


def percentile(values, p: float):
    values = sorted(float(v) for v in values)
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    position = (len(values) - 1) * p
    low = int(math.floor(position))
    high = int(math.ceil(position))
    if low == high:
        return values[low]
    fraction = position - low
    return values[low] * (1.0 - fraction) + values[high] * fraction


def degradation(measured, baseline):
    if measured is None or not baseline:
        return None
    return measured / baseline


def grade(d_value):
    if d_value is None:
        return "not_evaluable"
    if d_value > REDLINE:
        return "fail"
    if d_value > 1.25:
        return "warning"
    if d_value >= 1.05:
        return "attention"
    return "parity"


def compare_scene(scene, measured_ttft, measured_tpot) -> dict:
    result = {}
    for metric, values in (("ttft", measured_ttft), ("tpot", measured_tpot)):
        result[metric] = {}
        for stat in ("p50", "p90"):
            measured = values.get(stat)
            baseline = scene["official"][metric + "_ms"][stat]
            d_value = degradation(measured, baseline)
            result[metric][stat] = {
                "measured": measured, "official": baseline,
                "d": d_value, "grade": grade(d_value),
                "previous_jd": scene["jd_previous"][metric + "_ms"][stat],
            }
    return result


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("report")
    ap.add_argument("output")
    args = ap.parse_args()
    data = extract_report(args.report)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"scenarios": len(data["scenarios"]), "official_job_id": data["official_job_id"],
                      "report_sha256": data["report_sha256"], "output": str(output)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
