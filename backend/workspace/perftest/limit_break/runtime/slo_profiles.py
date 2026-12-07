# -*- coding: utf-8 -*-
"""Dataset and synthetic-context Agent SLO source; no 24-hour SLA claim."""
from __future__ import annotations

SLO_PROFILES = {
    "chat": {
        "id": "chat", "name": "固定 8K/1K 数据集请求", "form": "dataset",
        "io_profile": "8K_1K", "io_in_tok": 8192, "io_out_tok": 1024,
        "ttft_p99_ms": 2000.0, "tpot_p99_ms": 80.0,
        "task_success_pct": 99.0, "e2e_p95_ms": 10000.0, "tool_p95_ms": None,
        "cache_state": "warm", "cache_hit_min_pct": 60.0, "error_rate_pct": 1.0,
        "capacity_unit": "concurrent_requests", "tool_execution": "none",
        "tool_latency_note": "数据集请求不含工具执行。",
        "slo_status": "recommended_test_target_not_signed_business_sla",
        "e2e_note": "固定输入输出、请求 SLO 与窗口必须同时成立。",
    },
    "agent": {
        "id": "agent", "name": "固定五轮合成上下文 Agent", "form": "agent",
        "session_template": {
            "turns": 5, "system_scale": 6000, "new_tokens_per_turn": 1024,
            "tool_output_tokens": 1024, "think_time_s": [0.5, 2.0],
        },
        "ttft_p99_ms": 1500.0, "tpot_p99_ms": 30.0,
        "task_success_pct": 95.0, "e2e_p95_ms": 60000.0, "tool_p95_ms": None,
        "cache_state": "warm", "cache_hit_min_pct": 60.0, "error_rate_pct": 1.0,
        "capacity_unit": "concurrent_sessions", "tool_execution": "simulated_context_only",
        "tool_latency_note": "仅注入合成工具上下文，不执行外部工具，不宣称真实工具 SLA。",
        "slo_status": "recommended_test_target_not_signed_business_sla",
    },
}


def get_slo(profile_id: str) -> dict:
    try:
        return SLO_PROFILES[profile_id]
    except KeyError as exc:
        raise KeyError(f"unknown SLO profile {profile_id!r}; choose from {sorted(SLO_PROFILES)}") from exc


def all_profiles() -> list[dict]:
    return list(SLO_PROFILES.values())


def default_profile_for(form: str) -> str:
    return "agent" if form == "agent" else "chat"
