"""Standard, single-snapshot performance-report artifacts.

This module only formats already persisted results. It never sends model requests,
changes an execution, or converts a completed run into a capacity certification.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import html
import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote


WORKSPACE_BASENAMES = {"perftest", "perftest_llm", "perftest_business"}
REPORT_SCHEMA = "testlab-performance-report/v1"
REPORT_HTML_RENDERER = "testlab-performance-report-html/v2"
REPORT_FORMATS = {
    "html": ("report.html", "text/html; charset=utf-8", "html"),
    "markdown": ("report.md", "text/markdown; charset=utf-8", "md"),
    "json": ("report.json", "application/json; charset=utf-8", "json"),
    "csv": ("panel_19.csv", "text/csv; charset=utf-8", "csv"),
}


def safe_download_name(filename: str) -> str:
    """Content-Disposition must be ASCII; preserve readable UTF-8 names via RFC 5987."""
    stem, dot, suffix = filename.rpartition(".")
    fallback = re.sub(r"[^A-Za-z0-9-]", "_", stem if dot else filename).strip("_-")
    suffix = re.sub(r"[^A-Za-z0-9]", "", suffix if dot else "html") or "html"
    return f"attachment; filename=\"{fallback or 'test-report'}.{suffix}\"; filename*=UTF-8''{quote(filename)}"


PANEL_FIELDS = (
    "total_requests", "successful_requests", "failed_requests", "error_rate_pct",
    "request_throughput_per_s", "latency_avg_ms", "latency_p50_ms", "latency_p95_ms",
    "latency_p99_ms", "latency_min_ms", "latency_max_ms", "ttft_avg_ms", "ttft_p95_ms",
    "generation_rate_tok_per_s", "output_tokens", "tpot_avg_ms", "itl_avg_ms",
    "total_tok_per_s", "kv_cache_hit_pct",
)
PANEL_LABELS = (
    ("总请求", ""), ("成功", ""), ("失败", ""), ("错误率", "%"),
    ("吞吐", "req/s"), ("平均时延", "ms"), ("P50", "ms"), ("P95", "ms"),
    ("P99", "ms"), ("最小", "ms"), ("最大", "ms"), ("平均 TTFT", "ms"),
    ("P95 TTFT", "ms"), ("生成速率", "tok/s"), ("生成 tokens", ""),
    ("平均 TPOT", "ms"), ("平均 ITL", "ms"), ("总吞吐", "tok/s"), ("KV 缓存命中", "%"),
)
SECRET_KEY_PARTS = (
    "api_key", "access_token", "refresh_token", "password", "secret",
    "authorization", "credential", "cookie", "private_key", "headers",
)
TOKEN_FIELD_SUFFIXES = ("_tokens", "_tokens_total", "_tokens_avg", "tokens_per_sec", "max_tokens")
SECRET_LITERAL = re.compile(
    r"(?i)(\bsk-[a-z0-9_-]{8,}|\bBearer\s+[a-z0-9._~+/-]{8,})")
SAFE_CONFIG_KEYS = {
    "model", "base_url", "url", "method", "concurrency", "duration_seconds", "ramp_seconds",
    "total_requests", "timeout_seconds", "cooldown_seconds", "max_tokens", "min_prompt_length",
    "max_prompt_length", "engine", "forms", "scan", "workloads", "execution", "concurrency_guard",
    "thresholds",     "slo", "sweep", "dataset", "dataset_id", "dataset_name", "dataset_field", "dataset_split",
    "tokenizer_path", "stream", "number", "parallel", "capacity_reference_conc",
    "capacity_percents", "termination_policy", "stopping_policy",
}


def _serialized(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _serialized(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_serialized(item) for item in value]
    if hasattr(value, "hex") and not isinstance(value, (str, int, float, bool, type(None))):
        return str(value)
    return value


def _is_secret_key(key: str) -> bool:
    normalized = key.lower().replace("-", "_")
    return (any(part in normalized for part in SECRET_KEY_PARTS)
            and not normalized.endswith(TOKEN_FIELD_SUFFIXES)
            and normalized not in {"token_limit", "token_usage"})


def _public(value: Any, parent_key: str = "") -> Any:
    """Drop credential containers by name, without deleting token measurements.

    A prior substring rule for ``token`` hid max_tokens and token counters rather
    than redacting only secrets. Metric names and non-secret config are retained.
    """
    if _is_secret_key(parent_key):
        return "[已排除]"
    if isinstance(value, dict):
        return {str(key): _public(item, str(key)) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_public(item) for item in value]
    if isinstance(value, str):
        return SECRET_LITERAL.sub("[已排除]", value)
    return _serialized(value)


def _children(run: Any) -> list[dict[str, Any]]:
    config = getattr(run, "config", None) or {}
    metrics = getattr(run, "metrics", None) or {}
    return [item for item in config.get("scenarios") or metrics.get("scenarios") or []
            if isinstance(item, dict)]


def _selected_snapshot(run: Any, scenario: dict[str, Any]) -> dict[str, Any]:
    config = getattr(run, "config", None) or {}
    selected = [item for item in config.get("selected_scenarios") or [] if isinstance(item, dict)]
    if config.get("scope") == "operation":
        return {
            "scope": "operation",
            "snapshot_sha256": snapshot_sha({
                "_report_plan": True,
                "selected_scenarios": selected,
                "run_config": {key: _public(value, key) for key, value in config.items()
                               if key not in {"scenarios", "selected_scenarios", "worker"}},
            }),
            "scenarios": [{
                "scenario_id": item.get("scenario_id") or item.get("id"),
                "scenario_identifier": item.get("identifier") or item.get("scenario_identifier"),
                "name": item.get("name"), "category": item.get("category"),
                "config": {key: _public(value, key) for key, value in (item.get("config") or {}).items()
                           if key in SAFE_CONFIG_KEYS},
                "sweep": _public(item.get("sweep") or {}),
                "thresholds": _public(item.get("thresholds") or {}),
            } for item in selected],
        }
    return {key: _public(value, key)
            for key, value in {**(scenario.get("config") or {}), **config}.items()
            if key in SAFE_CONFIG_KEYS}


def _configuration(run: Any, scenario: dict[str, Any] | None = None) -> dict[str, Any]:
    snapshot = _selected_snapshot(run, scenario or {})
    return {**snapshot, "secrets_included": False}


def _panel(metrics: dict[str, Any], engine: str | None = None) -> dict[str, Any]:
    """The production panel implementation remains the only metric-definition source.

    Translate the persisted platform metric names back to the raw EvalScope/Agent
    shapes it accepts. Missing values stay None; never substitute TPOT or output
    throughput for a metric that the original snapshot did not contain.
    """
    import importlib.util

    module_path = Path(__file__).resolve().parents[3] / "backend/workspace/perftest/sweep/prod_metrics_19.py"
    spec = importlib.util.spec_from_file_location("testlab_prod_metrics_19", module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("生产 19 项面板实现不可加载")
    panel = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(panel)

    count = metrics.get("total_requests")
    failed = metrics.get("failed")
    success = metrics.get("success")
    output_tokens = metrics.get("output_tokens")
    if output_tokens is None:
        output_tokens = metrics.get("output_tokens_total")
    if output_tokens is None:
        output_tokens = metrics.get("completion_tokens_total")
    latency = metrics.get("avg_ms")
    average_output = output_tokens / count if output_tokens is not None and count else None
    rows = [{"Percentiles": label, "Latency (s)": metrics.get(key) / 1000
             if metrics.get(key) is not None else None,
             "TTFT (ms)": metrics.get("ttft_p95_ms") if label == "95%" else None}
            for label, key in (("50%", "p50_ms"), ("95%", "p95_ms"),
                               ("99%", "p99_ms"), ("min", "min_ms"), ("max", "max_ms"))]
    raw = {"metrics": {
        "Total Requests": count, "Success Requests": success, "Failed Requests": failed,
        "Avg Latency (s)": latency / 1000 if latency is not None else None,
        "Req Throughput (req/s)": metrics.get("rps"),
        "Avg TTFT (ms)": metrics.get("ttft_avg_ms"),
        "Avg Output Tokens": average_output,
        "Avg TPOT (ms)": metrics.get("tpot_avg_ms"), "Avg ITL (ms)": metrics.get("itl_avg_ms"),
        "Total Throughput (tok/s)": metrics.get("total_throughput_tok_s"),
        "KV Cache Hit Rate (%)": metrics.get("kv_cache_hit_rate_pct"),
    }, "percentiles": rows}
    if (engine or metrics.get("engine")) == "agent":
        raw = {"flat": {
            "requests": count, "errors": failed, "avg_lat_ms": latency,
            "rps": metrics.get("rps"), "error_rate": metrics.get("error_rate"),
            "p50_ms": metrics.get("p50_ms"), "p95_ms": metrics.get("p95_ms"),
            "p99_ms": metrics.get("p99_ms"), "min_ms": metrics.get("min_ms"),
            "max_ms": metrics.get("max_ms"), "ttft_avg_ms": metrics.get("ttft_avg_ms"),
            "ttft_p95_ms": metrics.get("ttft_p95_ms"), "avg_out_tok": average_output,
            "out_tok_total": output_tokens, "tpot_avg_ms": metrics.get("tpot_avg_ms"),
            "itl_avg_ms": metrics.get("itl_avg_ms"),
            "total_tok_per_s": metrics.get("total_throughput_tok_s"),
            "kv_cache_hit_pct": metrics.get("kv_cache_hit_rate_pct"),
        }}
        values = panel.from_agent(raw)
    else:
        values = panel.from_evalscope(raw)
        values[14] = output_tokens  # Persisted total, not a new duration-derived estimate.
    return dict(zip(PANEL_FIELDS, values))


def _child_for_tier(run: Any, tier: dict[str, Any]) -> dict[str, Any]:
    children = _children(run)
    if len(children) == 1 and tier in (children[0].get("sweep_tiers") or []):
        return children[0]
    for child in children:
        if tier.get("scenario_id") in {child.get("scenario_id"), child.get("id")}:
            return child
    return {}


def _plan_for_tier(run: Any, scenario: dict[str, Any], child: dict[str, Any]) -> dict[str, Any]:
    # Original selected_scenarios never credentials; keep them out of this
    # fallback. The child and scenario arguments are sanitized snapshots too.
    return child.get("config") or scenario.get("config") or {}
def _load_form(plan: dict[str, Any], tier: dict[str, Any]) -> str | None:
    form = tier.get("form")
    if form:
        return str(form)
    # Parallel/sweep describes concurrency expansion, not the requested load
    # shape. Dataset is the default only when the saved plan proves it.
    if any(plan.get(key) is not None for key in ("dataset_id", "dataset_name", "dataset")):
        return "dataset"
    if plan.get("min_prompt_length") is not None or plan.get("max_prompt_length") is not None:
        return "random"
    return None


def _observations(run: Any, scenario: dict[str, Any]) -> list[dict[str, Any]]:
    metrics = getattr(run, "metrics", None) or {}
    if (scenario.get("config") or {}).get("engine") == "capacity_framework":
        return []  # Original framework evidence is the only source for these reports.
    if not metrics:
        return []  # A batch view with no aggregate snapshot must not become a measured tier.
    engine = metrics.get("engine") or (getattr(run, "config", None) or {}).get("engine")
    tiers = metrics.get("sweep_tiers") or metrics.get("capacity_tiers") or []
    if not tiers:
        tiers = [{"concurrency": (getattr(run, "config", None) or {}).get("concurrency"), "metrics": metrics,
                  "status": getattr(run, "status", None), "evidence_kind": "legacy_summary"}]
    rows = []
    for index, tier in enumerate(tiers, 1):
        measured = tier.get("metrics") or {}
        if not measured:
            continue
        child = _child_for_tier(run, tier)
        plan = _plan_for_tier(run, scenario, child)
        remote = measured.get("remote_execution") or {}
        evidence = remote.get("evidence") or {}
        aggregate_evidences = metrics.get("evidence_manifests") or []
        matching_evidence = next((item for item in aggregate_evidences
                                  if item.get("identifier") == tier.get("identifier")), {})
        rows.append({
            "sequence": index, "identifier": tier.get("identifier"),
            "scenario_identifier": child.get("scenario_identifier") or scenario.get("identifier"),
            "scenario_name": child.get("name") or scenario.get("name"),
            "category": child.get("category") or getattr(run, "category", ""),
            "concurrency": tier.get("concurrency"),
            "form": _load_form(plan, tier), "status": tier.get("status"),
            "run_uuid": remote.get("run_uuid"),
            "engine": measured.get("engine") or engine,
            "execution_duration_ms": tier.get("duration_ms"),
            "window_seconds": plan.get("duration_seconds"),
            "complete_window": tier.get("complete_window"),
            "evidence_kind": tier.get("evidence_kind"),
            "load_profile": _public({key: plan.get(key) for key in (
                "duration_seconds", "ramp_seconds", "total_requests", "cooldown_seconds",
                "max_tokens", "dataset_field", "dataset_name", "dataset_id", "dataset_split",
                "tokenizer_path", "stream", "min_prompt_length", "max_prompt_length")
                                    if plan.get(key) is not None}),
            "slo": _public(tier.get("thresholds") or child.get("thresholds") or plan.get("thresholds") or {}),
            "thresholds_passed": remote.get("thresholds_passed"),
            "failure_reasons": _public(tier.get("failure_reasons") or child.get("failure_reasons") or []),
            "error_message": tier.get("error_message") or tier.get("error"),
            "evidence": {
                "manifest_sha256": evidence.get("manifest_sha256") or matching_evidence.get("sha256"),
                "artifact_dir": evidence.get("remote_evidence_dir"),
                "remote_dir": remote.get("remote_dir"), "remote_exit_code": remote.get("remote_exit_code"),
                "sqlite_verified": None, "plan_sha256": evidence.get("plan_sha256"),
            },
            "panel": _panel(measured, engine),
        })
    return rows


def report_document(run: Any, scenario: dict[str, Any], *, project_identifier: str, history_backfill: bool) -> dict[str, Any]:
    metrics = getattr(run, "metrics", None) or {}
    rows = _observations(run, scenario)
    engine = metrics.get("engine") or (scenario.get("config") or {}).get("engine") or (getattr(run, "config", None) or {}).get("engine")
    return {
        "schema": REPORT_SCHEMA,
        "title": f"{scenario.get('name') or getattr(run, 'name', '')} · {getattr(run, 'identifier', '')}",
        "project_identifier": project_identifier,
        "run_identifier": getattr(run, "identifier", ""),
        "scenario_identifier": scenario.get("identifier") or "",
        "scenario_name": scenario.get("name") or getattr(run, "name", ""),
        "category": getattr(run, "category", ""),
        "model_id": (scenario.get("config") or {}).get("model") or (getattr(run, "config", None) or {}).get("model"),
        "status": getattr(run, "status", None),
        "started_at": _serialized(getattr(run, "started_at", None)),
        "finished_at": _serialized(getattr(run, "finished_at", None)),
        "duration_ms": getattr(run, "duration_ms", None),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": {
            "execution_snapshot": True,
            "history_backfill": history_backfill,
            "batch_view_only": bool((getattr(run, "config", None) or {}).get("_report_view_only")),
            "engine": engine,
            "sql_evidence_included": False,
            "evidence_reference_only": True,
            "evidence_files_rewritten": False,
            "note": "从该运行保存的指标、脱敏配置与错误明细格式化；不重算或修改原始测量，未发送模型请求。" if history_backfill
                    else "同一运行收尾快照的视图；不替代原始 SQLite、日志或消息链证据。",
        },
        "configuration": _configuration(run, scenario),
        "slo": {
            "configured": _serialized((getattr(run, "config", None) or {}).get("thresholds")),
            "evaluation": "目标测试阈值，不是签署 SLA；无阈值时不推断合格。",
        },
        "terminal_result": {
            "status": getattr(run, "status", None),
            "failure_reasons": _serialized(getattr(run, "failure_reasons", None) or []),
            "error_message": getattr(run, "error_message", None),
        },
        "observations": rows,
        "aggregate_metrics": _public(metrics),
        "children": _compact_children(run),
        "capacity": _public(metrics.get("capacity_report")),
        "limitations": [
            "完成一次测量不等于证明产能极限、独占资源安全容量或长期稳定性。",
            "有值的指标来自所列运行快照；缺失指标保留为空，不按零、TTFT/TPOT 或其它指标伪造。",
            "单档或聚合历史结果不具备各并发档完整请求级窗口的独立证据，不作 Goodput 认证。",
            "总吞吐为记录中的输入+输出 token/有效测量时间；生成速率为该执行器保存的平均请求生成速率，两者不可互换。",
            "缓存命中仅按执行器已有观测展示；没有观测时不将零解释为无缓存命中认证。",
            *(["无父行的历史批量记录仅作为页面视图汇总已保存子运行，不新增父运行、不合成聚合观测，也不改写任何原始记录。"]
              if (getattr(run, "config", None) or {}).get("_report_view_only") else []),
        ],
    }


def format_value(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:,.3f}"
    return str(value)


def _compact_children(run: Any) -> list[dict[str, Any]]:
    """Useful scenario summaries without credentials, prompts or duplicated tiers."""
    result = []
    for child in _children(run):
        metrics = child.get("metrics") or {}
        result.append({
            key: child.get(key) for key in (
                "scenario_id", "scenario_identifier", "name", "category", "status", "error_message",
                "duration_ms", "scenario_index") if child.get(key) is not None
        } | {
            "metrics": _public({key: value for key, value in metrics.items()
                                if key not in {"sweep_tiers", "scenarios", "raw", "messages", "prompts"}}),
            "failure_reasons": _public(child.get("failure_reasons") or []),
        })
    return result


def report_markdown(document: dict[str, Any]) -> str:
    source = "历史执行结果补建（非重新测量）" if document["source"]["history_backfill"] else "执行收尾快照"
    lines = [
        f"# 性能测试报告｜{document['scenario_name']}", "",
        f"> 数据来源：{source}。Schema：`{document['schema']}`。", "",
        "## 一、运行身份与结论边界", "",
        f"- 项目 / 场景 / 运行：`{document['project_identifier']}` / `{document['scenario_identifier']}` / `{document['run_identifier']}`",
        f"- 模型：`{document.get('model_id') or '-'}`；类别：`{document['category']}`；终态：`{document['status']}`",
        f"- 开始 / 结束：{document.get('started_at') or '-'} / {document.get('finished_at') or '-'}",
        f"- 原始执行配置快照 SHA256：`{document['configuration'].get('snapshot_sha256') or '原子运行未单独记录'}`",
        "- 本报告只陈述已有执行证据，不将完成状态等同于产能认证。", "",
        "## 二、执行配置（已排除密钥）", "", "```json",
        json.dumps(document["configuration"], ensure_ascii=False, indent=2), "```", "",
        "## 三、逐档 19 项性能面板", "",
        "生成 tokens 优先使用快照中的 `output_tokens`，兼容快照中的 `completion_tokens_total`；大模型总吞吐不做跨档错误求和。", "",
    ]
    for row in document["observations"]:
        lines += [f"### {row.get('scenario_identifier') or '-'} / {row.get('identifier') or '-'} / 并发 {format_value(row.get('concurrency'))}（{(row.get('form') or 'dataset')} / {row.get('status') or '-'}）", "",
                  "| 指标 | 单位 | 数值 |", "|---|---|---:|"]
        for field, (label, unit) in zip(PANEL_FIELDS, PANEL_LABELS):
            lines.append(f"| {label} | {unit or '-'} | {format_value(row['panel'][field])} |")
        lines += ["", f"- 当档负载：`{json.dumps({'concurrency': row.get('concurrency'), **row.get('load_profile', {})}, ensure_ascii=False)}`；执行耗时：{format_value(row.get('execution_duration_ms'))} ms",
                  f"- 计划测量窗口：{format_value(row.get('window_seconds'))} 秒；完整窗口证据：{format_value(row.get('complete_window'))}",
                  f"- SLO / 阈值通过：`{json.dumps(row.get('slo'), ensure_ascii=False)}` / {format_value(row.get('thresholds_passed'))}；失败说明：{format_value(row.get('error_message'))}",
                  f"- 证据清单 SHA256：`{row['evidence'].get('manifest_sha256') or '-'}`；原证据目录：`{row['evidence'].get('artifact_dir') or '-'}`", ""]
    if document.get("capacity"):
        lines += ["## 四、原容量框架判定摘要", "", "```json", json.dumps(document["capacity"], ensure_ascii=False, indent=2), "```", ""]
    if document.get("children"):
        lines += ["## 五、场景明细（各自独立统计）", "", "```json", json.dumps(document["children"], ensure_ascii=False, indent=2), "```", ""]
    lines += ["## 六、SLO、失败与未证明事项", "", document["slo"]["evaluation"], "```json",
              json.dumps(document["slo"]["configured"], ensure_ascii=False, indent=2), "```", "",
              "```json", json.dumps(document["terminal_result"], ensure_ascii=False, indent=2), "```", ""]
    lines += [f"- {item}" for item in document["limitations"]]
    lines += ["", "> HTML、Markdown、JSON、CSV 由同一快照生成；缺失字段保持为空。原始 SQLite、逐请求日志与消息链不在本文件中复制。", ""]
    return "\n".join(lines)


def panel_csv(document: dict[str, Any]) -> bytes:
    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow(["scenario_id", "run_id", "concurrency", "form", "status", *PANEL_FIELDS])
    for row in document["observations"]:
        writer.writerow([document["scenario_identifier"], document["run_identifier"], row.get("concurrency"),
                         row.get("form"), row.get("status"), *(row["panel"].get(field) for field in PANEL_FIELDS)])
    return b"\xef\xbb\xbf" + stream.getvalue().encode("utf-8")


def report_html(document: dict[str, Any], markdown: str) -> str:
    """Static, offline-safe report; no scripts, remote resources or live data."""
    def esc(value: Any) -> str:
        return html.escape(format_value(value))

    def section(title: str, content: str, ident: str = "") -> str:
        return f'<section id="{ident}"><h2>{html.escape(title)}</h2>{content}</section>'

    observations = document["observations"]
    total_requests = document["aggregate_metrics"].get("total_requests")
    if total_requests is None:
        total_requests = sum(row["panel"]["total_requests"] or 0 for row in observations)
    failed = document["aggregate_metrics"].get("failed")
    if failed is None:
        failed = sum(row["panel"]["failed_requests"] or 0 for row in observations)
    config_json = esc(json.dumps(document["configuration"], ensure_ascii=False, indent=2))
    navigation = "".join(f'<a href="#{ident}">{html.escape(label)}</a>' for ident, label in (
        ("overview", "运行概览"), ("tiers", "逐档指标"), ("scenarios", "场景明细"),
        ("slo", "终态与阈值"), ("evidence", "证据边界")))
    identity = "".join(f"<div><dt>{label}</dt><dd>{esc(value)}</dd></div>" for label, value in (
        ("项目 / 场景 / 运行", f"{document['project_identifier']} / {document['scenario_identifier'] or '-'} / {document['run_identifier']}"),
        ("模型 ID", document.get("model_id") or "-"),
        ("开始时间", document.get("started_at")), ("结束时间", document.get("finished_at")),
        ("运行耗时", f"{document['duration_ms'] / 1000:.2f} 秒" if document.get("duration_ms") is not None else "-"),
        ("计划快照 SHA256", document["configuration"].get("snapshot_sha256") or "原子运行未单独记录"),
        ("执行引擎", document["source"].get("engine") or (observations[0].get("engine") if observations else None) or "-"),
    ))
    overview = f'<dl class="identity">{identity}</dl><p class="source">{esc(document["source"]["note"])}</p>'
    cards = "".join(f'<div class="stat"><span>{label}</span><strong>{value}</strong></div>' for label, value in (
        ("运行终态", esc(document["status"])),
        ("保存档位", str(len(observations))),
        ("总请求", format_value(total_requests)),
        ("记录失败请求", format_value(failed)),
    ))
    cards += f'<div class="source-mark">{"历史结果补建 · 非重新测量" if document["source"]["history_backfill"] else "执行收尾快照"}</div>'
    tier_sections = []
    chart_series: dict[str, list[tuple[Any, Any]]] = {}
    columns = ["指标", *[f"并发 {esc(item.get('concurrency'))}" for item in observations]]
    column_groups = ('<col class="metric-label">'
                     + '<col class="metric-value">' * len(observations)) if observations else ""
    table_head = "".join(
        f"<th>{column}</th>" if index == 0
        else f'<th class="tier-heading">{column}</th>'
        for index, column in enumerate(columns)
    ) if observations else ""
    table_rows = []
    for field, (label, unit) in zip(PANEL_FIELDS, PANEL_LABELS):
        values = "".join(f'<td class="numeric">{esc(item["panel"].get(field))}</td>' for item in observations)
        table_rows.append(f"<tr><th>{html.escape(label)}<small>{html.escape(unit or '-')}</small></th>{values}</tr>")
    for row in observations:
        meta = "".join(f"<div><dt>{label}</dt><dd>{esc(value)}</dd></div>" for label, value in (
            ("子运行", row.get("identifier") or "-"),
            ("场景 / 负载形态", f"{row.get('scenario_identifier') or '-'} / {row.get('form') or '数据集'}"),
            ("引擎 / 状态", f"{row.get('engine') or '-'} / {row.get('status') or '-'}"),
            ("计划测量窗口", f"{row.get('window_seconds')} 秒"),
            ("实际执行耗时", f"{row['execution_duration_ms'] / 1000:.2f} 秒" if row.get("execution_duration_ms") is not None else "-"),
            ("当档负载", json.dumps({"concurrency": row.get("concurrency"), **row.get("load_profile", {})}, ensure_ascii=False)),
            ("阈值通过", row.get("thresholds_passed") if row.get("thresholds_passed") is not None else "未评估"),
            ("完整窗口", row.get("complete_window") if row.get("complete_window") is not None else "未证明"),
            ("证据清单 SHA256", row["evidence"].get("manifest_sha256") or "-"),
        ))
        evidence = esc(json.dumps(row["evidence"], ensure_ascii=False, indent=2))
        if row.get("thresholds_passed") is False or row.get("failure_reasons") or row.get("error_message"):
            note = esc({"failure_reasons": row.get("failure_reasons"), "error_message": row.get("error_message")})
        else:
            note = "未记录的窗口、Goodput、SQLite 字段保持为空，不自动推断。"
        tier_sections.append(f'<article class="tier" id="tier-{row["sequence"]}"><h3>{esc(row.get("scenario_identifier") or "逐档")} · 并发 {esc(row.get("concurrency"))} <span>{esc(row.get("status"))}</span></h3>'
                             f'<dl class="tier-meta">{meta}</dl><p>{html.escape(note)}</p><details><summary>原始证据引用（不复制文件）</summary><pre>{evidence}</pre></details></article>')
        if row.get("form") == "dataset" and row.get("concurrency") is not None:
            for key in ("total_tok_per_s", "request_throughput_per_s", "latency_p95_ms"):
                chart_series.setdefault(key, []).append((row["concurrency"], row["panel"].get(key)))
    table = '<div class="table-scroll"><table class="metrics"><colgroup>' + column_groups + '</colgroup><thead><tr>' + table_head + '</tr></thead><tbody>' + ''.join(table_rows) + '</tbody></table></div>'
    # Inline barcharts are a view of reported values only; absent rows produce no bars.
    bars = []
    for metric in ("total_tok_per_s", "request_throughput_per_s", "latency_p95_ms"):
        values = [(conc, value) for conc, value in chart_series.get(metric, []) if isinstance(value, (int, float))]
        if not values:
            continue
        maximum = max(value for _, value in values)
        svg = []
        for index, (conc, value) in enumerate(values):
            height = round(value / maximum * 180, 2) if maximum else 0
            x, y, color = 70 + index * 190, 215 - height, ("#2563eb", "#0d9488", "#d97706")[("total_tok_per_s", "request_throughput_per_s", "latency_p95_ms").index(metric)]
            svg.append(f'<text x="{x + 37}" y="{y - 10}" text-anchor="middle">{value:.2f}</text>')
            svg.append(f'<rect x="{x}" y="{y}" width="74" height="{height}" rx="5" fill="{color}"/>')
            svg.append(f'<text x="{x + 37}" y="240" text-anchor="middle">并发 {conc}</text>')
        width = max(650, 110 + len(values) * 190)
        bars.append(f'<figure><figcaption>{html.escape(dict(total_tok_per_s="总吞吐 tok/s", request_throughput_per_s="请求吞吐 req/s", latency_p95_ms="端到端 P95 ms")[metric])} · 仅为已保存观察，不代表拐点</figcaption><svg viewBox="0 0 {width} 265" width="100%" height="265" role="img"><line x1="30" y1="215" x2="{width - 30}" y2="215" stroke="#dbe4ec"/>{"".join(svg)}</svg></figure>')
    scenario_rows = "".join("<tr>" + "".join(f"<td>{esc(value)}</td>" for value in (
        child.get("scenario_identifier") or "-", child.get("name"), child.get("category"), child.get("status"),
        (child.get("metrics") or {}).get("total_requests"), (child.get("metrics") or {}).get("failed"),
        (child.get("metrics") or {}).get("rps"), (child.get("metrics") or {}).get("p95_ms"),
        child.get("error_message") or "-")) + "</tr>" for child in document["children"]) or "<tr><td colspan=\"9\">本次为单场景报告，无额外批量子场景。</td></tr>"
    terminal = esc(json.dumps(document["terminal_result"], ensure_ascii=False, indent=2))
    slo_rows = "".join("<tr>" + "".join(f'<td class=\"wrap\">{esc(value)}</td>' for value in (
        row.get("scenario_identifier") or "-", row.get("identifier") or "-", json.dumps(row.get("slo"), ensure_ascii=False),
        "未评估" if row.get("thresholds_passed") is None else ("通过" if row["thresholds_passed"] else "未通过"),
        row["evidence"].get("manifest_sha256") or "-", row["evidence"].get("artifact_dir") or "-")) + "</tr>" for row in observations)
    limitations = "".join(f"<li>{html.escape(item)}</li>" for item in document["limitations"])
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="testlab-report-renderer" content="{REPORT_HTML_RENDERER}"><title>{esc(document["title"])}</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#f4f7fb;color:#172d40;font:14px/1.65 system-ui,-apple-system,"Microsoft YaHei",sans-serif}}
a{{color:#315b75;text-decoration:none}}.layout{{display:grid;grid-template-columns:210px minmax(0,1fr);gap:28px;max-width:1660px;margin:auto;padding:30px}}
aside{{position:sticky;top:30px;align-self:start;padding:20px 14px;border-right:1px solid #dae4ec}}aside strong{{display:block;font-size:16px;margin:0 10px 18px}}nav a{{display:block;padding:7px 10px;border-radius:6px}}nav a:hover{{background:#e5ecf4}}aside p{{font-size:12px;color:#647586;padding:0 10px}}
main{{min-width:0}}header,section{{background:#fff;border:1px solid #dbe5ed;border-radius:12px;padding:26px;margin-bottom:24px}}h1{{font-size:27px;line-height:1.3;margin:0 0 8px}}h2{{font-size:20px;margin:0 0 20px}}h3{{font-size:16px;margin:0 0 16px}}h3 span{{font-size:12px;color:#647586;margin-left:8px}}.sub,.source{{color:#617588}}.stats{{display:flex;gap:12px;flex-wrap:wrap;margin-top:22px}}.stat{{border-left:3px solid #28658b;background:#f1f6f9;padding:12px 20px;min-width:140px}}.stat span{{display:block;font-size:12px;color:#667b8c}}.stat strong{{font-size:20px}}.source-mark{{margin-left:auto;padding:12px;color:#795919;font-size:12px}}.identity{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px 28px}}dt{{font-size:12px;color:#627b8e}}dd{{margin:3px 0;overflow-wrap:anywhere}}button,a.btn,select{{border:1px solid #a9becd;background:#fff;color:#173a52;border-radius:6px;padding:9px 13px;font-size:14px;cursor:pointer;display:inline-block;margin-right:6px}}button:hover,a.btn:hover{{background:#eef4f8}}.actions{{display:flex;flex-wrap:wrap;gap:9px;align-items:center;margin-top:14px}}.actions>*{{margin-right:0}}.metrics{{table-layout:fixed}}.metrics col.metric-label{{width:220px}}.metrics col.metric-value{{width:160px}}.metrics thead th.tier-heading,.metrics td.numeric{{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}}.notice{{border-left:4px solid #b98423;background:#fff8e8;padding:14px 18px}}.table-scroll{{overflow:auto}}table{{border-collapse:collapse;width:100%;}}th,td{{border-bottom:1px solid #e3eaf0;padding:9px 12px;text-align:left;vertical-align:top}}thead th{{background:#f2f6f9;font-weight:600}}td.numeric{{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}}th small{{display:block;font-weight:normal;color:#758997}}.tier{{padding:20px 0;border-bottom:1px solid #e4ebf1}}.tier:last-child{{border-bottom:0}}.tier-meta{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px 18px}}.charts{{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:20px}}figure{{margin:0;overflow:auto}}figcaption{{font-size:12px;color:#597184;margin-bottom:10px}}svg text{{fill:#486072;font-size:12px}}details{{margin-top:14px}}summary{{cursor:pointer}}pre{{white-space:pre-wrap;overflow-wrap:anywhere;font:12px/1.65 ui-monospace,Consolas,monospace;background:#f6f8fa;padding:14px;border-radius:6px}}.wrap{{overflow-wrap:anywhere;min-width:140px}}footer{{color:#647c8e;font-size:12px;padding:10px 0 30px}}
@media(max-width:850px){{.layout{{display:block;padding:12px}}aside{{position:static;border-right:0;padding:6px}}nav{{display:flex;flex-wrap:wrap;gap:3px}}.identity,.tier-meta{{grid-template-columns:1fr}}section{{padding:18px}}}}
@media print{{body{{background:#fff;font-size:10px}}.layout{{display:block;padding:0}}aside,.actions{{display:none}}section,header{{box-shadow:none;break-inside:avoid;border-color:#bac8d0;padding:14px;margin-bottom:12px}}.table-scroll{{overflow:visible}}.tier{{break-inside:avoid}}a{{color:inherit}}pre{{font-size:8px}}}}
</style></head><body><div class="layout"><aside><strong>性能测试报告</strong><nav>{navigation}</nav><p>{esc(document["schema"])}<br>数据不联网，无脚本，不加载外部资源。<br>报告生成：{esc(document["generated_at"])}</p></aside><main>
<header><h1>{esc(document["scenario_name"])}</h1><p class="sub">{esc(document["project_identifier"])} / {esc(document["run_identifier"])} · {esc(document["model_id"])}</p><div class="stats">{cards}</div><div class="actions"><a class="btn" href="?format=html&download=true">下载 HTML</a><a class="btn" href="?format=markdown&download=true">下载 Markdown</a><a class="btn" href="?format=json&download=true">下载 JSON</a><a class="btn" href="?format=csv&download=true">下载 19 项 CSV</a><button type="button" onclick="window.print()">打印 / 导出 PDF</button></div></header>
{section("一、运行身份与数据来源", overview, "overview")}
<div class="notice">执行完成不等于达到产能极限、独占安全容量或长期稳定。缺失证据保持缺失，不以模拟数据或其它运行补造。</div><br>
{section("二、执行配置（仅展示脱敏快照）", f'<pre>{config_json}</pre>')}
{section("三、逐档 19 项指标", table + '<p class="sub">同表跨并发列来自同一运行同一场景；缺失字段显示为 -，TPOT、ITL 和总吞吐口径不可混用。</p>' + ''.join(tier_sections), "tiers")}
{section("四、吞吐与时延观察", '<div class="charts">' + ''.join(bars) + '</div>' if bars else '<p>当前保存结果未提供可绘制的同场景实测负载指标，不生成趋势图。</p>', "charts")}
{section("五、场景明细（各自独立统计）", f'<div class="table-scroll"><table><thead><tr><th>场景</th><th>名称</th><th>类别</th><th>状态</th><th>请求</th><th>失败</th><th>RPS</th><th>P95 ms</th><th>错误</th></tr></thead><tbody>{scenario_rows}</tbody></table></div><p class="sub">跨场景不累计百分位、TTFT、TPOT 或总吞吐。</p>', "scenarios")}
{section("六、SLO、终态与失败原因", f'<p>{esc(document["slo"]["evaluation"])}</p><pre>{esc(json.dumps(document["slo"]["configured"], ensure_ascii=False, indent=2))}</pre><pre>{terminal}</pre>', "slo")}
{section("七、证据引用与未证明事项", (f'<div class="table-scroll"><table><thead><tr><th>场景</th><th>子运行</th><th>SLO</th><th>阈值结果</th><th>证据 SHA256</th><th>证据目录</th></tr></thead><tbody>{slo_rows}</tbody></table></div>' if observations else '<p>该批量视图没有独立聚合测量档位；请查看各已保存原子运行，不合成产能观察。</p>') + f'<h3>不可越过的结论边界</h3><ul>{limitations}</ul><p class="sub">不复制或改写原始 SQLite、逐请求日志和消息链；此报告不是原始证据完整性的替代证明。</p><details><summary>Markdown 同源文本</summary><pre>{esc(markdown)}</pre></details>', "evidence")}
<footer>{esc(document["schema"])} · 四种视图来自同一保存快照 · 未发送压测或模型请求</footer></main></div></body></html>'''


def _write_atomic(path: Path, content: bytes) -> None:
    temp = path.with_name(f".{path.name}.{base64.urlsafe_b64encode(hashlib.sha256(path.name.encode()).digest()[:6]).decode()}.tmp")
    try:
        temp.write_bytes(content)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def refresh_stored_html(document: dict[str, Any], path: Path) -> bytes:
    """Refresh presentation only; keep the measured JSON/Markdown/CSV byte-identical."""
    content = report_html(document, report_markdown(document)).encode("utf-8")
    _write_atomic(path, content)
    return content


def snapshot_sha(document: dict[str, Any]) -> str:
    copy = {key: value for key, value in document.items() if key not in {"generated_at", "snapshot_sha256"}}
    return hashlib.sha256(json.dumps(copy, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def report_dir_for(run: Any, project_identifier: str) -> Path:
    from deeptutor.testlab_backend.services import perf_report

    return perf_report.report_file(project_identifier, run.identifier,
                                   perf_report.run_report_category(run)).parent


def build_snapshot_reports(run: Any, scenario: dict[str, Any], *, project_identifier: str,
                           history_backfill: bool) -> dict[str, bytes]:
    """Format all views from one snapshot, without writing any result or evidence."""
    document = report_document(run, scenario, project_identifier=project_identifier,
                               history_backfill=history_backfill)
    document["snapshot_sha256"] = snapshot_sha(document)
    markdown = report_markdown(document)
    return {
        "report.html": report_html(document, markdown).encode("utf-8"),
        "report.md": markdown.encode("utf-8"),
        "report.json": json.dumps(document, ensure_ascii=False, indent=2, default=str).encode("utf-8"),
        "panel_19.csv": panel_csv(document),
    }


def write_snapshot_reports(run: Any, scenario: dict[str, Any], *, project_identifier: str,
                           history_backfill: bool, directory: Path | None = None) -> dict[str, bytes]:
    """Publish four views atomically, never altering the original run/evidence.

    ``directory`` places sidecars beside a historical HTML only when explicitly
    requested by that compatibility path, never in a different run's workspace.
    """
    files = build_snapshot_reports(run, scenario, project_identifier=project_identifier,
                                   history_backfill=history_backfill)
    target = directory or report_dir_for(run, project_identifier)
    target.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        temp = target / f".{name}.{base64.urlsafe_b64encode(hashlib.sha256(run.identifier.encode()).digest()[:6]).decode()}.tmp"
        try:
            temp.write_bytes(content)
            temp.replace(target / name)
        finally:
            temp.unlink(missing_ok=True)
    return files


def stored_report(run: Any, project_identifier: str, format: str):
    """Return (file, source_html), restricting legacy fallback to its own directory."""
    from deeptutor.testlab_backend.services import perf_report

    for directory in (report_dir_for(run, project_identifier),
                      perf_report.report_file(project_identifier, run.identifier).parent):
        html_path = directory / "index.html"
        html_exists = html_path.is_file()
        workspace_name = directory.parents[2].name if len(directory.parents) > 2 else ""
        if workspace_name in WORKSPACE_BASENAMES:
            path = directory / REPORT_FORMATS[format][0]
            if path.is_file():
                return None if format == "html" and html_exists else path, html_path if html_exists else None
        if html_exists:
            return directory / "report.html" if format == "html" and (directory / "report.html").is_file() else None, html_path
    return None, None


def stored_or_backfilled_report(run: Any, scenario: dict[str, Any], project_identifier: str,
                                format: str):
    """Return a current, matching standard view of this one saved snapshot.

    Sidecars of another schema/snapshot are not a reason to hide report access.
    Index.html from an older renderer remains preserved for provenance; it is
    never advertised as the standard view nor extended as an original source.
    """
    if run.status in {"running", "pending"}:
        raise ValueError("运行尚未结束，不能补建报告")
    from deeptutor.testlab_backend.services import perf_report
    for directory in (report_dir_for(run, project_identifier),
                      perf_report.report_file(project_identifier, run.identifier).parent):
        path = directory / "report.json"
        if not path.is_file():
            continue
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError, UnicodeError):
            continue
        if (document.get("schema") != REPORT_SCHEMA
                or document.get("run_identifier") != getattr(run, "identifier", None)
                or document.get("snapshot_sha256") != snapshot_sha(document)):
            continue
        # Compare the snapshot digest, not generation timestamps or serialized
        # spacing. Reuse all four persisted views verbatim when they match;
        # otherwise rebuild them from the saved run, without re-measuring.
        generated = report_document(
            run, scenario, project_identifier=project_identifier,
            history_backfill=bool((document.get("source") or {}).get("history_backfill", True)),
        )
        generated["snapshot_sha256"] = snapshot_sha(generated)
        if (generated["snapshot_sha256"] == document["snapshot_sha256"]
                and all((directory / name).is_file() for name, _, _ in REPORT_FORMATS.values())):
            requested_name = REPORT_FORMATS[format][0]
            html_stale = format == "html" and (
                f'content="{REPORT_HTML_RENDERER}"'.encode()
                not in (directory / "report.html").read_bytes()
            )
            if html_stale:
                content = refresh_stored_html(document, directory / "report.html")
            else:
                content = (directory / requested_name).read_bytes()
            return content, REPORT_FORMATS[format][1], directory / "report.html", html_stale
    # No matching standard snapshot exists. Keep sidecars beside its own legacy
    # HTML, while the canonical new-domain directory takes precedence.
    directory = report_dir_for(run, project_identifier)
    if not (directory / "index.html").is_file():
        _, legacy = stored_report(run, project_identifier, "html")
        directory = legacy.parent if legacy is not None else directory
    files = write_snapshot_reports(run, scenario, project_identifier=project_identifier,
                                   history_backfill=True, directory=directory)
    return files[REPORT_FORMATS[format][0]], REPORT_FORMATS[format][1], \
        directory / "report.html", True
