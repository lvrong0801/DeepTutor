"""One fixed evidence report schema for both forms; no example data laundering."""
from __future__ import annotations

import csv
import html
import json

from .contracts import PANEL_FIELDS, REPORT_SCHEMA, atomic_json, summary

PANEL_LABELS = (
    ("总请求", ""), ("成功", ""), ("失败", ""), ("错误率", "%"),
    ("吞吐", "req/s"), ("平均时延", "ms"), ("P50", "ms"), ("P95", "ms"),
    ("P99", "ms"), ("最小", "ms"), ("最大", "ms"), ("平均 TTFT", "ms"),
    ("P95 TTFT", "ms"), ("生成速率", "tok/s"), ("生成 tokens", ""),
    ("平均 TPOT", "ms"), ("平均 ITL", "ms"), ("总吞吐", "tok/s"), ("KV 缓存命中", "%"),
)


def fixed_report(plan, state):
    rows = state["observations"]
    simulated = plan["runtime"]["mode"] == "simulated"
    phase = state["phase"]
    terminal_measured = phase in {"completed_boundary", "completed_plateau", "completed_slo_followup"}
    limits = [
        "样本、完整窗口及消息链证据不足的档位不作为容量候选。",
        "三条轨道分别表达：原始 Token TPM、请求级 SLO Goodput Token TPM、完整自然任务 Goodput。",
        "请求技术成功不等于完整任务成功；任务轮数、任务完成边界与请求完成边界均须保留。",
        "现有请求级 Goodput 只按技术成功、终流及逐请求 TTFT/TPOT 资格计算，未把输出长度偏差作为过滤条件；偏差 p95 仅为观测量。",
        "消息链当前保存摘要及轮间绑定信息，不含全文，不能独立重建完整请求体或完成全消息内容重放认证。",
        "原始吞吐平台或用户停点不自动等于产能极限；SLO 越界只作为所选策略的观察/计划边界。",
        "需要独立推理资源证据及相应 SOAK 才能认证可长期运行的容量，本报告不替代这些证据。",
    ]
    if plan["form"] == "agent":
        limits.append("合成工具上下文不等于真实工具执行或外部工具 SLA；SDK 流式拆包的 TPOT 由 usage 派生，ITL 无可靠采样时为空。")
        limits.append("本版任务 E2E 含 think-time，模型累计耗时单列；RC 文档表格“不含 think time”与完整产品任务耗时要求尚未统一。")
    return {
        "schema": REPORT_SCHEMA,
        "evidence_mode": "OFFLINE_SIMULATION_NOT_MEASURED" if simulated else "production_observed",
        "title_prefix": "离线模拟 / 非实测数据" if simulated else "生产实测",
        "scenario_id": plan["scenario_id"], "run_id": plan["run_id"],
        "plan_sha256": plan["plan_sha256"], "model_key": plan["model_key"],
        "model_id": plan["model_id"], "form": plan["form"],
        "workload": plan["workload"], "slo_profile": plan["slo"],
        "slo_stop_policy": plan["execution"]["slo_stop_policy"],
        "scan": plan["scan"], "state_phase": phase,
        "conclusion": {
            "capacity_limit_proven": False, "production_measurement": not simulated,
            "measurement_boundary_only": phase == "completed_boundary",
            "statement": ("本报告只验证脚本状态机与证据格式，不提供任何模型实测数值或产能结论。" if simulated
                          else "仅陈述本轮真实服务端 usage、完整请求/任务窗口及脚本决策；非独占容量结论须另补证明。"),
        },
        "tracks": {
            "raw_token_tpm": f"all successful requests with server usage within the planned {plan['scan']['measure_s']}-second effective window",
            "request_slo_goodput_total_tpm": "request-level TTFT/TPOT eligible requests with server usage; full-task E2E is never moved onto an individual request; includes eligible requests from incomplete tasks but has its own track",
            "complete_natural_task_goodput_per_min": "all required turns technically complete, full request-SLO eligible, complete task E2E eligible, natural task terminal in effective window",
            "tracks_are_independent": True,
        },
        "summary": summary(plan, rows),
        "named_results": {"C_max_safe": None, "C_best_tput": None, "C_knee": None,
                          "status": "unknown_or_unproven_under_current_v1_contract"},
        "payload_validation": {"state_rows": len(rows), "complete_tiers": sum(bool(row["complete_window"]) for row in rows),
                               "task_turns_expected": plan["workload"]["turns"],
                               "failure_requests_retained": True, "partial_windows_admitted": False,
                               "terminal_reports_only": terminal_measured or phase == "user_stopped"},
        "unproven": ["exclusive_resource_safe_capacity", "long_term_operational_soak"],
        "limitations": limits,
        "observations": rows,
    }


def fmt(value):
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:,.3f}"
    if isinstance(value, (int, bool)):
        return str(value)
    return str(value)


