"""既有 llm-capacity-framework 的场景契约。

这里只做配置校验、脱敏和报告映射；测量控制始终在源框架的
``capacity.py prepare/run`` 状态机中，不进入 EvalScope sweep。
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

ENGINE = "capacity_framework"
SCENARIO_TYPE = "llm_capacity"
CONFIRMATION = "I_UNDERSTAND_THIS_CAN_ISSUE_MODEL_REQUESTS"
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_ALLOWED = {
    "engine", "scenario_type", "model", "model_key", "base_url", "api_key",
    "credential_env", "form", "forms", "workloads", "expected_hostname", "scan", "concurrency_guard",
    "execution", "scan_description", "description",
}
_SCAN_KEYS = {"start_concurrency", "step", "end_concurrency", "discard_s", "measure_s", "cooldown_s",
              "terminal_grace_s", "tier_mode", "explicit_tiers"}
_SCAN_REQUIRED = _SCAN_KEYS - {"tier_mode", "explicit_tiers"}
_GUARD_KEYS = {"total_limit", "per_key_limit", "key_count"}
_EXECUTION_KEYS = {"slo_stop_policy", "request_timeout_s", "connect_timeout_s"}


def is_capacity(config: dict | None) -> bool:
    return bool(config) and config.get("engine") == ENGINE


def _integer(container: dict, key: str, low: int, high: int) -> int:
    value = container.get(key)
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{key} 必须是 [{low}, {high}] 范围内的整数")
    return value


def normalize(config: dict) -> dict:
    """严格拒绝跨引擎字段；返回的场景快照仍含 DB 内的秘密，响应时须脱敏。"""
    if not isinstance(config, dict):
        raise ValueError("产能场景配置必须是 object")
    unexpected = set(config) - _ALLOWED
    if unexpected:
        raise ValueError("capacity_framework 不接受旧引擎字段: " + ", ".join(sorted(unexpected)))
    required = {"engine", "scenario_type", "model", "base_url", "expected_hostname", "scan", "concurrency_guard", "execution"}
    if not required.issubset(config) or ("form" not in config and "forms" not in config):
        raise ValueError("产能场景缺少: " + ", ".join(sorted((required | {"forms"}) - set(config))))
    forms = config.get("forms") or ([config["form"]] if config.get("form") else [])
    if (config["scenario_type"] != SCENARIO_TYPE or not isinstance(forms, list) or not forms
            or len(set(forms)) != len(forms) or set(forms) - {"dataset", "agent"}):
        raise ValueError("forms 至少选择 dataset/agent 之一，不能重复")
    requested_form = config.get("form")
    if requested_form is not None and (len(forms) != 1 or forms[0] != requested_form):
        raise ValueError("单形态 form 与 forms 不一致")
    model = str(config["model"] or "")
    if not model or any(ord(char) < 32 for char in model) or len(model) > 200:
        raise ValueError("model 必须是非空且区分大小写的模型 ID")
    model_key = str(config.get("model_key") or model)
    if not _IDENTIFIER.fullmatch(model_key):
        raise ValueError("model_key 必须是受限 ASCII 标识")
    base_url = str(config["base_url"] or "").rstrip("/")
    if not re.fullmatch(r"https?://[^\s/]+(?::\d+)?(?:/v1)?", base_url):
        raise ValueError("base_url 必须是 http(s) 主机地址或 /v1 根路径，不含请求路径")
    hostname = str(config["expected_hostname"] or "")
    if not _IDENTIFIER.fullmatch(hostname):
        raise ValueError("expected_hostname 是压测机上待核验的真实 hostname")
    credential_env = config.get("credential_env", "MODEL_GATEWAY_API_KEY")
    if credential_env != "MODEL_GATEWAY_API_KEY":
        raise ValueError("credential_env 固定为 MODEL_GATEWAY_API_KEY，禁止自定义秘密注入通道")
    scan = dict(config["scan"])
    guard = config["concurrency_guard"]
    execution = config["execution"]
    for value, keys, name in ((scan, _SCAN_KEYS, "scan"), (guard, _GUARD_KEYS, "concurrency_guard"), (execution, _EXECUTION_KEYS, "execution")):
        if not isinstance(value, dict) or set(value) - keys or (name == "scan" and not _SCAN_REQUIRED.issubset(scan)):
            raise ValueError(f"{name} 包含未知键或缺少必需键")
    start = _integer(scan, "start_concurrency", 1, 1024)
    step = _integer(scan, "step", 1, 1024)
    end = _integer(scan, "end_concurrency", start, 1024)
    scan.update(parse_schedule(config.get("scan_description") or "", start, step, end))
    custom = scan.get("tier_mode") == "custom"
    if custom:
        levels = scan.get("explicit_tiers")
        if (not isinstance(levels, list) or not levels or any(type(v) is not int or v <= 0 for v in levels)
                or levels != sorted(set(levels)) or levels[0] != start or levels[-1] != end):
            raise ValueError("explicit_tiers 必须严格递增，并精确包含起止并发")
    elif "tier_mode" in scan or "explicit_tiers" in scan:
        raise ValueError("自定义档位必须同时设置 tier_mode=custom 与 explicit_tiers")
    else:
        levels = list(range(start, end + 1, step))
        if step % 32 or levels[-1] != end:
            raise ValueError("步进必须是 32 的倍数，且必须精确到达 end_concurrency")
    scan["tiers"] = levels
    for value in levels:
        if value > min(guard["total_limit"], guard["per_key_limit"] * guard["key_count"]):
            raise ValueError("并发档位超过 concurrency_guard")
    for key in ("discard_s", "measure_s", "terminal_grace_s"):
        _integer(scan, key, 1, 604800)
    _integer(scan, "cooldown_s", 0, 3600)
    _integer(guard, "total_limit", 1, 1024)
    _integer(guard, "per_key_limit", 1, 1024)
    _integer(guard, "key_count", 1, 100)
    if end > min(guard["total_limit"], guard["per_key_limit"] * guard["key_count"]):
        raise ValueError("最高并发超过 concurrency_guard")
    if execution["slo_stop_policy"] not in {"observe_and_continue", "stop_after_next_slo_breach"}:
        raise ValueError("未知 slo_stop_policy")
    for key in ("request_timeout_s", "connect_timeout_s"):
        value = execution[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 1 <= value <= 86400:
            raise ValueError(f"{key} 必须是正数秒")
    api_key = config.get("api_key") or ""
    if not isinstance(api_key, str) or any(char in api_key for char in "\r\n\x00"):
        raise ValueError("api_key 含非法换行字符")
    scan.pop("tiers", None)
    result = dict(config, model=model, model_key=model_key, base_url=base_url,
                  expected_hostname=hostname, credential_env=credential_env, forms=forms, scan=scan)
    return result


def mask(config: dict) -> dict:
    result = dict(config)
    secret = str(result.get("api_key") or "")
    result["api_key"] = ("****" + secret[-4:]) if len(secret) > 4 else ("****" if secret else "")
    return result


def default_config() -> dict:
    return {
        "engine": ENGINE, "scenario_type": SCENARIO_TYPE, "forms": ["dataset"],
        "workloads": {"dataset": {"input_tokens": 8192, "output_tokens": 1024}},
        "model": "", "base_url": "", "api_key": "", "credential_env": "MODEL_GATEWAY_API_KEY",
        "expected_hostname": "",
        "scan": {"start_concurrency": 128, "step": 32, "end_concurrency": 544,
                 "discard_s": 180, "measure_s": 1800, "cooldown_s": 30, "terminal_grace_s": 1800},
        "concurrency_guard": {"total_limit": 1024, "per_key_limit": 544, "key_count": 1},
        "execution": {"slo_stop_policy": "observe_and_continue", "request_timeout_s": 1800.0,
                      "connect_timeout_s": 30.0},
    }


def parse_schedule(description: str, start: int, step: int, end: int) -> dict[str, Any]:
    """把明确的两段中文阶梯转为可审核档位；不调用模型，不猜测没有写出的档位。"""
    text = (description or "").strip()
    if len(text) > 1000:
        raise ValueError("阶梯需求最多 1000 字")
    if not text:
        return {}
    parts = re.split("以后|之后", text, maxsplit=1)
    if len(parts) != 2:
        raise ValueError("请使用“1、2、4、8、16、32、64、128以后步进32”的两段阶梯格式")
    prefix = list(dict.fromkeys(int(value) for value in re.findall(r"\d+", parts[0]) if int(value) > 0))
    tail_step = re.search(r"(?:步进|递增|每步)\s*(\d+)", parts[1])
    if not prefix or prefix != sorted(prefix) or prefix[-1] > 1024 or not tail_step:
        raise ValueError("阶梯需求须含递增档位列，以及后半段明确步进")
    final = re.search(r"(?:直到|最高并发|到)\s*(\d+)", parts[1])
    final_value = int(final[1]) if final else end
    stride = int(tail_step[1])
    if stride <= 0 or final_value <= prefix[-1] or final_value > 1024:
        raise ValueError("阶梯需求结束并发必须大于前半段末档，且不超过1024")
    values = prefix + list(range(prefix[-1] + stride, final_value + 1, stride))
    if values[-1] != final_value:
        raise ValueError("步进不能精确到达结束并发，请修正末档或步进，不静默截断")
    if values[0] != start or values[-1] != end:
        raise ValueError(f"阶梯需求的起止并发必须与上方一致：{start} / {end}")
    return {"tier_mode": "custom", "explicit_tiers": values}


def source_config(config: dict, scenario_identifier: str, run_identifier: str, form: str | None = None) -> dict:
    """单个形态生成独立、无秘密的源框架计划输入。"""
    cfg = normalize(config)
    form = form or cfg["forms"][0]
    if form not in cfg["forms"]:
        raise ValueError("未启用的负载形态不得执行")
    dataset = (cfg.get("workloads") or {}).get("dataset") or {}
    if set(dataset) - {"input_tokens", "output_tokens"}:
        raise ValueError("DATASET 只允许自定义输入与输出 token")
    workload = ({"input_tokens": _integer(dataset, "input_tokens", 1, 1048576),
                 "output_tokens": _integer(dataset, "output_tokens", 1, 131072),
                 "turns": 1, "tool_execution": "none", "cache_state": "warm_candidate"} if form == "dataset" else
                {"output_tokens": 1024, "turns": 5, "tool_execution": "simulated_context_only",
                 "think_time_s": [0.5, 2.0], "system_scale": 6000,
                 "new_tokens_per_turn": 1024, "tool_output_tokens": 1024})
    return {
        "scenario_id": scenario_identifier, "run_id": run_identifier,
        "model_key": cfg["model_key"], "model_id": cfg["model"], "form": form,
        "workload": workload, "scan": dict(cfg["scan"]), "concurrency_guard": dict(cfg["concurrency_guard"]),
        "execution": {**cfg["execution"], "transport_failure_policy": "hold_for_reverify",
                      "fallback_enabled": False, "max_reverify_per_tier": 1,
                      "operator_confirmation": CONFIRMATION},
        "runtime": {"mode": "openai_http", "source": {
            "expected_hostname": cfg["expected_hostname"], "host_role": "dedicated_aliyun_load_generator"}},
        "target": {"base_url": cfg["base_url"], "credential_env": "MODEL_GATEWAY_API_KEY"},
    }


def script_text(scenario: Any) -> str:
    """场景详情显示真实绑定，不是另写一套同名执行器。"""
    document = {
        "engine": ENGINE, "scenario_type": SCENARIO_TYPE,
        "scenario_id": scenario.identifier, "configuration": mask(normalize(scenario.config)),
        "framework_relative_root": "capacity_framework",
        "commands": ["capacity.py validate --config ... --output-root ...",
                     "capacity.py prepare --config ... --output-root ...",
                     "capacity.py run --plan ..."],
        "execution_note": "Only the platform's remote adapter deploys these original sources; no PERF_RESULT_JSON or per-tier controller.",
        "calibration_required": "The original queue requires real server-usage calibration bound to the generated plan before openai_http traffic.",
    }
    return "# capacity_framework 场景描述（原框架执行，不是替代脚本）\n" + "\n".join(
        "# " + line for line in json.dumps(document, ensure_ascii=False, indent=2).splitlines()) + "\n"


def map_report(report: dict, remote_execution: dict) -> dict:
    observations = report.get("observations") or []
    if report.get("schema") != "llm-capacity-report/v1" or not isinstance(observations, list) or not observations:
        raise ValueError("原框架报告缺少有效 observations")
    tiers = []
    total = successful = failed = 0
    for observation in observations:
        metrics = observation.get("metrics") or {}
        count = int(metrics.get("total_requests") or 0)
        success = int(metrics.get("successful_requests") or 0)
        failure = int(metrics.get("failed_requests") or 0)
        if count <= 0 or success < 0 or failure < 0 or success + failure != count:
            raise ValueError("原框架报告请求分母不自洽")
        total += count
        successful += success
        failed += failure
        tiers.append({"concurrency": observation.get("concurrency"), "status": "completed",
                      "metrics": {"total_requests": count, "success": success, "failed": failure,
                                  "error_rate": metrics.get("error_rate_pct"),
                                  "rps": metrics.get("request_throughput_per_s"),
                                  "avg_ms": metrics.get("latency_avg_ms"), "p95_ms": metrics.get("latency_p95_ms"),
                                  "ttft_avg_ms": metrics.get("ttft_avg_ms"), "ttft_p95_ms": metrics.get("ttft_p95_ms"),
                                  "tpot_avg_ms": metrics.get("tpot_avg_ms"),
                                  "total_throughput_tok_s": (float(metrics.get("raw_total_tpm") or 0) / 60),
                                  "raw_total_tpm": metrics.get("raw_total_tpm"),
                                  "request_slo_goodput_total_tpm": metrics.get("request_slo_goodput_total_tpm"),
                                  "complete_task_goodput_per_min": metrics.get("complete_task_goodput_per_min")}})
    return {"engine": ENGINE, "form": report.get("form"), "state_phase": report.get("state_phase"),
            "total_requests": total, "success": successful, "failed": failed,
            "error_rate": round(failed * 100 / total, 2), "capacity_tiers": tiers,
            "capacity_report": {"summary": report.get("summary"), "named_results": report.get("named_results"),
                                "conclusion": report.get("conclusion"), "evidence_mode": report.get("evidence_mode"),
                                "plan_sha256": report.get("plan_sha256"), "limitations": report.get("limitations")},
            "capacity_limit_proven": False, "remote_execution": remote_execution,
            "rps": max((row["metrics"]["rps"] or 0 for row in tiers), default=0)}


def evidence_root(project_identifier: str, scenario_identifier: str, run_identifier: str) -> Path:
    from . import perf_domains, perf_script
    root = perf_domains.workspace_root_for_domain("llm") / project_identifier / scenario_identifier / "results" / run_identifier
    if not root.resolve().is_relative_to(perf_domains.workspace_root_for_domain("llm").resolve()):
        raise ValueError("产能证据越过模型工作区")
    return root


def publish_source_report(run: Any, project_identifier: str, children: list[dict]) -> str | None:
    """原样发布源 HTML；只有同一次框架运行的证据才可作为报告来源。"""
    if len(children) != 1 or not is_capacity(children[0].get("config")):
        return None
    child = children[0]
    metrics = child.get("metrics") or {}
    records = metrics.get("capacity_form_results") or [{"form": metrics.get("form"), "metrics": metrics,
                                                        "status": child.get("status")}]
    from . import perf_report
    target = perf_report.report_file(project_identifier, run.identifier, run.category)
    target.parent.mkdir(parents=True, exist_ok=True)
    sources: list[tuple[str, str, Path]] = []
    for record in records:
        metrics = record.get("metrics") or {}
        if not metrics and record.get("error_message"):
            sources.append((str(record["form"]).upper(), str(record.get("status") or "failed"), None))
            continue
        remote = metrics.get("remote_execution") or {}
        evidence = remote.get("evidence") or {}
        directory = evidence.get("evidence_dir")
        form = record["form"]
        if not directory:
            directory = str(evidence_root(project_identifier, child["scenario_identifier"], f"{run.identifier}-{str(form).upper()}"))
        source = Path(directory) / "results" / child["scenario_identifier"] / f"{run.identifier}-{str(form).upper()}" / "report.html"
        if not source.is_file():
            return None
        prefix = f"{form}" if len(records) > 1 else "report"
        for suffix in ("html", "json", "md"):
            sibling = source.with_name("report.html" if suffix == "html" else f"report.{suffix}")
            if sibling.is_file():
                shutil.copyfile(sibling, target.with_name(f"{prefix}.{suffix}"))
        panel = source.with_name("panel_19.csv")
        panel_name = "panel_19.csv" if len(records) == 1 else f"{prefix}.panel_19.csv"
        if panel.is_file():
            shutil.copyfile(panel, target.with_name(panel_name))
        sources.append((str(form).upper(), str(record.get("status") or "completed"), target.with_name(f"{prefix}.html")))
    if len(records) > 1:
        import html
        body = "".join(f"<tr><td>{html.escape(form)}</td><td>{html.escape(status)}</td>" + (
            f"<td><a href='{html.escape(path.name)}'>打开原独立报告</a></td>" if path else "<td>未生成；保留原异常现场</td>") + "</tr>"
                       for form, status, path in sources)
        document = ("<!doctype html><html lang='zh-CN'><meta charset='utf-8'><title>产能扫描分形态报告</title>"
                    "<body style='font-family:system-ui;max-width:1100px;margin:30px auto'><h1>产能扫描分形态报告</h1>"
                    "<p>各形态使用独立自治计划、原始 SQLite 和报告；不能混合声称已证明产能极限。</p>"
                    f"<table border='1' cellpadding='9'><thead><tr><th>负载形态</th><th>状态</th><th>原报告</th></tr></thead><tbody>{body}</tbody></table></body></html>")
        target.write_text(document, encoding="utf-8")
        # The multi-form index is a catalogue of original reports, not a new
        # aggregate measurement. Publish the same catalogue under the standard
        # report.html name so the report endpoint can serve it directly.
        target.with_name("report.html").write_text(document, encoding="utf-8")
    elif not target.exists() or target.read_bytes() != sources[0][2].read_bytes():
        target.write_bytes(sources[0][2].read_bytes())
    return target.relative_to(target.parents[2]).as_posix()


__all__ = ["ENGINE", "SCENARIO_TYPE", "default_config", "evidence_root", "is_capacity", "map_report", "mask", "normalize", "publish_source_report", "script_text", "source_config"]
