"""Bounded Schemathesis adapter: filter a confirmed spec, never an implicit full scan."""

import copy
import json
import math
import re
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from deeptutor.testlab_backend.config.settings import settings
from deeptutor.testlab_backend.schemas.api_contract import ContractExplorationRequest
from deeptutor.testlab_backend.services.subprocess_utils import (
    ToolExecutionError,
    command_setting,
    container_command,
    container_path,
    redact_secrets,
    run_tool,
)

SAFE_METHODS = {"get", "head", "options"}


def validate_local_references(value: Any) -> None:
    """Refuse unexpected network fetches or file reads through OpenAPI references."""
    if isinstance(value, dict):
        reference = value.get("$ref")
        if reference is not None and (not isinstance(reference, str) or not reference.startswith("#/")):
            raise ValueError("规格含外部 $ref，受控探索禁止联网或读取本地任意文件")
        for child in value.values():
            validate_local_references(child)
    elif isinstance(value, list):
        for child in value:
            validate_local_references(child)


def filtered_spec(spec: dict[str, Any], operations: list[str], base_url: str) -> dict[str, Any]:
    requested = {f"{operation.split(None, 1)[0].upper()} {operation.split(None, 1)[1]}"
                 for operation in operations if len(operation.split(None, 1)) == 2}
    result = copy.deepcopy(spec)
    result["servers"] = [{"url": base_url}]
    result["host"] = ""
    result["basePath"] = "/"
    result["schemes"] = []
    new_paths: dict[str, Any] = {}
    for path, item in spec.get("paths", {}).items():
        if not isinstance(item, dict):
            continue
        safe = {method: operation for method, operation in item.items()
                if method.lower() in SAFE_METHODS and f"{method.upper()} {path}" in requested}
        if safe:
            new_paths[path] = {**safe, "parameters": item.get("parameters", [])}
    selected_operations = {method for method in requested if method in {
        f"{key.upper()} {path}" for path, item in new_paths.items() for key in item if key.lower() in SAFE_METHODS
    }}
    if selected_operations != requested:
        raise ValueError("白名单中有操作不在所选规格内或不是安全只读方法")
    result["paths"] = new_paths
    validate_local_references(result)
    return result


def validate_policy(request: ContractExplorationRequest) -> None:
    if request.max_examples > settings.contract_exploration_max_examples:
        raise ValueError("样例数超过服务端上限")
    if request.rate_per_minute > settings.contract_exploration_max_rate_per_minute:
        raise ValueError("速率超过服务端上限")


def junit_summary(path: Path) -> dict[str, int]:
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError) as exc:
        raise ToolExecutionError("Schemathesis 未生成可解析的 JUnit 证据") from exc
    if root.tag not in {"testsuite", "testsuites"}:
        raise ToolExecutionError("JUnit 报告根节点不符合预期")
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    summary = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    for suite in suites:
        for key in summary:
            try:
                summary[key] += max(0, int(suite.attrib.get(key, 0)))
            except ValueError as exc:
                raise ToolExecutionError("JUnit 统计包含非数字值") from exc
    return summary


def authorized_headers(content: str) -> dict[str, str]:
    """Resolve a user-selected JSON/table dataset into test request headers."""
    try:
        payload = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ValueError("认证数据集必须是 JSON；只接受 headers 或首行 headers") from exc
    if isinstance(payload, list):
        if not payload or not isinstance(payload[0], dict):
            raise ValueError("认证表格至少包含一行对象")
        payload = payload[0]
    if not isinstance(payload, dict):
        raise ValueError("认证数据集必须是对象或对象数组")
    headers = payload.get("headers")
    if not isinstance(headers, dict) or not headers:
        raise ValueError("认证数据集必须在 headers 字段显式提供测试凭证")
    if any(not isinstance(key, str) or not isinstance(value, str) for key, value in headers.items()):
        raise ValueError("认证头的键和值必须是字符串，不支持 login/username 自动换取")
    if any("\r" in key or "\n" in key or "\r" in value or "\n" in value for key, value in headers.items()):
        raise ValueError("认证头包含换行符")
    return headers


