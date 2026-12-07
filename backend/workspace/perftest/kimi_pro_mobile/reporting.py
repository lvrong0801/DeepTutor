# -*- coding: utf-8 -*-
"""本执行器到生产19项面板的显式映射；不修改既有报告模块。"""
from __future__ import annotations

from config import SUITE
from prod_metrics_19 import from_agent, md_table


def panel(tier):
    """从SQLite回放所得summary映射，速率/百分比不重算。"""
    summary = tier["summary"]
    flat = {
        "requests": summary["total_requests"],
        "errors": summary["failed_requests"],
        "error_rate": summary["error_pct"],
        "rps": summary["rps"], "avg_lat_ms": summary["avg_latency_ms"],
        "avg_out_tok": summary["avg_output_tokens"],
        "out_tok_total": summary["output_tokens_total"],
        "in_tok_total": summary["input_tokens_total"],
        "window_s": summary["wall_s"], "test_duration_s": summary["wall_s"],
        "gen_rate_tok_s": summary["gen_rate_tok_s"],
        "total_tok_per_s": summary["total_tok_per_s"],
        "min_ms": summary["min_ms"], "max_ms": summary["max_ms"],
    }
    for name in ("p50_ms", "p95_ms", "p99_ms", "ttft_avg_ms", "ttft_p95_ms",
                 "tpot_avg_ms", "itl_avg_ms", "kv_cache_hit_pct"):
        flat[name] = summary[name]
    return from_agent({"flat": flat})


def panel_markdown(results):
    """每场景生成一张独立的19行×并发列表。"""
    lines = [f"# {SUITE} — 生产口径19项面板", "",
             "> 仅真实压测机的SQLite审计数据可支撑性能结论；离线Mock只验证脚本逻辑。",
             "> 指标值来自SQLite校验后的档位汇总；预热不计入正式指标，性能均值仅基于成功样本。"]
    for result in results:
        tiers = result["tiers"]
        lines += ["", md_table([panel(tier) for tier in tiers],
                                [f"c{tier['concurrency']}" for tier in tiers],
                                result["scenario_name"])]
    return "\n".join(lines) + "\n"