def generate_reports(plan, state):
    from .contracts import load_state
    from pathlib import Path
    verified = load_state(plan, plan["state_file"])
    if verified != state:
        raise ValueError("report must use the verified exact on-disk state; no derived observation laundering")
    if state["phase"] not in {"completed_boundary", "completed_plateau", "completed_slo_followup", "user_stopped"}:
        raise ValueError("only a terminal or explicitly stopped queue can generate its fixed report")
    report = fixed_report(plan, verified)
    root = Path(plan["results_root"])
    json_path = root / "report.json"
    md_path = root / "report.md"
    csv_path = root / "panel_19.csv"
    html_path = root / "report.html"
    atomic_json(json_path, report)
    head = (f"# {report['title_prefix']}｜{plan['model_id']}｜{plan['form'].upper()} 容量扫描"
            if report["evidence_mode"] != "OFFLINE_SIMULATION_NOT_MEASURED" else f"# {report['evidence_mode']}｜离线模拟｜{plan['model_id']}｜{plan['form'].upper()} 容量扫描")
    lines = [head, "", f"- 证据模式：`{report['evidence_mode']}`",
             f"- Schema：`{REPORT_SCHEMA}`", f"- 场景 / 批次：`{plan['scenario_id']}` / `{plan['run_id']}`",
             f"- 计划身份：`{plan['plan_sha256']}`", f"- 终态：`{state['phase']}`",
             f"- SLO 策略：`{plan['execution']['slo_stop_policy']}`",
             "- 指标状态：两条 Goodput 轨与原始 Token TPM 独立计算，不可互相代替。", ""]
    lines += ["## 结论边界", "", report["conclusion"]["statement"], "",
              "即使到计划末档、发生 SLO 停止或原始吞吐平台，也不能自动称为已证明产能极限。", "",
              "## 逐档三轨与资格摘要", "",
              "| 档 / 尝试 | 请求 / 成功 / 失败 | 完整任务 / 自然终任务 | 完整任务成功率% | 原始总 TPM | 请求 SLO Goodput 总 TPM | 完整任务 Goodput/min | 缓存观测率% / 状态 | 模型累计耗时 p95 ms | 任务 E2E 含 think-time | SLO 合格 | 资格缺口 |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for row in state["observations"]:
        m = row["metrics"]
        lines.append("| c{} / a{} | {} / {} / {} | {} / {} | {} | {} | {} | {} | {} / {} | {} | {} | {} | {} |".format(
            row["concurrency"], row["attempt"], m["total_requests"], m["successful_requests"], m["failed_requests"],
            m["goodput_complete_tasks"], m["terminal_tasks"], fmt(m["complete_task_success_pct"]),
            fmt(m["raw_total_tpm"]), fmt(m["request_slo_goodput_total_tpm"]),
            fmt(m["complete_task_goodput_per_min"]), fmt(m["cache_coverage_pct"]), m["cache_metric_status"],
            fmt(m["model_time_p95_ms"]), m["task_e2e_includes_think_time"],
            row["slo_compliant"], ", ".join(row["qualification_gaps"]) or "-"))
    lines += ["", "## 生产口径 19 项面板", "", "| 指标 | 单位 | " + " | ".join(
        f"c{row['concurrency']} / a{row['attempt']}" for row in state["observations"]) + " |",
              "|---|---|" + "---|" * len(state["observations"])]
    for index, (label, unit) in enumerate(PANEL_LABELS):
        field = PANEL_FIELDS[index]
        lines.append("| " + label + " | " + unit + " | " + " | ".join(
            fmt(row["metrics"][field]) for row in state["observations"]) + " |")
    lines += ["", "> 总吞吐 = （输入 + 输出）/ 有效窗口；生成速率 = 平均输出 token / 请求端到端平均时延；任务 Goodput 使用自然终任务分母。",
              "> KV 缓存命中源于 Usage 的 cached_tokens 只是接口观测，不等于独立服务端 KV 命中认证；缺失记 unknown，不以零命中补齐。缓存覆盖率分母为成功请求，命中率分母仅为有缓存观测的成功请求输入 token。",
              "> Agent 的任务 E2E 含 think-time；模型累计耗时 p95 排除 think-time。文档 RC 最终采用哪一个进入 SLO 仍待确认。",
              "", "## SLO 判定（固定配置）", "", "```json", json.dumps(plan["slo"], ensure_ascii=False, indent=2), "```", "",
              "## 未证明事项与误差边界", ""]
    lines += [f"- {item}" for item in report["limitations"]]
    lines += ["", "报告 JSON 与 CSV 是本页的同一数据版本；不以总览摘要替代原始 SQLite 与消息链证据。", ""]
    text = "\n".join(lines)
    md_path.write_text(text, encoding="utf-8")
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["scenario_id", "run_id", "evidence_mode", "concurrency", "attempt"] + list(PANEL_FIELDS))
        for row in state["observations"]:
            writer.writerow([plan["scenario_id"], plan["run_id"], report["evidence_mode"], row["concurrency"],
                             row["attempt"]] + [row["metrics"][field] for field in PANEL_FIELDS])
    escaped_md = html.escape(text)
    body = "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width'><title>" + html.escape(head[2:]) + "</title><style>body{max-width:1440px;margin:24px auto;padding:0 22px;color:#162c3e;background:#f5f8fb;font-family:system-ui,'Microsoft YaHei',sans-serif}header{background:#fff;border:1px solid #dce5ed;border-radius:12px;padding:20px}pre{white-space:pre-wrap;font-family:system-ui,'Microsoft YaHei',sans-serif;line-height:1.6}.warning{border-left:4px solid #ae6c1b;background:#fff8e9;padding:12px}table{border-collapse:collapse;width:100%;background:#fff}td,th{padding:8px;border:1px solid #dce5ed;text-align:right}th{background:#eaf1f6}td:first-child,th:first-child{text-align:left}</style></head><body><header><h1>" + html.escape(head[2:]) + "</h1></header><div class='warning'>" + html.escape(report['conclusion']['statement']) + "</div><pre>" + escaped_md + "</pre></body></html>"
    html_path.write_text(body, encoding="utf-8")
    return {"json": json_path, "markdown": md_path, "html": html_path, "csv": csv_path}
