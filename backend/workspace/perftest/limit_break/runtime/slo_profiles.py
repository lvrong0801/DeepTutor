# -*- coding: utf-8 -*-
"""LIMIT_BREAK 业务 SLO 档位（对齐压测报告 2.5 表）

这是场景 SLO 的唯一来源。plan 只引用 profile_id；capacity_judge 也只读这里，
不允许在 make_* / runner / report 里再散落场景 SLO 数字。

口径：
- TTFT/TPOT 用 p99，客户端测量，含排队，排除用户取消。
- E2E 用 p95，包含模型、工具、编排、重试，不包含用户 think time。
- 任务成功率只统计技术成功（完成、无工具超时、无 5xx、无人工中断）。
- 缓存状态必须写冷/热；命中率是 token 级（cached_tokens / prompt_tokens）。
"""
from __future__ import annotations

# Agent 会话模板的 system_scale 是 corpus_synth 的字符尺度（近似 token），
# 6000 字符约等于 4K token 的 system+tools 前缀；turns 是固定会话轮次。
SLO_PROFILES = {
    "chat": {
        "id": "chat",
        "name": "实时聊天/助手",
        "form": "dataset",
        "io_profile": "2K_1K",
        "io_in_tok": 2048,
        "io_out_tok": 1024,
        "ttft_p99_ms": 2000.0,
        "tpot_p99_ms": 80.0,
        "task_success_pct": 99.0,
        "e2e_p95_ms": 10000.0,
        "tool_p95_ms": None,
        "cache_state": "warm",
        "cache_hit_min_pct": 60.0,
        "error_rate_pct": 1.0,
        "capacity_unit": "concurrent_requests",
        "tool_execution": "none",
        "tool_latency_note": "数据集请求不含工具执行；工具时延不适用，不重复判 fail。",
        "slo_status": "recommended_test_target_not_signed_business_sla",
        "e2e_note": "固定 1K 输出与 10s E2E 需同时成立；不达标按联合约束报告。",
    },
    "agent": {
        "id": "agent",
        "name": "交互式 Agent/Copilot",
        "form": "agent",
        "session_template": {
            "turns": 5,
            "system_scale": 6000,
            "new_tokens_per_turn": 1024,
            "tool_output_tokens": 1024,
            "think_time_s": [0.5, 2.0],
        },
        "ttft_p99_ms": 1500.0,
        "tpot_p99_ms": 30.0,
        "task_success_pct": 95.0,
        "e2e_p95_ms": 60000.0,
        "tool_p95_ms": None,
        "cache_state": "warm",
        "cache_hit_min_pct": 60.0,
        "error_rate_pct": 1.0,
        "capacity_unit": "concurrent_sessions",
        "tool_execution": "simulated_context_only",
        "tool_latency_note": "本轮仅注入合成工具上下文，不执行真实外部工具；真实工具时延未知，不能宣称 SLO 达标。",
        "slo_status": "recommended_test_target_not_signed_business_sla",
    },
    "rag": {
        "id": "rag",
        "name": "长文档/RAG",
        "form": "dataset",
        "io_profile": "32K_1K",
        "io_in_tok": 32768,
        "io_out_tok": 1024,
        "ttft_p99_ms": 5000.0,
        "tpot_p99_ms": 150.0,
        "task_success_pct": 99.0,
        "e2e_p95_ms": 120000.0,
        "tool_p95_ms": None,
        "cache_state": "warm",
        "cache_hit_min_pct": 60.0,
        "error_rate_pct": 1.0,
        "capacity_unit": "concurrent_requests",
    },
    "reasoning": {
        "id": "reasoning",
        "name": "深度推理/报告",
        "form": "dataset",
        "io_profile": "8K_4K",
        "io_in_tok": 8192,
        "io_out_tok": 4096,
        "ttft_p99_ms": 10000.0,
        "tpot_p99_ms": 100.0,
        "task_success_pct": 95.0,
        "e2e_p95_ms": 300000.0,
        "tool_p95_ms": None,
        "cache_state": "warm",
        "cache_hit_min_pct": 60.0,
        "error_rate_pct": 1.0,
        "capacity_unit": "concurrent_requests",
    },
    "offline": {
        "id": "offline",
        "name": "离线批处理",
        "form": "dataset",
        "io_profile": None,
        "io_in_tok": None,
        "io_out_tok": None,
        "ttft_p99_ms": None,
        "tpot_p99_ms": None,
        "task_success_pct": 99.0,
        "e2e_p95_ms": None,
        "tool_p95_ms": None,
        "cache_state": "cold/warm",
        "cache_hit_min_pct": None,
        "error_rate_pct": 1.0,
        "capacity_unit": "concurrent_requests",
    },
}


def get_slo(profile_id: str) -> dict:
    try:
        return SLO_PROFILES[profile_id]
    except KeyError as exc:
        raise KeyError(
            f"unknown SLO profile {profile_id!r}; choose from {sorted(SLO_PROFILES)}"
        ) from exc


def all_profiles() -> list[dict]:
    return list(SLO_PROFILES.values())


def default_profile_for(form: str) -> str:
    return "agent" if form == "agent" else "chat"
