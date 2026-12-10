# -*- coding: utf-8 -*-
"""正式队列的唯一档位完整性校验；只读，不发请求、不改产物。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

CONTRACT = "goodput-v1"
SCAN_CONTRACT = "goodput-v2"


def result_contract(plan: dict) -> str:
    return SCAN_CONTRACT if plan.get("exploration_mode") == "capacity_scan" else CONTRACT


TOKEN_FIELDS = (
    "in_tok_total", "out_tok_total", "cached_tok_total",
    "avg_in_tokens", "avg_out_tokens", "in_tok_per_s", "out_tok_per_s",
    "total_tok_per_s", "usage_observed_success", "usage_missing_success",
    "cache_observed_input_tokens",
)


def validate_tokens(steady: dict, form: str, contract: str = CONTRACT) -> list[str]:
    """缺 usage 不能静默变成 0；v2 子集证据只约束新合同。"""
    errors = []
    v2 = contract == SCAN_CONTRACT
    success = steady.get("success") or 0
    observed_cache = steady.get("cache_usage_observed_success")
    missing_cache = steady.get("cache_usage_missing_success")
    cache_unknown = (bool(success)
                     and steady.get("cache_usage_observed") is False
                     and isinstance(observed_cache, int) and not isinstance(observed_cache, bool)
                     and isinstance(missing_cache, int) and not isinstance(missing_cache, bool)
                     and observed_cache + missing_cache == success
                     and missing_cache > 0
                     and steady.get("kv_cache_hit_pct") is None)
    cache_unavailable = (cache_unknown and observed_cache == 0
                         and missing_cache == success)
    missing = [key for key in TOKEN_FIELDS
               if (key not in {"cached_tok_total", "cache_observed_input_tokens"} or not cache_unknown)
               and (not isinstance(steady.get(key), (int, float)) or isinstance(steady.get(key), bool))]
    for key in ("goodput_cached_tokens",) if form == "agent" else ():
        if steady.get(key) is not None and not cache_unknown:
            continue
        if steady.get(key) is None and (cache_unknown or not steady.get("goodput_responses")):
            continue
        missing.append(key)
    if v2:
        field = "latency_evidence_success"
        if not isinstance(steady.get(field), int) or isinstance(steady.get(field), bool):
            missing.append(field)
    if missing:
        return ["缺输入/输出 Token 计量字段: " + ",".join(missing)]
    if steady["usage_observed_success"] != success or steady["usage_missing_success"]:
        errors.append(f"成功请求 usage 不完整: {steady['usage_observed_success']}/{success}")
    cache_unavailable = cache_unavailable and steady.get("usage_missing_success") == 0
    if cache_unavailable:
        if (steady.get("cache_usage_observed") is not False
                or steady.get("cache_usage_observed_success") != 0
                or steady.get("cache_usage_missing_success") != success
                or steady.get("usage_missing_success") != 0
                or steady.get("kv_cache_hit_pct") is not None):
            errors.append("缓存未知必须绑定全部成功响应缓存明细缺失的事实")
    for key in ("in_tok_total", "out_tok_total",
                "in_tok_per_s", "out_tok_per_s", "total_tok_per_s"):
        if steady[key] < 0:
            errors.append(f"Token 计量不能为负: {key}")
    if steady["in_tok_total"] <= 0 or steady["out_tok_total"] <= 0:
        errors.append("成功请求输入/输出 Token 总量必须大于零")
    # v2 additions must not retroactively invalidate a complete legacy v1 JSON.
    # Old missing evidence remains unknown; it is never filled with a zero.
    if v2:
        evidence = steady.get("latency_evidence_success")
        subset_declared = (form == "agent"
                           or steady.get("latency_evidence_from_goodput_subset") is True)
        if (not isinstance(evidence, int) or isinstance(evidence, bool)
                or not subset_declared or evidence > success
                or form == "dataset" and steady.get("latency_evidence_from_goodput_subset") is not True):
            errors.append("延迟/Token 证据必须是同一技术成功流完整请求集的成员")
    if (not cache_unavailable
            and (observed_cache != success or missing_cache != 0
                 or steady["cached_tok_total"] < 0
                 or steady["cached_tok_total"] > steady["cache_observed_input_tokens"])):
        errors.append("缓存观测量必须绑定全部成功请求及其明确的输入 Token 分母")
    window = steady.get("window_s") or 0
    if window > 0:
        for total_key, rate_key in (("in_tok_total", "in_tok_per_s"),
                                    ("out_tok_total", "out_tok_per_s")):
            if abs(steady[rate_key] - steady[total_key] / window) > 0.06:
                errors.append(f"Token 速率与总量/有效窗不一致: {rate_key}")
        total_rate = steady["in_tok_per_s"] + steady["out_tok_per_s"]
        if abs(steady["total_tok_per_s"] - total_rate) > 0.11:
            errors.append("输入+输出总吞吐与分项不一致")
    if success and (abs(steady["avg_in_tokens"] - steady["in_tok_total"] / success) > 0.06
                    or abs(steady["avg_out_tokens"] - steady["out_tok_total"] / success) > 0.06):
        errors.append("每请求平均 Token 与成功请求总量不一致")
    if (not cache_unavailable and isinstance(steady.get("cached_tok_total"), (int, float))
            and steady["cached_tok_total"] > steady["in_tok_total"]):
        errors.append("缓存 Token 大于输入 Token")
    if steady.get("cache_usage_missing_success") and not cache_unavailable:
        errors.append("部分成功响应缺缓存 usage 明细")
    if form == "dataset":
        for key in ("goodput_slo_requests", "goodput_slo_input_tokens",
                    "goodput_slo_output_tokens", "goodput_input_tok_s", "goodput_total_tok_s"):
            if (not v2 and key in {"goodput_input_tok_s", "goodput_total_tok_s"}
                    and key not in steady):
                continue
            if not isinstance(steady.get(key), (int, float)) or isinstance(steady.get(key), bool):
                errors.append("缺数据集 SLO Token goodput: " + key)
    else:
        task_fields = ("session_in_tok_total", "session_out_tok_total", "session_cached_tok_total",
                       "avg_in_tok_per_completed_task", "avg_out_tok_per_completed_task",
                       "goodput_task_in_tok_total", "goodput_task_out_tok_total")
        for key in task_fields:
            cache_unknown = key == "session_cached_tok_total" and (
                steady.get("sessions_completed", 0) > 0
                and steady.get("sessions_usage_complete") == steady.get("sessions_completed")
                and steady.get("sessions_cache_usage_complete") == 0
                and steady.get("task_cache_usage_complete") is False)
            if key == "session_cached_tok_total" and cache_unknown:
                if steady.get(key) is not None:
                    errors.append("全部完整任务缺缓存明细时，任务缓存必须保持未知")
                continue
            if not isinstance(steady.get(key), (int, float)) or isinstance(steady.get(key), bool):
                errors.append("缺完整任务 Token 汇总: " + key)
        if steady.get("sessions_cache_usage_complete") == steady.get("sessions_completed"):
            if (not isinstance(steady.get("session_cached_tok_total"), (int, float))
                    or isinstance(steady.get("session_cached_tok_total"), bool)):
                errors.append("完整任务缓存明细齐全时必须汇总为数值")
        for field, total in (("goodput_tasks", "goodput_task_in_tok_total"),
                             ("goodput_tasks", "goodput_task_out_tok_total")):
            if steady.get(field) and steady.get(total, 0) <= 0:
                errors.append("SLO goodput 任务必须有正数输入/输出 Token: " + total)
    return errors


def validate(plan: dict, result: dict) -> list[str]:
    errors = []
    if not str(result.get("status", "")).startswith("completed"):
        errors.append("status != completed")
    expected_contract = result_contract(plan)
    if result.get("concurrency_contract") != expected_contract:
        errors.append("旧脚本/与计划不匹配的统计合同，禁止复用")
    if result.get("sid") != plan.get("sid"):
        errors.append("sid != plan")
    steady = result.get("steady") or {}
    if steady.get("insufficient_window"):
        errors.append("insufficient_window")
    if (steady.get("window_s") or 0) < 1795:
        errors.append("有效窗不足 1800s（仅允许 5s 边界容差）")
    if (not isinstance(steady.get("discard_s"), (int, float))
            or abs(steady["discard_s"] - 180) > 5 or steady.get("measure_s") != 1800):
        errors.append("预热/有效窗计划不一致（多 key 仅允许 5s 起点偏差）")
    if steady.get("t_steady_start") is None or steady.get("t_steady_end") is None:
        errors.append("缺有效窗起止时间")
    # 样本不足只标记、保留逐请求证据，不能因低水位 SLO/样本不足停在扫描起点。
    print(f"SAMPLE_NOTE: success={steady.get('success', 0)}; "
          "<3000 时不得作正式 prior/C* 的最终选点")
    if steady.get("ttft_p99_ms") is None:
        errors.append("TTFT 分位缺失（低样本仅标记，不停止升档）")
    if steady.get("tpot_p99_ms") is None or steady.get("e2e_p95_ms", steady.get("p95_ms")) is None:
        errors.append("TPOT/E2E 分位缺失")
    if not steady.get("cache_usage_observed") and not (
            steady.get("cached_tok_total") is None
            and steady.get("cache_usage_observed") is False
            and steady.get("cache_usage_observed_success") == 0
            and steady.get("cache_usage_missing_success") == steady.get("success")):
        errors.append("成功响应 usage 不完整，缓存证据无效")
    errors.extend(validate_tokens(steady, plan.get("form"), expected_contract))
    if plan.get("form") == "dataset" and steady.get("goodput_output_tok_s") is None:
        errors.append("缺逐请求 SLO goodput")
    if plan.get("form") == "agent":
        if steady.get("goodput_tasks") is None or steady.get("sessions_completed") is None:
            errors.append("缺任务级 goodput/任务成功统计")
        if not steady.get("simulated_tool_context"):
            errors.append("Agent 工具执行口径未显式标记")
    multi = result.get("multi_key") or {}
    if multi and multi.get("ok_shards") != multi.get("total_shards"):
        errors.append("分片不完整")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("plan", type=Path)
    parser.add_argument("result", type=Path)
    args = parser.parse_args()
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    result = json.loads(args.result.read_text(encoding="utf-8"))
    errors = validate(plan, result)
    if errors:
        print("INVALID: " + "; ".join(errors))
        return 1
    print(f"VALID: requests={result['steady']['requests']} "
          f"success={result['steady']['success']} window_s={result['steady']['window_s']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
