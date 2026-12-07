# -*- coding: utf-8 -*-
"""Three-model, two-workload capacity-scan plan generator.

Fixed seed observations are shared across all six plans. After the last seed,
only closed evidence authorizes +32. A configured gateway cap is diagnostic
metadata, never interpreted as the model's production-capacity wall.

Offline generation:
    .venv/Scripts/python.exe make_limit_plans.py
    .venv/Scripts/python.exe guard_tiers.py
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RUNTIME = HERE / "runtime" if (HERE / "runtime").is_dir() else HERE
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(RUNTIME))
from creds import GW_CHAT, MODEL_IDS, API_KEYS, CONC_LIMITS  # noqa: E402
from slo_profiles import get_slo  # noqa: E402

R_RESULTS = os.environ.get("LIMIT_RESULTS_ROOT", "/root/perftest/all_v2/results_kimi_pro_fixed_io_20261123")
R_PROMPTS = "/root/perftest/all_v2/bundle_gen/prompts"

# 指定报告 2.3 / 2.4：正式稳态不少于 30 分钟，不能沿用旧 600 秒短窗冒充 C*。
DURATION = 1980
DISCARD_S = 180
MEASURE_S = 1800
COOLDOWN = 30
STEP = 32
READ_TIMEOUT = 1800
MIN_SUCCESS_REQUESTS = 3000

# 最新核定拓扑（2026-11-17 V3.3 及之后口径）：DS 一台物理 B300 内有两个调度节点，
# 对应一个产能单元；K3/K3.1-Pro 由两台物理 B300 组成双节点，对应一个产能单元。
TOPOLOGY_FIELDS = ("physical_hosts", "scheduler_nodes", "cards_per_scheduler_node", "capacity_units")
TOPOLOGY = {
    "DS":       {"physical_hosts": 1, "scheduler_nodes": 2, "cards_per_scheduler_node": 4, "capacity_units": 1},
    "KIMI":     {"physical_hosts": 2, "scheduler_nodes": 2, "cards_per_scheduler_node": 8, "capacity_units": 1},
    "KIMI_PRO": {"physical_hosts": 2, "scheduler_nodes": 2, "cards_per_scheduler_node": 8, "capacity_units": 1},
}

# 单 key 主路径；429/配额只记录管理限额，不能换 key 后继续冒充同一产能探索。
# 每档均为 180+1800 秒；种子档后按闭合证据 +32，网关配置 cap 不是模型墙。
SEED_TIERS = [8, 16, 32, 64, 128]

STUCK_RULE = {
    "consecutive": 2,
    "error_rate_pct": 50.0,
    "ttft_p99_ms": 30000,
    "rps_drop_ratio": 0.30,
}

AGENT_TEMPLATE = {
    "turns": 5,
    "system_scale": 6000,          # corpus_synth 字符尺度，≈4K token system+tools
    "new_tokens_per_turn": 1024,
    "tool_output_tokens": 1024,
    "think_time_s": [0.5, 2.0],
}


def caps_of(mk: str) -> dict:
    nominal_per_key, total = CONC_LIMITS[mk]
    # 主 key 和配置额度仅用于请求派发/诊断，不作为停止条件或模型产能边界。
    return {"per_key": 0, "total": int(total), "keys_n": 1,
            "nominal_per_key": int(nominal_per_key),
            "fallback_keys": len(API_KEYS)}


def keys_for(mk: str, keys_n: int) -> dict:
    all_keys = list(API_KEYS.values())
    keys = all_keys[:keys_n]
    return {"api_key": keys[0], "api_keys": keys, "api_keys_all": all_keys}


def plan_of(mk: str, kind: str) -> dict:
    caps = caps_of(mk)
    form = "agent" if kind == "WATER_AGENT" else "dataset"
    slo = get_slo("agent" if form == "agent" else "chat")
    tiers = list(SEED_TIERS)

    base = {
        "sid": f"S-{mk}-{kind}-LIMIT",
        "model_key": mk,
        "scenario": kind,
        "runner": "agent" if form == "agent" else "sweep",
        "form": form,
        "capacity_unit": slo["capacity_unit"],
        "slo_profile": slo["id"],
        "cache_target_state": slo["cache_state"],
        "cache_state": "warm_candidate",
        "cache_evidence_required": True,
        "cache_hit_target_pct": slo["cache_hit_min_pct"],
        "min_natural_tasks": None,
        "tool_execution": slo["tool_execution"],
        "cache_precondition_unverified": True,
        "cache_note": "当前为互异 prompt 压力负载；实际 usage 命中率未验证，不宣称满足 warm>=60% 或代表独立 cold/warm 两组矩阵。",
        "title": f"{'Agent' if form == 'agent' else '数据集'}形态 极限产能 "
                 f"({mk}, {min(tiers)}–{max(tiers)} 并发, SLO={slo['id']})",
        "url": GW_CHAT,
        "model": MODEL_IDS[mk],
        "precision": ("MXFP4权重 / MXFP8激活（量化感知训练，官方公布口径）" if mk == "KIMI_PRO" else "FP8"),
        "seed_tiers": tiers,
        "tiers": tiers,
        "step": STEP,
        "exploration_mode": "capacity_scan",
        "advisory_cap": None,
        "hard_cap": None,
        "fallback": {"enabled": False},
        "total_cap": None,
        "per_key_limit": caps["per_key"],
        "nominal_per_key": caps["nominal_per_key"],
        "keys_n": caps["keys_n"],
        "stuck_rule": STUCK_RULE,
        "duration": DURATION,
        "discard_s": DISCARD_S,
        "measure_s": MEASURE_S,
        "min_success_requests": MIN_SUCCESS_REQUESTS,
        "read_timeout": READ_TIMEOUT,
        "cooldown": COOLDOWN,
        "outputs_dir": R_RESULTS,
        "min_success_ratio": 0.0,
        "results_tag": "three_models_capacity_scan_v2",
        "topology": {**TOPOLOGY[mk],
                     "total_cards": TOPOLOGY[mk]["scheduler_nodes"] * TOPOLOGY[mk]["cards_per_scheduler_node"]},
        "notes": {
            "stage": "limit_break_v3",
            "design": "双形态极限产能；数据集固定服务端验证 8K/1K，Agent 固定 5-turn 会话模板",
            "slo_profile": slo["id"],
            "cache_target_state": slo["cache_state"],
            "cache_state": "warm_candidate",
            "cache_evidence_required": True,
            "cache_hit_target_pct": slo["cache_hit_min_pct"],
            "min_natural_tasks": None,
            "gateway": {"per_key_limit": 0,
                        "per_key_note": "single key unlimited in production",
                        "total_cap": caps["total"], "keys_n": caps["keys_n"],
                        "fallback_keys": caps["fallback_keys"],
                        "effective_cap": None},
            "effective_cap_note": "配置 cap 仅作负载诊断；遇 429 明确报管理限额，不自动切 key，不冒充模型墙",
            "tiers": tiers,
        },
        **keys_for(mk, caps["keys_n"]),
    }

    # All three models use the same closed-evidence exploration; never create a
    # special KIMI_PRO-only guard which silently leaves DS/KIMI on legacy tiers.
    base.update({"results_tag": "three_models_capacity_scan_v2"})
    base["notes"].update({
            "stage": "three_models_capacity_scan_v2",
            "stop_policy": "three adjacent eligible tiers with consecutive low Goodput growth and E2E expansion, or same-metric SLO wall",
            "credential_scope": "exact production key supplied by creds; no old-data comparison",
        })

    if form == "dataset":
        # Bind only this run's independently verified remote-usage candidates.
        base.update({
            "io_profile": "8K_1K",
            "io_in_tok": 8192,
            "io_out_tok": 1024,
            "prompt_inputs": None,
            "requests_policy": "duration",
            # 不复用任何历史文本或校准；实际 IO 以逐条远端完整流 usage 为准。
            "prompt_file": None,
            "prompt_io": "8K_1K",
            "prompt_source": "new immutable 8K candidate assets; exact remote 8192/1024 verification required",
        "max_tokens": 1024,
        "generation_directive": "请写不少于10000字的详尽分析报告，持续展开各节，不要提前收尾。",
        "stream_evidence_version": "fixed-io-stream-evidence-v1",
            "io_in_tok_calibration": {"calibrated": False,
                "source": "remote_usage_preflight_required"},
            "io_out_tok_calibration": {"calibrated": False,
                "source": "per_tier_raw_usage_and_stream_terminal_replay"},
        })
    else:
        base.update({
            "system_scale": AGENT_TEMPLATE["system_scale"],
            "turns": AGENT_TEMPLATE["turns"],
            "think_time": AGENT_TEMPLATE["think_time_s"],
            "max_tokens": AGENT_TEMPLATE["new_tokens_per_turn"],
            "tool_output_tokens": AGENT_TEMPLATE["tool_output_tokens"],
            "session_template": dict(AGENT_TEMPLATE),
            "min_natural_tasks": 100,
            "capacity_unit": slo["capacity_unit"],
            "slo_limits": {
                # Cohort TTFT/TPOT P99 and task Busy-E2E P95 live in the
                # profile. Per-call thresholds are a distinct Goodput rule.
                "request_ttft_max_ms": slo["ttft_p99_ms"],
                "request_tpot_max_ms": slo["tpot_p99_ms"],
                "task_e2e_p95_ms": slo["e2e_p95_ms"],
                "request_e2e_max_ms": None,
                "goodput_semantics": "agent-request-v1-window-percentiles-not-sample-hard-limits",
            },
        })
    return base


def main():
    id_file = RUNTIME / "model_ids.json"
    expected_ids = {mk: MODEL_IDS[mk] for mk in ("DS", "KIMI", "KIMI_PRO")}
    assert json.loads(id_file.read_text(encoding="utf-8")) == expected_ids, "公开模型 ID 配置与 creds 不一致"
    out_root = Path(os.environ.get("LIMIT_PLANS_ROOT", str(HERE / "plans")))
    for mk in ("DS", "KIMI", "KIMI_PRO"):
        (out_root / mk).mkdir(parents=True, exist_ok=True)
        for kind in ("WATER_DS", "WATER_AGENT"):
            plan = plan_of(mk, kind)
            fp = out_root / mk / f"{plan['sid']}.json"
            fp.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"wrote {fp.relative_to(HERE)}  tiers={plan['tiers']}  "
                  f"runner={plan['runner']}  slo={plan['slo_profile']}  "
                  f"cap={plan['hard_cap']}  keys={len(plan['api_keys'])}")
    print("wrote 6 plans")


if __name__ == "__main__":
    main()
