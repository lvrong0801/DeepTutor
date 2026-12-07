# -*- coding: utf-8 -*-
"""只在阿里云压测机做串行、小输出Token校准；不会启动并发爬升。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os

from config import MODEL_ID, SCENARIOS, SUITE, TAIL, TOPICS
from core import (atomic_json, calibration_probes, init_audit,
                  stream_chat, utc_iso, write_audit)


def calibrate(runtime, request_fn, rounds=6):
    if os.name == "nt" and not runtime.get("allow_offline"):
        raise RuntimeError("禁止从Windows压测/探活生产网关")
    runtime["model"] = MODEL_ID
    runtime["topics"], runtime["tail"] = TOPICS, TAIL
    runtime.setdefault("cache_warmups", 4)
    runtime.setdefault("prefix_ratio", .90)
    runtime["inputs"] = {s["id"]: {
        "scenario_id": s["id"], "input_scale": 1.0,
        "prefix_ratio": float(runtime["prefix_ratio"]), "seed": 20261123,
    } for s in SCENARIOS}
    audit_path = os.path.join(runtime["results_dir"], "calibration_probes.db")
    os.makedirs(runtime["results_dir"], exist_ok=True)
    if os.path.exists(audit_path) or os.path.exists(os.path.join(runtime["results_dir"], "calibration.json")):
        raise FileExistsError("已有校准证据，必须人工归档后使用新的校准目录")
    audit = init_audit(audit_path)
    audit_probe = 0

    def execute(scenario):
        nonlocal audit_probe
        probes = calibration_probes(scenario, runtime)
        # 前缀在各重排后的句段间天然稳定；两个等长代表采样足够校准本合成语料。
        msg = probes[0]
        trace = request_fn(runtime["url"], runtime["api_keys"][0], MODEL_ID,
                           msg, 1, scenario["read_timeout_s"], audit_probe, 0)
        trace["phase"] = "probe"
        write_audit(audit, trace)
        audit_probe += 1
        if not trace["success"]:
            raise RuntimeError(f"{scenario['id']} 探针失败：{trace['error']} {trace['error_detail']}")
        fingerprint = hashlib.sha256(msg[0]["content"].encode("utf-8")).hexdigest()
        runtime["inputs"][scenario["id"]].update(last_probe=fingerprint,
                                                last_probe_usage=trace["prompt_tokens"])
        return trace["prompt_tokens"]

    try:
        for rnd in range(rounds):
            for scenario in SCENARIOS:
                os.makedirs(os.path.join(runtime["results_dir"], scenario["id"]), exist_ok=True)
                if runtime["inputs"][scenario["id"]].get("status") == "pass" and rnd > 0:
                    continue
                target = scenario["input_tokens"]
                actual = execute(scenario)
                if not isinstance(actual, int) or actual <= 0:
                    raise RuntimeError(f"{scenario['id']} 服务端usage.prompt_tokens无效")
                entry = runtime["inputs"][scenario["id"]]
                prior = float(entry.get("input_scale", 1.0))
                ratio = target / actual
                entry["input_scale"] = prior * ratio
                entry["server_prompt_tokens"] = actual
                entry["error_pct"] = (actual - target) * 100.0 / target
                record = {"round": rnd, "input_scale": prior, "server_prompt_tokens": actual,
                          "ratio_applied": ratio, "error_pct": entry["error_pct"], "time": utc_iso()}
                atomic_json(os.path.join(runtime["results_dir"], scenario["id"],
                                         f"calibration_round_{rnd}.json"), record)
                print(f"[{scenario['id']}/round{rnd}] {actual}/{target}, scale={prior:.6f}", flush=True)
                if abs(actual - target) / target <= float(runtime.get("input_tolerance_pct", 5)) / 100:
                    if entry.get("status") != "pass":
                        entry["status"] = "pass"
                        # 最终比例必须直接对应一次实测usage，不能把上一个比例的结果复用。
                        actual = execute(scenario)
                        if not isinstance(actual, int) or actual <= 0:
                            raise RuntimeError(f"{scenario['id']} 最终校准usage无效")
                        entry["server_prompt_tokens"] = actual
                        entry["error_pct"] = (actual - target) * 100.0 / target
                        record = {"round": rnd, "input_scale": entry["input_scale"],
                                  "server_prompt_tokens": actual, "ratio_applied": 1.0,
                                  "error_pct": entry["error_pct"], "verification": True,
                                  "time": utc_iso()}
                        atomic_json(os.path.join(runtime["results_dir"], scenario["id"],
                                                f"calibration_final_{rnd}.json"), record)
                        if abs(actual - target) / target > float(runtime.get("input_tolerance_pct", 5)) / 100:
                            entry["status"] = "retry"
                            entry["input_scale"] *= target / actual
            if all(runtime["inputs"][s["id"]].get("status") == "pass" for s in SCENARIOS):
                break
        failed = [s["id"] for s in SCENARIOS if runtime["inputs"][s["id"]].get("status") != "pass"]
        if failed:
            raise RuntimeError(f"输入校准未收敛：{failed}，拒绝正式压测")
    finally:
        audit.close()
    return persist_calibration(runtime)


def persist_calibration(runtime):
    calibration = {}
    for scenario in SCENARIOS:
        entry = runtime["inputs"][scenario["id"]]
        # 每个最终比例都有对应的最后实测usage，不能将估计值记录成服务端实测。
        messages = calibration_probes(scenario, runtime)
        if entry.get("status") != "pass":
            raise ValueError(f"{scenario['id']} 校准不通过，禁止写入正式配置")
        record = {
            "status": "pass", "model": MODEL_ID, "target_input_tokens": scenario["input_tokens"],
            "server_prompt_tokens": entry["server_prompt_tokens"],
            "final_input_scale": entry["input_scale"], "prefix_ratio": entry["prefix_ratio"],
            "seed": entry["seed"],
            "generation_sha256": hashlib.sha256(messages[0][0]["content"].encode("utf-8")).hexdigest(),
            "probe_db": "results/calibration_probes.db", "sample_message_count": 1,
            "max_active_probe_concurrency": 1, "verified_at": utc_iso(),
        }
        fingerprint = hashlib.sha256(messages[0][0]["content"].encode("utf-8")).hexdigest()
        if (record["generation_sha256"] != entry.get("last_probe") or
                record["server_prompt_tokens"] != entry.get("last_probe_usage")):
            raise ValueError(f"{scenario['id']} 校准usage与最终消息指纹不一致")
        calibration[scenario["id"]] = record
    runtime["calibration"] = calibration
    runtime["input_scales"] = {key: value["final_input_scale"] for key, value in calibration.items()}
    atomic_json(os.path.join(runtime["results_dir"], "calibration.json"), calibration)
    return runtime


def main():
    ap = argparse.ArgumentParser(description=f"{SUITE} / {MODEL_ID} 输入长度校准")
    ap.add_argument("--config", default="/root/perftest/mobile_perf/runtime.json")
    ap.add_argument("--results-dir", default="/root/perftest/mobile_perf/results")
    args = ap.parse_args()
    if os.name == "nt":
        ap.error("只能在阿里云压测机执行，本地仅可运行 --help 查看入口")
    if os.path.realpath(args.results_dir) != os.path.realpath("/root/perftest/mobile_perf/results"):
        ap.error("校准结果必须在 /root/perftest/mobile_perf/results")
    with open(args.config, encoding="utf-8") as stream:
        runtime = json.load(stream)
    if not runtime.get("api_keys"):
        ap.error("runtime.json 缺少 key 池")
    runtime["results_dir"] = os.path.abspath(args.results_dir)
    if os.path.exists(os.path.join(runtime["results_dir"], "calibration_probes.db")):
        ap.error("已有校准数据库，先归档并改用新根目录；不覆盖原始证据")
    calibrate(runtime, stream_chat)
    runtime.pop("inputs", None)
    runtime.pop("_probe_cache", None)
    atomic_json(args.config, runtime)
    print("七场景校准通过；配置已保存，正式入口 runner.py --all")


if __name__ == "__main__":
    main()
