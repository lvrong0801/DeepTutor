# -*- coding: utf-8 -*-
"""在阿里云压测机执行：--all 是完整入口，--scenario 仅运行选定场景。"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from config import (CACHE_VARIANTS, CACHE_WARMUPS, DEFAULT_CAP, DEFAULT_KEY_LIMIT,
                    DEFAULT_MAX_CONCURRENCY, LADDER, MODEL_ID, SCENARIOS, SUITE, TAIL, TOPICS)
from core import (WARMUP_INDEX_BASE, allocate_keys, aggregate, atomic_json, contract_violations,
                  read_audit, run_tier, utc_iso)


def concurrency_ladder(total_cap=DEFAULT_CAP, key_limit=DEFAULT_KEY_LIMIT,
                       key_count=None, ceiling=DEFAULT_MAX_CONCURRENCY):
    """基础档完整到256；继续翻倍直到资源/显式上限或服务端成功率停止。"""
    total_cap = int(total_cap)
    key_limit = int(key_limit)
    ceiling = int(ceiling or 0)
    if (total_cap <= 0 or key_limit <= 0 or ceiling < 0 or
            key_count is not None and (not isinstance(key_count, int) or
                                       isinstance(key_count, bool) or key_count <= 0)):
        raise ValueError("档位、Key数量、Key分摊阈值或规划上限无效")
    if ceiling:
        tiers = [value for value in LADDER if value <= ceiling]
        value = 512
        while value <= ceiling:
            tiers.append(value)
            value *= 2
        if not tiers:
            raise ValueError("规划上限不能小于最低并发档1")
        return tiers
    if total_cap < 256:
        return [value for value in LADDER if value <= total_cap]
    if ceiling and ceiling < 256:
        raise ValueError("生产探测范围必须含名义最高档256")
    tiers = list(LADDER)
    if ceiling:
        value = 512
        while value <= ceiling:
            tiers.append(value)
            value *= 2
    elif key_count:
        # 静态展示只给当前资源允许的第一个扩展档；真正逐档扩展由run_scenario完成。
        value = 512
        try:
            allocate_keys([str(index) for index in range(key_count)], value, key_limit)
            tiers.append(value)
        except ValueError:
            pass
    return tiers


def deployment_config():
    return {"suite": SUITE, "model": MODEL_ID, "scenarios": SCENARIOS,
            "requested_ladder": list(LADDER), "requests_multiplier": 4,
            "extension_policy": "success_rate<90%停档；256后继续倍增；不因TTFT/TPOT停档",
            "key_limit_semantics": "可选客户端分片阈值，不是实测单Key或模型上限",
            "continuation": "没有人为扩展上限时动态增档；资源不足仅表示模型边界未探明"}


def scenario_by_selector(value):
    token = str(value).strip().lower().removeprefix("s")
    for scenario in SCENARIOS:
        if token == str(scenario["number"]) or value == scenario["name"]:
            return scenario
    raise ValueError("场景只能是1..7或完整场景名")


def input_contract(scenario, runtime):
    calibration = (runtime.get("calibration") or {}).get(scenario["id"]) or {}
    if calibration and not runtime.get("no_calibrated_guard"):
        return {
            "scenario_id": scenario["id"], "input_scale": calibration["final_input_scale"],
            "prefix_ratio": float(runtime["prefix_ratio"]), "seed": 20261123,
            "generation_sha256": calibration["generation_sha256"],
            "server_prompt_tokens": calibration["server_prompt_tokens"],
        }
    return {
        "scenario_id": scenario["id"],
        "input_scale": (runtime.get("input_scales") or {}).get(scenario["id"], 1.0),
        "prefix_ratio": float(runtime.get("prefix_ratio", .90)), "seed": 20261123,
    }


def runtime_for(args, scenarios):
    if not args.config:
        raise ValueError("运行需要 --config")
    with open(args.config, encoding="utf-8") as stream:
        runtime = json.load(stream)
    if args.allow_offline:
        from urllib.parse import urlparse
        endpoint = urlparse(runtime.get("url", ""))
        if (endpoint.scheme != "mock" and
                not (endpoint.scheme in ("http", "https") and
                     endpoint.hostname in ("127.0.0.1", "localhost", "::1"))):
            raise ValueError("--allow-offline只允许mock://或本机回环HTTP地址")
    if not args.allow_offline and (os.name == "nt" or
                                   os.path.realpath(args.expected_remote_root) != os.path.realpath("/root/perftest/mobile_perf/results")):
        raise RuntimeError("禁止从Windows/非Linux压测机向生产网关压测；请推送到阿里云压测机")
    print("[安全] 执行入口只允许压测机；本脚本不会写消息，不主动调度其他压测队列。", flush=True)
    if os.path.realpath(args.results_dir) != os.path.realpath(args.expected_remote_root):
        raise RuntimeError("正式运行的输出必须在预期的独立压测目录内")
    runtime.update(topics=TOPICS, tail=TAIL, model=MODEL_ID,
                   allow_offline=bool(args.allow_offline), results_dir=args.results_dir)
    runtime.setdefault("cache_warmups", CACHE_WARMUPS)
    runtime["cache_warmups"] = max(CACHE_VARIANTS, int(runtime["cache_warmups"]))
    runtime["prefix_ratio"] = float(runtime.get("prefix_ratio", .90))
    runtime["key_limit"] = int(runtime.get("key_limit", DEFAULT_KEY_LIMIT))
    runtime["concurrency_cap"] = int(runtime.get("concurrency_cap", DEFAULT_CAP))
    runtime.setdefault("cooldown_s", 30)
    runtime.setdefault("input_tolerance_pct", 5.0)
    if not .90 <= runtime["prefix_ratio"] <= .95:
        raise ValueError("共享前缀配比需在90%~95%，实际命中率须独立达到90%")
    runtime["max_concurrency"] = int(runtime.get("max_concurrency", DEFAULT_MAX_CONCURRENCY))
    if (runtime["concurrency_cap"] <= 0 or runtime["key_limit"] <= 0 or
            runtime["cache_warmups"] < CACHE_VARIANTS or runtime["max_concurrency"] < 0):
        raise ValueError("并发、Key分摊或缓存预热配置无效")
    keys = runtime.get("api_keys") or []
    if len(keys) != len(set(keys)):
        raise ValueError("API key池不能含重复Key，不允许虚增分片")
    if not args.allow_offline:
        if not keys or not runtime.get("url", "").startswith(("http://", "https://")):
            raise ValueError("运行配置缺少API key池或URL无效")
        for tier in LADDER:
            if tier <= runtime["concurrency_cap"]:
                allocate_keys(keys, tier, runtime["key_limit"])
        if not runtime.get("calibration"):
            raise RuntimeError("缺服务端Token校准，必须先运行calibrate.py")
    # 只选择执行场景，但加载全套校准合同，供缓存场景只读回放其基准审计。
    for scenario in SCENARIOS:
        if scenario["model"] != MODEL_ID:
            raise ValueError("网关模型ID被改动，拒绝运行")
        check_calibration(runtime, scenario, args.allow_offline)
        runtime.setdefault("inputs", {})[scenario["id"]] = input_contract(scenario, runtime)
    return runtime


def check_calibration(runtime, scenario, allow_offline):
    if allow_offline:
        return
    record = runtime["calibration"].get(scenario["id"])
    if not record or record.get("status") != "pass":
        raise RuntimeError(f"{scenario['id']} 无有效的服务端Token校准")
    if record.get("model") != MODEL_ID:
        raise RuntimeError("Token校准与目标模型不一致")
    target = scenario["input_tokens"]
    tolerance = float(runtime["input_tolerance_pct"])
    if not target * (1 - tolerance / 100) <= record["server_prompt_tokens"] <= target * (1 + tolerance / 100):
        raise RuntimeError(f"{scenario['id']} 输入校准超出±{tolerance}%")
    if record.get("final_input_scale", 0) <= 0:
        raise RuntimeError("最终输入校准比例缺失")
    if record.get("seed") != 20261123 or not record.get("generation_sha256"):
        raise RuntimeError("校准固定种子或最终输入指纹缺失")
    if scenario["prefix_cache_target_pct"] and record.get("prefix_ratio") != runtime["prefix_ratio"]:
        raise RuntimeError("缓存配比已改变，需重新校准")


def scenario_header(scenario, tiers, runtime):
    public_config = {key: value for key, value in runtime.items()
                     if not key.startswith("_") and key not in (
                         "api_key", "api_keys", "topics", "calibration", "tail", "inputs", "inputs_cache")}
    return {
        "contract": "mobile-perf-suite-v1", "suite": SUITE, "model": MODEL_ID,
        "scenario_id": scenario["id"], "scenario_name": scenario["name"],
        "scenario_definition": dict(scenario), "planned_tiers": list(tiers),
        "requests_per_tier": {str(t): t * 4 for t in tiers}, "tiers": [],
        "key_pool_size": len(runtime.get("api_keys") or []),
        "per_key_limit": int(runtime["key_limit"]),
        "key_limit_semantics": "客户端分片阈值，不代表实测模型/网关单Key上限",
        "concurrency_cap": int(runtime["concurrency_cap"]),
        "max_concurrency": int(runtime["max_concurrency"]),
        "service_boundary_proven": False, "boundary_detail": None,
        "completed_tiers": [], "cache_comparison_status": None, "cache_benefit": None,
        "suite_status": "running", "started_at": utc_iso(), "config": public_config,
        "input_design": ("90%固定共享前缀+10%变化尾部；同档先完成独立预热，正式统计不含预热"
                         if scenario["prefix_cache_target_pct"] else "等长语料按请求序号重排，保持互异输入"),
        "judgement": "平均TTFT/平均TPOT严格小于；成功率<90%停档；缓存场景的实测命中也必须>=90%",
        "input_contract": input_contract(scenario, runtime), "completed_at": None, "result": None,
    }


def valid_existing(scenario, runtime, concurrency):
    directory = os.path.join(runtime["results_dir"], scenario["id"], f"c{concurrency}")
    path, audit_path = os.path.join(directory, "result.json"), os.path.join(directory, "requests.db")
    if not os.path.isfile(path) and not os.path.exists(audit_path):
        return None
    if not os.path.isfile(path) or not os.path.isfile(audit_path):
        raise RuntimeError(f"不完整档位已存在，必须人工归档后再重跑：{directory}")
    try:
        with open(path, encoding="utf-8") as stream:
            result = json.load(stream)
        meta, rows = read_audit(audit_path)
        probes = [row for row in rows if row["phase"] == "probe"]
        warmups = [row for row in rows if row["phase"] == "warmup"]
        measured = [row for row in rows if row["phase"] == "measurement"]
        current_contract = json.dumps(runtime["inputs"][scenario["id"]], ensure_ascii=False, sort_keys=True)
        expected = concurrency * 4
        expected_keys, expected_workers = allocate_keys(
            runtime.get("api_keys") or [], concurrency, int(runtime["key_limit"]))
        import hashlib
        expected_fingerprints = [hashlib.sha256(key.encode("utf-8")).hexdigest() for key in expected_keys]
        expected_warmups = int(runtime["cache_warmups"]) if scenario["prefix_cache_target_pct"] else 0
        measurement_indices = [(i, "measurement") for i in range(expected)]
        warmup_indices = [(WARMUP_INDEX_BASE + i, "warmup") for i in range(expected_warmups)]
        checks = {
            "contract": (result["contract"] == "mobile-perf-v2" and
                         meta.get("contract") == "mobile-perf-v2"),
            "scenario": result["scenario"] == scenario and json.loads(meta["scenario"]) == scenario,
            "model": meta.get("model") == MODEL_ID,
            "concurrency": int(meta["concurrency"]) == concurrency == result["concurrency"],
            "plan": int(meta["planned_requests"]) == expected == int(meta["measured_requests"]),
            "input_contract": meta.get("input_contract") == current_contract,
            "input_scale": meta["input_scale"] == str(runtime["inputs"][scenario["id"]].get("input_scale")),
            "samples": [(row["request_index"], row["phase"]) for row in measured] == measurement_indices,
            "warmups": [(row["request_index"], row["phase"]) for row in warmups] == warmup_indices,
            "warmup_count": len(warmups) == result["warmup_count"] == expected_warmups,
            "audit_count": result["audit_rows"] == len(rows) == expected + expected_warmups,
            "fingerprint": result["input_fingerprint"] == meta["input_fingerprint"],
            "complete": bool(result.get("completed")) and meta.get("complete") == "true",
            "wall_s": result["wall_s"] > 0 and float(meta["wall_s"]) == result["wall_s"],
            "no_probes": not probes and meta.get("warmups_included") == "false",
            "key_plan": (int(meta.get("key_count", 0)) == len(expected_keys) and
                         int(meta.get("key_limit", 0)) == int(runtime["key_limit"])),
            "key_workers": json.loads(meta.get("key_worker_counts", "null")) == expected_workers,
            "key_fingerprints": json.loads(meta.get("key_fingerprints", "null")) == expected_fingerprints,
            "key_summary": (result["summary"].get("key_fingerprints") == expected_fingerprints and
                            result["summary"].get("key_worker_counts") == expected_workers and
                            result["summary"].get("key_request_counts") == [value * 4 for value in expected_workers]),
            "observed_key_peak": json.loads(meta.get("observed_key_concurrency", "null")) == expected_workers,
            "observed_total_peak": int(meta.get("observed_concurrency", 0)) == concurrency,
            "row_order": [(row["request_index"], row["phase"]) for row in rows] == warmup_indices + measurement_indices,
        }
        if not all(checks.values()):
            raise ValueError("合同/样本/输入比例/原始终端锚点不一致: " +
                             ", ".join(k for k, good in checks.items() if not good))
        replay = aggregate(measured, scenario, concurrency, result["wall_s"])
        saved_summary = dict(result["summary"])
        for key in ("key_count", "key_fingerprints", "key_limit", "observed_key_concurrency"):
            if key not in saved_summary:
                raise ValueError("缺少多Key汇总证据: " + key)
            replay[key] = saved_summary[key]
        if replay != saved_summary:
            raise ValueError("SQLite回放的指标与原JSON不一致")
        return result
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"原档位不可信，拒绝跳过：{path}: {exc}") from exc


def run_scenario(scenario, runtime, tiers, request_fn=None):
    if runtime.get("allow_offline") and request_fn is not None:
        runtime["_offline_request_wrapper"] = request_fn
    directory = os.path.join(runtime["results_dir"], scenario["id"])
    os.makedirs(directory, exist_ok=True)
    summary_path = os.path.join(directory, "summary.json")
    runtime.setdefault("concurrency_cap", max(tiers) if tiers else DEFAULT_CAP)
    runtime.setdefault("max_concurrency", 0)
    runtime.setdefault("key_limit", DEFAULT_KEY_LIMIT)
    runtime.setdefault("extend_on_pass", False)
    nominal_cap = int(runtime["concurrency_cap"])
    if not tiers:
        raise ValueError("场景至少需要一个并发档位")
    if any(int(tier) <= 0 for tier in tiers):
        raise ValueError("并发档必须为正整数")
    tiers = [int(tier) for tier in tiers if int(tier) <= nominal_cap]
    if not tiers:
        raise ValueError("指定并发档均超出本次并发起点配置")
    if os.path.exists(summary_path):
        with open(summary_path, encoding="utf-8") as stream:
            result = json.load(stream)
        terminal = result.get("suite_status") in ("completed", "stopped", "stopped_resource", "stopped_plan")
        if result["completed_tiers"] != [row["concurrency"] for row in result["tiers"]]:
            raise RuntimeError("已有汇总与逐档执行不一致，拒绝复用")
        if (terminal and not result.get("result") or not result.get("planned_tiers") or
                result["contract"] != "mobile-perf-suite-v1" or
                result["scenario_id"] != scenario["id"] or
                result["scenario_definition"] != scenario or
                result["input_contract"] != input_contract(scenario, runtime) or
                any(row["concurrency"] > result["planned_tiers"][-1] for row in result["tiers"])):
            raise RuntimeError("已有终态、输入合同或扩展计划无效")
        replayed = [valid_existing(scenario, runtime, concurrency) for concurrency in result["completed_tiers"]]
        if replayed != result["tiers"]:
            raise RuntimeError("内嵌档位与SQLite重放不一致，拒绝继续")
    else:
        result = scenario_header(scenario, tiers, runtime)
        if (runtime.get("extend_on_pass") and tiers and tiers[-1] >= nominal_cap == 256 and
                tiers[-1] in LADDER and not tiers[-1] == 512):
            # 发布配置仅展示名义档；重启后仍需保留已达256后的下一扩展计划。
            next_value = 512
            try:
                allocate_keys(runtime.get("api_keys") or [], next_value, runtime["key_limit"])
                if next_value not in tiers:
                    tiers.append(next_value)
                    result["planned_tiers"].append(next_value)
                    result["requests_per_tier"][str(next_value)] = next_value * 4
            except ValueError:
                pass
        atomic_json(summary_path, result)
    while True:
        pending = [row for row in result["planned_tiers"]
                   if row not in result["completed_tiers"]]
        if pending:
            concurrency = pending[0]
        elif result.get("suite_status") == "running":
            if not runtime.get("extend_on_pass"):
                break
            concurrency = result["planned_tiers"][-1] * 2
            limit = int(runtime.get("max_concurrency") or 0)
            if limit and concurrency > limit:
                result.update(suite_status="stopped_plan", stop_reason=
                    f"已执行到最后显式规划档c{result['planned_tiers'][-1]}；服务端未出现成功率停点；模型上限未探明",
                    boundary_detail="显式探测规划边界，不是模型性能上限")
                break
            try:
                selected, workers = allocate_keys(
                    runtime.get("api_keys") or [], concurrency, runtime["key_limit"])
                result["last_key_allocation"] = {
                    "concurrency": concurrency, "key_count": len(selected), "worker_counts": workers}
            except ValueError as exc:
                result.update(suite_status="stopped_resource", stop_reason=str(exc) + "；模型上限未探明",
                              next_concurrency=concurrency,
                              boundary_detail="请求侧Key池不足；成功率拐点未出现；模型上限未探明")
                break
            result["planned_tiers"].append(concurrency)
            result["requests_per_tier"][str(concurrency)] = concurrency * 4
        else:
            break
        print(f"\n[{scenario['name']} / c{concurrency}] {concurrency * 4}个正式请求", flush=True)
        tier = valid_existing(scenario, runtime, concurrency)
        if tier is None:
            tier = run_tier(scenario, runtime, concurrency, request_fn=request_fn)
        else:
            print(f"[{scenario['id']} / c{concurrency}] 审计回放通过", flush=True)
        result["tiers"].append(tier)
        result["completed_tiers"] = [row["concurrency"] for row in result["tiers"]]
        flat = tier["summary"]
        if flat["stop_trigger"]:
            result.update(suite_status="stopped", stopped_at=concurrency,
                          stop_reason=flat["stop_reason"], service_boundary_proven=True,
                          boundary_detail="按合同成功率<90%记录服务端请求成功率停止点；不能等同硬件或全局模型极限")
            print(f"[{scenario['id']} / c{concurrency}] {flat['stop_reason']}，停止爬升", flush=True)
            atomic_json(summary_path, result)
            break
        elif runtime.get("extend_on_pass", True) and concurrency >= nominal_cap:
            result["extend_probe"] = True
        atomic_json(summary_path, result)
    passes = [row["concurrency"] for row in result["tiers"] if row["summary"]["tier_pass"]]
    result.update(max_pass_concurrency=max(passes, default=None),
                  max_completed_concurrency=max((row["concurrency"] for row in result["tiers"]), default=None),
                  highest_slo_concurrency=max(passes, default=None),
                  completed_tiers=[row["concurrency"] for row in result["tiers"]],
                  infra_pass=all(row["summary"].get("infrastructure_clean") is True for row in result["tiers"]))
    native_pass = (len(result["tiers"]) > 0 and len(passes) == len(result["tiers"]) and result["infra_pass"])
    result["native_pass"] = native_pass
    result["result"] = ("待继承核验" if scenario.get("compare_to") and native_pass else
                        "达标" if native_pass else "不达标")
    if scenario.get("compare_to"):
        result["inheritance_pass"] = None
        if result["suite_status"] == "running":
            result["cache_comparison_status"] = "待同档基准审计回放后核验继承准出"
    if result["suite_status"] == "running":
        result.update(suite_status="stopped_plan", stop_reason="显式配置仅完成基础档；服务端边界未探明")
    result["completed_at"] = utc_iso()
    atomic_json(summary_path, result)
    return result


def cache_comparison(current, baseline):
    """缓存自身先按被继承场景的阈值验收，再展示同档基线的实测比较。"""
    if not baseline or baseline.get("scenario_id") != current["scenario_definition"]["compare_to"]:
        return None
    if ((baseline.get("input_contract") or {}).get("input_scale") !=
            (current.get("input_contract") or {}).get("input_scale")):
        return None
    if (baseline.get("input_contract") or {}).get("seed") != (current.get("input_contract") or {}).get("seed"):
        return None
    rows = {row["concurrency"]: row["summary"] for row in baseline.get("tiers", [])}
    output = []
    for tier in current.get("tiers", []):
        other = rows.get(tier["concurrency"])
        if not other:
            continue
        cached = tier["summary"]
        inherited = dict(baseline["scenario_definition"], prefix_cache_target_pct=None)
        # 复用原生档位判定：S6继承S4，S7继承S5，不另行放宽/重复实现阈值。
        inherited_reasons = contract_violations(inherited, cached)
        baseline_reasons = contract_violations(inherited, other)

        def reduction(key):
            original, cached_value = other.get(key), cached.get(key)
            return ((original - cached_value) * 100.0 / original
                    if original and cached_value is not None else None)

        output.append({
            "concurrency": tier["concurrency"], "cached_hit_pct": cached["kv_cache_hit_pct"],
            "ttft_reduction_pct": reduction("ttft_avg_ms"),
            "tpot_reduction_pct": reduction("tpot_avg_ms"),
            "baseline_ttft_limit_ms": baseline["scenario_definition"]["ttft_limit_ms"],
            "baseline_tpot_limit_ms": baseline["scenario_definition"]["tpot_limit_ms"],
            "baseline_success_min_pct": inherited["success_min_pct"],
            "baseline_ttft_avg_ms": other["ttft_avg_ms"],
            "baseline_tpot_avg_ms": other["tpot_avg_ms"],
            "baseline_success_pct": other["success_pct"],
            "cached_requirement_pass": not inherited_reasons,
            "cached_requirement_reasons": inherited_reasons,
            "baseline_contract_pass": not baseline_reasons,
            "baseline_contract_reasons": baseline_reasons,
        })
    return output


def finalize_cache_comparison(current, baseline):
    """保存同档继承证据，并将继承准出纳入缓存场景最终结论。"""
    if not current["scenario_definition"].get("compare_to"):
        raise ValueError("缓存收益比较只允许用于声明继承基准的缓存场景")
    benefit = cache_comparison(current, baseline)
    current["cache_benefit"] = benefit
    rows = current.get("tiers", [])
    compared = {row["concurrency"] for row in benefit or []}
    all_compared = len(rows) > 0 and compared == {row["concurrency"] for row in rows}
    inherited_pass = all_compared and all(row["cached_requirement_pass"] for row in benefit)
    baseline_pass = all_compared and all(row["baseline_contract_pass"] for row in benefit)
    current["inheritance_pass"] = inherited_pass
    if benefit is None:
        current["cache_comparison_status"] = (
            "同输入合同、同并发基准不可用；无法主张满足继承要求，不计算缓存收益")
    elif inherited_pass and baseline_pass:
        current["cache_comparison_status"] = "同档继承准出与基准准出均通过；缓存收益为同档实测比较"
    elif inherited_pass:
        current["cache_comparison_status"] = "缓存场景自身及继承要求已通过；基准档未达标，仅记录缓存差值"
    else:
        reasons = []
        if not all_compared:
            reasons.append("基准缺少同档完整审计，停止继承验收")
        if not inherited_pass:
            reasons.append("缓存档未满足被继承场景的TTFT/TPOT/成功率等要求")
        if not baseline_pass:
            if all_compared and any(row["ttft_reduction_pct"] is not None or
                                  row["tpot_reduction_pct"] is not None for row in benefit):
                reasons.append("基准场景同档未达标，仅记录缓存差值，不据此宣告达标")
            else:
                reasons.append("基准同档无可比对的成功性能样本，无实测缓存收益")
        current["cache_comparison_status"] = "；".join(reasons)
    if current.get("result") not in ("达标", "不达标", "待继承核验"):
        raise RuntimeError("场景总准出字段无效，拒绝写入")
    if current.get("result") == "待继承核验":
        current["result"] = "达标" if inherited_pass else "不达标"
    return current


def render_markdown(results):
    lines = [f"# {SUITE} — {MODEL_ID}", "",
             "> 仅真实压测机校准与执行后的服务端审计数据可作为模型性能结论；离线Mock结果不代表模型达标。",
             "> 判定：平均 TTFT / 平均 TPOT 严格小于阈值；成功率低于90%即停。",
             "> P95仅作参考，不替代原表均值判定；峰值TTFT单列。缓存命中率来自服务端usage。", "",
             "| 场景 | 级别 | 输入/输出 | 已完成并发 | 最高全门槛达标并发 | 结论 | 探测停止原因 | 服务端成功率停点 |",
             "|---|---:|---:|---|---:|---|---|---|"]
    for result in results:
        scenario = result["scenario_definition"]
        concs = ",".join(str(row["concurrency"]) for row in result["tiers"]) or "-"
        lines.append(f"| {result['scenario_name']} | {scenario['level']} | "
                     f"{scenario['input_tokens']}/{scenario['output_tokens']} | {concs} | "
                     f"{result['max_pass_concurrency'] or '无'} | {result['result']} | "
                     f"{result.get('boundary_detail') or result.get('stop_reason') or '-'} | "
                     f"{result.get('stopped_at', '-') if result.get('service_boundary_proven') else '未出现'} |")
        lines += ["", "> " + (result.get("boundary_detail") or "未形成独立的探测边界说明")]
    for result in results:
        scenario = result["scenario_definition"]
        lines += ["", f"## {result['scenario_name']}", "",
                  "| 并发/计划请求 | 成功率 | 平均TTFT | 峰值TTFT | 平均TPOT | P95 TTFT/TPOT | 缓存命中 | 5xx | 网络/超时 | 档位判定 |",
                  "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
        error_notes = []
        for tier in result["tiers"]:
            row = tier["summary"]
            def fmt(value, nd=2):
                return f"{value:.{nd}f}" if value is not None else "-"
            verdict = "达标" if row["tier_pass"] else "不达标：" + "；".join(row["reasons"])
            lines.append(f"| {row['concurrency']}/{row['expected_requests']} | {fmt(row['success_pct'])}% | "
                         f"{fmt(row['ttft_avg_ms'], 1)} | {fmt(row['ttft_max_ms'], 1)} | {fmt(row['tpot_avg_ms'])} | "
                         f"{fmt(row['ttft_p95_ms'], 1)}/{fmt(row['tpot_p95_ms'])} | {fmt(row['kv_cache_hit_pct'])}% | "
                         f"{row['http_5xx_count']} | {row['network_or_timeout_count']} | {verdict} |")
            if row["errors"]:
                error_notes.append(f"c{row['concurrency']} 错误分布：" +
                                   "；".join(f"{error}={count}"
                                             for error, count in sorted(row["errors"].items())))
            if row["errors"].get("empty_content") and not any(
                    note.startswith("> 空正文请求") for note in error_notes):
                error_notes.append("> 空正文请求即使服务端usage报告目标输出Token且DONE/finish完整，"
                                   "仍按失败计，不计入TTFT/TPOT性能均值，不以1-token校准条件豁免。")
        if error_notes:
            lines += [""] + error_notes
        if scenario.get("compare_to") and result.get("cache_comparison_status"):
            lines += ["", "> " + result["cache_comparison_status"]]
        if scenario.get("compare_to"):
            lines += ["", f"继承准出：{scenario['compare_to']}；"
                      f"{'通过' if result.get('inheritance_pass') else '未通过/未核验'}"]
        benefit = result.get("cache_benefit")
        if benefit is not None:
            lines += ["", "### 继承准出核验与同档缓存收益", "",
                      "| 基准场景 | 原始TTFT门槛(ms) | 原始TPOT门槛(ms) | 成功率门槛 |",
                      "|---|---:|---:|---:|"] if benefit else []
            if benefit:
                first = benefit[0]
                lines.append(f"| {scenario['compare_to']} | {first['baseline_ttft_limit_ms'] or '仅记录'} | "
                             f"{first['baseline_tpot_limit_ms']} | {first['baseline_success_min_pct']}% |")
            lines += ["", "| 并发 | 实测命中 | 平均TTFT下降 | 平均TPOT下降 | 继承要求 | 基准SLO |",
                      "|---:|---:|---:|---:|---|---|"]
            for row in benefit:
                def cell(key):
                    return f"{row[key]:.2f}%" if row[key] is not None else "-"
                inherited = "达标" if row["cached_requirement_pass"] else "不达标：" + "；".join(row["cached_requirement_reasons"])
                base = "达标" if row["baseline_contract_pass"] else "不达标（详见原始场景）"
                lines.append(f"| {row['concurrency']} | {cell('cached_hit_pct')} | "
                             f"{cell('ttft_reduction_pct')} | {cell('tpot_reduction_pct')} | {inherited} | {base} |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=f"{SUITE} / {MODEL_ID}")
    parser.add_argument("--config", default="/root/perftest/mobile_perf/runtime.json")
    parser.add_argument("--results-dir", default="/root/perftest/mobile_perf/results")
    parser.add_argument("--expected-remote-root", default="/root/perftest/mobile_perf/results")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--scenario", default="")
    parser.add_argument("--list-config", action="store_true")
    parser.add_argument("--allow-offline", action="store_true", help="仅供离线回归使用")
    args = parser.parse_args()
    if args.list_config:
        print(json.dumps(deployment_config(), ensure_ascii=False, indent=2))
        return
    if not args.all and not args.scenario:
        parser.error("使用 --all 跑完整七场景，或 --scenario 1,2,... 运行指定场景")
    if args.all and args.scenario:
        parser.error("--all 与 --scenario 互斥")
    selected = SCENARIOS if args.all else [scenario_by_selector(x) for x in args.scenario.split(",")]
    if args.allow_offline:
        args.results_dir = os.path.abspath(args.results_dir)
        args.expected_remote_root = args.results_dir
    runtime = runtime_for(args, selected)
    tiers = concurrency_ladder(runtime["concurrency_cap"], runtime["key_limit"],
                               len(runtime.get("api_keys") or [None]))
    os.makedirs(runtime["results_dir"], exist_ok=True)
    results = [run_scenario(scenario, runtime, tiers) for scenario in selected]
    completed = {result["scenario_id"]: result for result in results}
    for result in results:
        compare_to = result["scenario_definition"].get("compare_to")
        if not compare_to:
            continue
        path = os.path.join(runtime["results_dir"], compare_to, "summary.json")
        baseline = completed.get(compare_to)
        if baseline is None and os.path.isfile(path):
            # 只跑缓存场景时也必须重放基准SQLite，不能只读一段汇总JSON。
            with open(path, encoding="utf-8") as stream:
                saved = json.load(stream)
            if (saved.get("scenario_id") != compare_to or not saved.get("planned_tiers") or
                    not set(result["completed_tiers"]).issubset(saved["planned_tiers"])):
                raise RuntimeError("继承基准缺少当前缓存档的完整同档计划，拒绝比较")
            baseline = run_scenario(scenario_by_selector(compare_to), runtime,
                                    result["completed_tiers"])
        if baseline is None and result.get("cache_benefit") is not None:
            raise RuntimeError("已有缓存收益的基准证据不可用，拒绝覆盖")
        finalize_cache_comparison(result, baseline)
        atomic_json(os.path.join(runtime["results_dir"], result["scenario_id"], "summary.json"), result)
    payload = {"suite": SUITE, "model": MODEL_ID, "generated_at": utc_iso(), "results": results}
    atomic_json(os.path.join(runtime["results_dir"], "suite_summary.json"), payload)
    with open(os.path.join(runtime["results_dir"], "report.md"), "w", encoding="utf-8", newline="\n") as stream:
        stream.write(render_markdown(results))
    with open(os.path.join(runtime["results_dir"], "prod_metrics_19.md"), "w",
              encoding="utf-8", newline="\n") as stream:
        from reporting import panel_markdown
        stream.write(panel_markdown(results))
    print("汇总：", os.path.join(runtime["results_dir"], "report.md"), flush=True)
    sys.exit(1 if any(result["result"] != "达标" for result in results) else 0)


if __name__ == "__main__":
    main()