async def run_exploration(request: ContractExplorationRequest, spec: dict[str, Any],
                          *, headers: dict[str, str], command: list[str] | None = None) -> dict[str, Any]:
    """Execute only after a route loads the caller-selected dataset credentials."""
    validate_policy(request)
    with tempfile.TemporaryDirectory(prefix="testlab-exploration-") as raw_dir:
        directory = Path(raw_dir)
        selected = filtered_spec(spec, request.operations, request.base_url)
        (directory / "openapi.json").write_text(json.dumps(selected, ensure_ascii=False), encoding="utf-8")
        route_headers = authorized_headers(json.dumps({"headers": headers}))
        command = command or command_setting("schemathesis_command")
        if not command:
            raise ToolExecutionError("Schemathesis 未安装或未配置固定版本命令；本轮不会发起请求")
        prefix = container_command(command, directory)
        if prefix[0].lower().startswith("docker") and request.base_url.startswith("http://127.0.0.1"):
            raise ToolExecutionError("Docker 探索目标不能使用 127.0.0.1，它会指向容器自身；请明确使用已授权宿主机名")
        report_dir = directory / "reports"
        report_dir.mkdir()
        docker_mode = prefix[0].lower().startswith("docker")

        def explicit_report_path(path: Path) -> str:
            return container_path(path, directory) if docker_mode else str(path.resolve())
        config = '[output.sanitization]\nenabled=true\n[generation]\ndatabase="none"\n[headers]\n' + "".join(
            f"{json.dumps(name)} = {json.dumps(value)}\n" for name, value in route_headers.items()
        )
        config_path = directory / "schemathesis.toml"
        config_path.write_text(config, encoding="utf-8")
        # 4.18.2 has no --config-file: current directory schemathesis.toml is
        # the supported config discovery mechanism.
        args = [*prefix, "--no-color",
                "run", "openapi.json" if prefix[0].lower().startswith("docker") else str(directory / "openapi.json"),
                "--url", request.base_url, "--workers", "1", "--phases", "examples,fuzzing",
                "--checks", "not_a_server_error,status_code_conformance,response_schema_conformance",
                "--max-examples", str(request.max_examples),
                "--rate-limit", f"{request.rate_per_minute}/m",
                "--max-failures", str(max(1, len(request.operations))),
                "--max-redirects", "0", "--request-retries", "0", "--request-timeout", "5",
                "--output-sanitize", "true", "--output-truncate", "true",
                "--report", "junit,ndjson",
                "--report-dir", str(report_dir.resolve()) if not prefix[0].lower().startswith("docker") else "/work/reports",
                "--report-junit-path", explicit_report_path(report_dir / "junit.xml"),
                "--report-ndjson-path", explicit_report_path(report_dir / "events.ndjson")]
        if request.seed is not None:
            args.extend(["--seed", str(request.seed)])
        # The TOML file is short-lived and mounted at /work; no -H argv leaks.
        # Docker gets /work as cwd; relative schema/report paths guarantee the
        # same config discovery as the native invocation. Report verification
        # runs in both modes after the tool has actually executed.
        result = await run_tool(args, directory, settings.schemathesis_timeout_seconds,
                                secrets=list(route_headers.values()))
        config_path.unlink(missing_ok=True)
        report_candidates = list(report_dir.glob("junit*.xml"))
        raw_candidates = [*report_dir.glob("ndjson*.ndjson"), *report_dir.glob("ndjson*.jsonl"),
                          *report_dir.glob("events*.ndjson"), *report_dir.glob("events*.jsonl")]
        if len(report_candidates) != 1 or len(raw_candidates) != 1:
            generated = sorted(path.name for path in report_dir.iterdir())
            raise ToolExecutionError(
                "Schemathesis 没有生成唯一的 JUnit/NDJSON 证据："
                f"{generated}；{result.stderr[-1200:]}"
            )
        report_path, raw_report_path = report_candidates[0], raw_candidates[0]
        summary = junit_summary(report_path)
        if raw_report_path.stat().st_size > 2_000_000:
            raise ToolExecutionError("Schemathesis 原始报告超过保存预算")
        try:
            events = [json.loads(line) for line in raw_report_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        except (OSError, json.JSONDecodeError) as exc:
            raise ToolExecutionError("Schemathesis 原始 NDJSON 报告解析失败") from exc
        failed_scenarios = [
            event["ScenarioFinished"] for event in events
            if isinstance(event, dict)
            and isinstance(event.get("ScenarioFinished"), dict)
            and event["ScenarioFinished"].get("status") == "failure"
        ]
        has_findings = (
            summary["failures"] > 0 or summary["errors"] > 0 or bool(failed_scenarios)
        )
        executed_scenarios = [
            event for event in events
            if isinstance(event, dict)
            and isinstance(event.get("ScenarioFinished"), dict)
            and event["ScenarioFinished"].get("status") in {"success", "failure"}
        ]
        has_execution_evidence = (
            summary["tests"] > summary["skipped"]
            and bool(executed_scenarios)
        )
        # Schemathesis uses exit 1 for ordinary test failures. A nonzero exit
        # alone must not hide valid JUnit failure evidence, but unusually high
        # exit codes still indicate an engine failure even with partial output.
        if result.returncode not in {0, 1}:
            run_status, verdict = "error", "engine_error"
        elif has_findings:
            run_status, verdict = "findings", "exploration_findings"
        elif not has_execution_evidence:
            run_status, verdict = "error", "no_execution_evidence"
        else:
            run_status, verdict = "completed", "no_findings"
        return {
            "tool": "schemathesis", "tool_version": next((part for part in prefix if "schemathesis" in part), "unknown"),
            "status": run_status,
            "verdict": verdict,
            "summary": summary, "seed": request.seed, "operations": request.operations,
            "exit_code": result.returncode, "network": {"redirects": 0, "retries": 0, "external_refs": "disabled"},
            "budget": {"examples_per_operation": request.max_examples, "rate_per_minute": request.rate_per_minute,
                       "strict_global_request_budget": False,
                       "note": "样例、检查、相位和失败缩减可能产生额外请求；不能按样例×操作声称严格总量"},
            "junit_summary": summary,
            "events": redact_secrets(sanitized_ndjson(events, has_findings), list(route_headers.values())),
            "stderr": redact_secrets(result.stderr[-2000:], list(route_headers.values())),
            "authorization_dataset": request.auth_dataset_id,
            "raw_responses_persisted": False,
            "note": "发现需人工分类后固化回归；无发现不等于业务正确性通过。",
        }


def sanitized_ndjson(events: list[Any], has_findings: bool, *, limit: int = 80) -> list[dict[str, Any]]:
    """Project pinned 4.18.2 event keys onto a small, non-reversible evidence schema.

    In particular, recorder cases/interactions and Initialize.command are never
    copied. A denylist alone would silently retain future fields or raw bodies.
    """
    def text(value: Any, maximum: int = 300) -> str | None:
        return value[:maximum] if isinstance(value, str) else None

    def compact(items: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in items.items() if value is not None}

    kept: list[dict[str, Any]] = []
    omitted = 0
    for event in events:
        if not isinstance(event, dict) or len(event) != 1:
            omitted += 1
            continue
        name, value = next(iter(event.items()))
        if not isinstance(value, dict):
            omitted += 1
            continue
        if name == "Initialize":
            kept.append({"event": name, "schemathesis_version": text(value.get("schemathesis_version"), 40),
                         "seed": value.get("seed") if isinstance(value.get("seed"), int) else None})
        elif name == "ScenarioFinished":
            recorder = value.get("recorder")
            recorder = recorder if isinstance(recorder, dict) else {}
            failures, check_count = [], 0
            for nodes in recorder.get("checks", {}).values() if isinstance(recorder.get("checks"), dict) else []:
                if not isinstance(nodes, list):
                    continue
                for node in nodes:
                    if not isinstance(node, dict):
                        continue
                    check_count += 1
                    if node.get("status") != "failure":
                        continue
                    info = node.get("failure_info")
                    failure = info.get("failure") if isinstance(info, dict) else None
                    failure = failure if isinstance(failure, dict) else {}
                    failures.append(compact({
                        "check": text(node.get("name"), 100),
                        "title": text(failure.get("title")),
                        "status_code": failure.get("status_code")
                        if isinstance(failure.get("status_code"), int) else None,
                    }))
            kept.append(compact({
                "event": name, "status": text(value.get("status"), 40),
                "label": text(recorder.get("label") or value.get("label")),
                "phase": text(value.get("phase"), 40),
                "is_final": value.get("is_final") if isinstance(value.get("is_final"), bool) else None,
                "elapsed_time": value.get("elapsed_time") if isinstance(value.get("elapsed_time"), (int, float)) else None,
                "counts": {
                    "cases": len(recorder["cases"]) if isinstance(recorder.get("cases"), dict) else 0,
                    "checks": check_count,
                    "interactions": len(recorder["interactions"]) if isinstance(recorder.get("interactions"), dict) else 0,
                },
                "failures": failures[:20], "failure_details_truncated": len(failures) > 20,
            }))
        elif name in {"PhaseFinished", "SuiteFinished"}:
            kept.append(compact({"event": name, "phase": text(value.get("phase"), 40),
                                 "status": text(value.get("status"), 40)}))
        elif name == "EngineFinished":
            kept.append(compact({"event": name, "stop_reason": text(value.get("stop_reason"), 60),
                                 "running_time": value.get("running_time")
                                 if isinstance(value.get("running_time"), (int, float)) else None}))
        elif name == "FatalError" and isinstance(value.get("exception"), dict):
            kept.append({"event": name, "exception_type": text(value["exception"].get("type"), 120)})
        elif name == "NonFatalError":
            error = value.get("value")
            kept.append(compact({"event": name, "phase": text(value.get("phase"), 40),
                                 "label": text(value.get("label")),
                                 "exception_type": text(error.get("type"), 120) if isinstance(error, dict) else None}))
        elif name == "Interrupted":
            kept.append({"event": name, "phase": text(value.get("phase"), 40)})
        else:
            omitted += 1
        # A failed scenario stays even when many early events are present.
        if len(kept) >= limit and not (has_findings and kept[-1].get("status") == "failure"):
            kept.pop(0)
    if omitted:
        kept.append({"event": "EvidenceWindow", "unsupported_events_omitted": omitted})
    return kept[-limit:]


def persist_exploration_report(directory: Path, run_id: str, report: dict[str, Any]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{run_id}.json"
    temporary = directory / f".{run_id}.pending"
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)
    return path
