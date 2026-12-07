"""Run WSF-1043 once through the real web_agent and audit persisted evidence.

The graph is the only execution driver. This script never invokes pytest,
modifies the probe script, writes test status or edits business accounts.
"""
from __future__ import annotations

import argparse
import asyncio
from http.client import HTTPResponse
from http.cookiejar import CookieJar
from urllib.error import HTTPError
import json
from pathlib import Path
import re
import base64
import hashlib
import sys
import time
import xml.etree.ElementTree as ET
from typing import Any
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, Request, build_opener
from urllib.parse import urlsplit

import zstandard
from sqlalchemy import select

from deeptutor.testlab_backend.services.allure_report import run_results_dir

# Every audit is anchored to the suite result of the same graph invocation.
# Never reuse an historical WebTestRun when a parser or graph call fails.

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.web_test import WebTest, WebTestRun
from deeptutor.testlab_backend.services.allure_report import resolve_report_file
from deeptutor.testlab_backend.services.web_case_runner import _CASE_DETAIL_MSG_LIMIT, _parse_junit_cases
from scripts.verify_2026_today_fix import dsh_session_tools, latest_dsh_message

WEB_TEST_ID = "ed5fc36b-ea3e-4cff-9ddf-10f614016d0f"
SUB_FUNCTION_ID = "23794029-196f-416e-aedc-73d17f5d5297"
EXPECTED_SUITE = "WT-20261113-6B61"
EXPECTED_BASE_URL = "http://10.99.135.249:50020"
EXPECTED = {
    "mcp__testlab_biz__find_web_test",
    "mcp__testlab_biz__run_webtest_suite",
}
SCRIPT_AUDIT_TOOLS = EXPECTED | {
    "mcp__testlab_biz__get_artifact_content",
    "mcp__testlab_biz__save_web_test_script",
}
DEFAULT_OUTPUT = REPO / "data" / "wsf1043_formal_acceptance.json"
LOGIN_WEB_TEST_ID = "776c3804-be50-434b-bd24-4c07e5cc84a7"
LOGIN_SUB_FUNCTION_ID = "9d246005-3308-455f-a1af-f37a20808780"
LOGIN_SUITE = "WT-20261026-FAC3"


def _parse_junit(path: Path) -> dict[str, int]:
    return _parse_junit_bytes(path.read_bytes())


def _parse_junit_bytes(body: bytes) -> dict[str, int]:
    suite = ET.fromstring(body)
    if suite.tag != "testsuite":
        suite = suite.find("testsuite")
    if suite is None:
        raise ValueError("JUnit 缺少 testsuite")
    return {
        "total": int(suite.get("tests", 0)),
        "failures": int(suite.get("failures", 0)),
        "errors": int(suite.get("errors", 0)),
        "skipped": int(suite.get("skipped", 0)),
    }


_SECRET_TEXT = re.compile(
    r"(?i)([\"']?(?:password|passwd|secret|token|authorization|密码|口令|密钥)[\"']?\s*(?:[:=＝：]|是\s*)\s*)"
    r"(?:\[[^\]\n]{0,200}\]|\{[^\}\n]{0,200}\}|\"[^\"\n]*\"|'[^'\n]*'|[^\s,;&，；。]+)"
)


def _redacted_text(value: Any) -> str | None:
    """Strip credential-shaped scalar fields, not useful assertion details."""
    if not isinstance(value, str):
        return None
    return _SECRET_TEXT.sub(r'\g<1>[REDACTED]', value)[:20000]


def _parse_junit_cases_safe(path: Path | None) -> list[dict[str, Any]]:
    if path is None or not path.is_file():
        return []
    try:
        cases = _parse_junit_cases(path)
    except (ET.ParseError, OSError, ValueError):
        return []
    failed = [case for case in cases if case.get("status") != "passed"]
    _redact_account_arguments(failed)
    for case in failed:
        for key in ("name", "message", "trace"):
            value = _redacted_text(case.get(key)) or ""
            limit = 500 if key == "name" else _CASE_DETAIL_MSG_LIMIT
            case[key] = (value[-limit:] if key == "trace" else value[:limit]) or None
    return failed


def _session_events(session_id: str, runtime: Path) -> tuple[list[dict], dict]:
    """Retain the two real business calls; do not infer success from model prose."""
    catalog = dsh_session_tools(session_id, runtime)
    directory = REPO / catalog["directory"]
    calls: dict[str, dict] = {}
    responses: dict[str, dict] = {}
    counts: dict[str, int] = {}
    for path in sorted(directory.glob("session*.jsonl*"), key=lambda p: p.stat().st_mtime):
        if path.name.endswith(".zstd"):
            raw = zstandard.ZstdDecompressor().stream_reader(path.open("rb")).read()
        else:
            raw = path.read_bytes()
        for line in raw.decode("utf-8").splitlines():
            event = json.loads(line)
            data = event.get("data") or {}
            source = {
                "type": event.get("type"),
                "seq": event.get("seq"),
                "time": event.get("time"),
                "source_event_seqs": event.get("sourceEventSeqs"),
            }
            if event.get("type") == "tool/call":
                name = data.get("name", "")
                counts[name] = counts.get(name, 0) + 1
                if name in SCRIPT_AUDIT_TOOLS:
                    calls[data["callId"]] = {
                        "name": name,
                        "arguments": json.loads(data.get("arguments") or "{}"),
                        "source_event": {**source, "data": data},
                    }
            elif event.get("type") == "tool/result":
                message = data.get("message") or {}
                call_id = message.get("toolCallId")
                if call_id in calls:
                    responses[call_id] = {
                        "is_error": message.get("isError"),
                        "message": message,
                        "result_source_event": source,
                    }
    result = []
    for call_id, call in calls.items():
        message = responses.get(call_id) or {}
        content = (message.get("message") or {}).get("content") or []
        text = "\n".join(
            part.get("text", "") for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        )
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = None
        business_result = parsed.get("result") if isinstance(parsed, dict) else None
        if isinstance(business_result, dict):
            _redact_account_arguments(business_result)
        if isinstance(parsed, dict):
            _redact_account_arguments(parsed)
        # Scripts can contain credentials. Keep only hash/count provenance;
        # the full source remains available through the authorized artifact API.
        if call["name"].endswith("save_web_test_script"):
            content = call["arguments"].pop("script_content", None)
            call["arguments"]["script_sha256"] = (
                hashlib.sha256(content.encode("utf-8")).hexdigest()
                if isinstance(content, str) else None
            )
            call["arguments"]["script_bytes"] = (
                len(content.encode("utf-8")) if isinstance(content, str) else None
            )
            if isinstance(business_result, dict):
                business_result.pop("script_content", None)
        if call["name"].endswith("get_artifact_content") and isinstance(business_result, dict):
            business_result.pop("content", None)
        result.append({
            "name": call["name"],
            "arguments": call["arguments"],
            "source_event": {key: value for key, value in call["source_event"].items() if key != "data"},
            "is_error": message.get("is_error"),
            "result_source_event": message.get("result_source_event"),
            "business_result": business_result if isinstance(business_result, dict) else None,
        })
    return result, {"catalog": {key: value for key, value in catalog.items() if key in {"session_id", "directory"}}, "all_tool_call_counts": counts}


def _redact_account_arguments(value: Any) -> None:
    """Keep test failure attribution without copying raw credential values."""
    if isinstance(value, dict):
        for key, nested in value.items():
            if key in {"password", "passwd", "secret", "密码", "口令", "密钥"} and isinstance(nested, str):
                value[key] = "[REDACTED]"
            else:
                _redact_account_arguments(nested)
    elif isinstance(value, list):
        for nested in value:
            _redact_account_arguments(nested)


def _save(path: Path, report: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


def _sanitized_http_evidence(value: Any, depth: int = 0):
    """Extract HTTP diagnostic records only; never emit secrets or whole arguments."""
    found = []
    if depth > 6:
        return found
    if isinstance(value, dict):
        method = value.get("method") or value.get("http_method")
        url = value.get("url") or value.get("request_url")
        code = value.get("status_code") or value.get("status")
        if isinstance(method, str) and isinstance(url, str) and isinstance(code, int):
            parsed = urlsplit(url)
            safe_url = parsed._replace(query="", fragment="").geturl()
            found.append({
                "method": method.upper(),
                "url": safe_url,
                "status": code,
                "response": {
                    key: nested
                    for key, nested in (value.get("response") or {}).items()
                    if key in {"code", "message", "msg", "detail", "error"}
                    and isinstance(nested, (str, int, float, bool))
                } if isinstance(value.get("response"), dict) else None,
            })
        for nested in value.values():
            found.extend(_sanitized_http_evidence(nested, depth + 1))
    elif isinstance(value, list):
        for nested in value[:100]:
            found.extend(_sanitized_http_evidence(nested, depth + 1))
    return found


_SAVE_EVIDENCE_NAME = "保存接口（脱敏）"
_STATUS_EVIDENCE_NAMES = frozenset({
    "启用后登录提示", "清理异常(需人工恢复账号为启用)", "启用确认弹窗正文",
})
_EVIDENCE_NAMES = _STATUS_EVIDENCE_NAMES | {_SAVE_EVIDENCE_NAME}


def _probe_evidence(run_identifier: str) -> dict[str, Any]:
    """Read this run's own textual Allure evidence, without altering state.

    Do not parse or emit the whole failure DOM: form values can include a
    credential, and the DOM is not a substitute for the sanitized HTTP record.
    """
    directory = run_results_dir("PR-1", run_identifier, kind="webtest")
    evidence: dict[str, Any] = {
        "status": "not_observed", "attachments": [],
        "save_requests": [], "failure_dom_present": [],
        "denied_attachment_names": [],
    }
    if not directory.is_dir():
        return evidence
    for path in sorted(directory.glob("*-result.json")):
        try:
            result = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        for attachment in _allure_attachments(result):
            name = attachment.get("name")
            if not isinstance(name, str) or not isinstance(attachment.get("source"), str):
                continue
            case = str(result.get("name", ""))[:500]
            if name.startswith("失败现场DOM("):
                evidence["failure_dom_present"].append(case)
                continue
            is_save = name.startswith(_SAVE_EVIDENCE_NAME)
            if name not in _EVIDENCE_NAMES and not is_save and name.endswith("-attachment.json"):
                evidence["denied_attachment_names"].append(name)
                continue
            if name not in _EVIDENCE_NAMES and not is_save:
                continue
            source = Path(attachment["source"])
            if source.name != attachment["source"] or source.suffix == "":
                evidence["denied_attachment_names"].append(name)
                continue
            content_path = directory / source.name
            try:
                text = content_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = "<附件读取失败>"
            if name in _STATUS_EVIDENCE_NAMES:
                evidence["attachments"].append({
                    "case": case, "name": name,
                    "text": _redacted_text(text) or "",
                })
            elif is_save:
                # applyToResult JSON is not necessarily produced by our helper.
                # Only retain this explicitly named, sanitized HTTP contract.
                try:
                    raw = json.loads(text)
                    diagnostics = _sanitized_http_evidence(raw)
                except (json.JSONDecodeError, UnicodeError, ValueError):
                    diagnostics = []
                evidence["save_requests"].append({"case": case, "requests": diagnostics})
                evidence["attachments"].append({
                    "case": case, "name": name,
                    "text": _redacted_text(json.dumps(diagnostics, ensure_ascii=False)) or "",
                })
            _redact_account_arguments(attachment)
    if evidence["attachments"] or evidence["failure_dom_present"]:
        evidence["status"] = "requires_agent_interpretation"
    return evidence


def _allure_attachments(value: Any):
    if isinstance(value, dict):
        if isinstance(value.get("name"), str) and isinstance(value.get("source"), str):
            yield value
        for nested in value.values():
            yield from _allure_attachments(nested)
    elif isinstance(value, list):
        for nested in value:
            yield from _allure_attachments(nested)


def _safe_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


async def _read_run(run_identifier: str | None) -> dict | None:
    if not run_identifier:
        return None
    async with async_session_factory() as db:
        run = (await db.execute(
            select(WebTestRun).where(WebTestRun.identifier == run_identifier)
        )).scalar_one_or_none()
        if run is None:
            return None
        config = run.execution_config or {}
        expected_junit = f"allure-reports/PR-1/{run.identifier}/junit.xml"
        junit_relative = config.get("junit_path")
        # Match the download endpoint's canonical-path policy, never trust an
        # arbitrary persisted path in an evidence reader.
        if junit_relative != expected_junit:
            junit_relative = None
        junit = REPO / "backend" / "workspace" / "webtest" / junit_relative if junit_relative else None
        report_file = resolve_report_file(run.report_path, "webtest") if run.report_path else None
        junit_evidence: dict[str, Any] = {
            "exists": bool(junit and junit.is_file()),
            "bytes": junit.stat().st_size if junit and junit.is_file() else 0,
        }
        if junit and junit.is_file():
            try:
                stats = _parse_junit(junit)
                junit_evidence.update({
                    "parsed": True,
                    "tests": stats["total"],
                    "failures": stats["failures"],
                    "errors": stats["errors"],
                    "skipped": stats["skipped"],
                })
            except (ET.ParseError, ValueError) as exc:
                junit_evidence.update({"parsed": False, "error": type(exc).__name__})
        cases = []
        for case in config.get("cases") or []:
            # Assertions may include account lists; redact known credential keys
            # without discarding the failure evidence itself.
            item = {
                key: case.get(key)
                for key in ("name", "classname", "status", "duration_ms", "message", "trace")
                if case.get(key) is not None
            }
            _redact_account_arguments(item)
            cases.append(item)
        return {
            "id": str(run.id),
            "identifier": run.identifier,
            "created_at": run.created_at.isoformat() if run.created_at else None,
            "web_test_id": str(run.web_test_id) if run.web_test_id else None,
            "status": run.status,
            "base_url": config.get("base_url"),
            "failure_category": config.get("failure_category"),
            "screenshots_path": run.screenshots_path,
            "headless": config.get("headless"),
            "timeout": config.get("timeout"),
            "total": run.total_tests,
            "passed": run.passed_tests,
            "failed": run.failed_tests,
            "skipped": run.skipped_tests,
            "duration_ms": run.duration_ms,
            "report_path": run.report_path,
            "report_file_exists": report_file.is_file() if report_file else False,
            "junit_path": junit_relative,
            "junit_file_exists": junit.is_file() if junit else False,
            "junit_bytes": junit.stat().st_size if junit and junit.is_file() else 0,
            "junit_evidence": junit_evidence,
            "cases": cases,
            "failed_cases": [
                {key: case.get(key) for key in ("name", "classname", "status", "duration_ms", "message", "trace")}
                        for case in _parse_junit_cases_safe(junit)
                if case.get("status") == "failed"
            ] if junit and junit.is_file() else [],
            "error_message": _redacted_text(run.error_message),
            "http_diagnostics": _sanitized_http_evidence(run.error_message),
            "probe_evidence": _probe_evidence(run.identifier),
        }


class _SameOriginRedirect(HTTPRedirectHandler):
    """Only retain the browser's own credentials for its original origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).netloc != urlsplit(req.full_url).netloc:
            raise RuntimeError("报告请求发生了跨源重定向，已停止以避免转发凭据")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _http_get(opener, url, *, headers: dict | None = None):
    try:
        request = url if hasattr(url, "full_url") else Request(url, headers=headers or {})
        response: HTTPResponse = opener.open(request, timeout=45)
        with response:
            return {
                "status": response.status,
                "final_url": urlsplit(response.url)._replace(query="", fragment="").geturl(),
                "content_type": response.headers.get("content-type"),
                "content_disposition": response.headers.get("content-disposition"),
                "body": response.read(25_000_000),
            }
    except Exception as exc:
        result = {"error": f"{type(exc).__name__}: {exc}"}
        if isinstance(exc, HTTPError):
            result.update({
                "status": exc.code,
                "final_url": urlsplit(exc.url)._replace(query="", fragment="").geturl(),
            })
            try:
                result["body"] = exc.read(5000)
            except OSError:
                result["body"] = b""
        return result


def _public_response(response: dict) -> dict:
    return {
        key: (value[:5000].decode("utf-8", errors="replace") if key == "body" else value)
        for key, value in response.items()
    }


def _http_report_access(
    web_run: dict | None,
    base: str = "http://127.0.0.1:3782",
    *,
    transport=None,
) -> dict:
    """Read the same-origin routes used by the real report page.

    A 404 on the new JUnit route is retained as evidence of the currently loaded
    backend, not converted into a missing pytest artifact.
    """
    if not web_run or not web_run.get("id"):
        return {"checked": False, "reason": "尚无本次 WebTestRun id"}
    target = urlsplit(base)
    if target.scheme != "http" or target.netloc not in {"127.0.0.1:3782", "localhost:3782"}:
        raise ValueError("正式报告 HTTP 复核只允许本机前端同源入口")
    origin = f"{target.scheme}://{target.netloc}"
    opener = transport or build_opener(HTTPCookieProcessor(CookieJar()), _SameOriginRedirect())
    root = f"{origin}/api/v2/projects/PR-1/reports/runs/{web_run['id']}"
    result: dict[str, Any] = {"checked": True, "origin": origin}
    for kind, suffix in (("detail", ""), ("junit", "/junit"), ("allure", "/allure?download=true")):
        response = _http_get(opener, root + suffix)
        item = _public_response(response)
        body = response.get("body") or b""
        if response.get("status") == 200:
            if kind == "junit":
                item["bytes"] = len(body)
                try:
                    item["parsed"] = _parse_junit_bytes(body)
                except (ET.ParseError, ValueError) as exc:
                    item["parsed"] = False
                    item["parse_error"] = type(exc).__name__
            elif kind == "detail":
                detail = json.loads(body)
                item["has_junit"] = detail.get("has_junit")
                item["status_detail"] = detail.get("status")
            else:
                item["bytes"] = len(body)
                item["html"] = b"<html" in body.lower() or b"<!doctype html" in body.lower()
        result[kind] = item
    return result


def _healing_probe(source: dict) -> str:
    """Use this run's redacted failures; no full DOM or credential data."""
    failures = [
        {"name": case.get("name"), "message": case.get("message")}
        for case in (source.get("web_run") or {}).get("cases", [])
        if case.get("status") != "passed"
    ]
    return (
        "继续已授权的 PR-1 超级管理员-用户管理套件修复，必须按现有 healer 流程先诊断再修改，"
        "本轮整个会话最多一次实际修复与一次全量复跑，禁止 RAG、shell、直接 pytest 与文件编辑。\n"
        f"固定目标：sub_function_id={SUB_FUNCTION_ID}，web_test_id={WEB_TEST_ID}，"
        f"base_url={EXPECTED_BASE_URL}，headless=true，timeout=1800。上一次运行标识={((source.get('web_run') or {}).get('identifier'))}。\n"
        "以下是上一次真实失败的脱敏摘要（不是本轮通过证明）：\n"
        + json.dumps(failures, ensure_ascii=False)
        + "\n先 get_web_sub_function_artifacts 获得脚本附件，再 get_artifact_content 读取当前完整内容和 content_version。"
          "如需用真实会话核对现状，可使用已绑定的浏览器工具；绝不启动、停止或接管用户日常 Chrome。"
          "先辨别提交按钮未触发、页面校验/权限拒绝、弹窗关闭等待过短或列表异步刷新："
          "尊重保存/编辑业务被拒绝的产品事实时不得放宽成功断言、硬试账号或伪造结果。"
          "可用本套件稳定的独立企业用户探针复现保存行为，但不要请求新账号或输出敏感数据。"
          "如果证据支持是脚本交互或等待问题，保留原7用例及业务断言，只做最小修复；"
          "修改已有脚本必须 save_web_test_script(expected_version=读到的content_version)，"
          "若 conflict 必须重读合并，绝不旧稿覆盖。保存成功后 run_webtest_suite 复跑一次；"
          "如果是业务 Bug、权限拒绝或没有足够证据安全修改，则不保存不复跑，输出证据与人工介入点。"
          "最终分别报告诊断、保存版本和本次新运行结果，不得引用旧运行冒充新结果。"
    )


def _healing_checks(
    report: dict, events: list[dict], all_tool_call_counts: dict,
) -> tuple[dict[str, bool], str]:
    """Audit write protocol separately from whether the business suite passed.

    A diagnostic session may legitimately make no change. It must not invent a
    suite run merely to satisfy a final-run check. Conversely, any actual save
    requires a versioned read, a matching reread, and exactly one JUnit run.
    """
    save_events = [e for e in events if e.get("name", "").endswith("save_web_test_script")]
    read_events = [e for e in events if e.get("name", "").endswith("get_artifact_content")]
    suite_events = [e for e in events if e.get("name", "").endswith("run_webtest_suite")]
    reads = [
        e for e in read_events
        if isinstance(e.get("business_result"), dict)
        and e["business_result"].get("success") is True
    ]
    successful_saves = [
        e for e in save_events
        if isinstance(e.get("business_result"), dict)
        and e["business_result"].get("success") is True
    ]
    report["script_read_events"] = [
        {"attachment_id": e.get("business_result", {}).get("attachment_id"),
         "content_version": e.get("business_result", {}).get("content_version")}
        for e in reads
    ]
    report["script_save_events"] = save_events
    checks: dict[str, bool] = {
        "business_results_non_error": bool(reads) and all(
            e.get("is_error") is False for e in events
            if e.get("name", "").startswith("mcp__testlab_biz__")
        ),
        "no_forbidden_host_tools": not any(
            name in {"bash", "pwsh", "fs", "edit_file", "execute"}
            or name.startswith("mcp__testlab_platform__edit")
            for name in all_tool_call_counts
        ),
    }
    if not successful_saves:
        if not save_events:
            # No-save/no-rerun is a bounded diagnostic outcome, not a passing suite.
            checks["no_save_without_final_run"] = len(suite_events) == 0
            return checks, "no_change_evidence_insufficient"
        outcome = "healing_incomplete"
        if not suite_events and all(
            e.get("is_error") is False
            and isinstance(e.get("business_result"), dict)
            and e["business_result"].get("success") is False
            for e in save_events
        ):
            # A rejected write is not a successful save. Confirm that the
            # current version is explicitly reread afterward before stopping.
            versions_after_rejection = [
                r["business_result"].get("content_version") for r in reads
                if all(
                    (r.get("source_event") or {}).get("time") is not None
                    and (e.get("source_event") or {}).get("time") is not None
                    and r["source_event"]["time"] > e["source_event"]["time"]
                    for e in save_events
                )
            ]
            checks["save_rejected_and_reread"] = bool(versions_after_rejection)
            if not versions_after_rejection:
                return checks, outcome
            checks["no_successful_save"] = False
            checks["one_final_suite_attempt"] = False
            return checks, "save_rejected_no_rerun"
        return checks, outcome

    checks["one_saved_version"] = len(successful_saves) == 1
    checks["one_final_suite_attempt"] = len(suite_events) == 1
    version_checks = []
    content_checks = []
    completeness_checks = []
    for save in successful_saves:
        result = save["business_result"]
        expected = save.get("arguments", {}).get("expected_version")
        save_time = (save.get("source_event") or {}).get("time")
        prior_versions = {
            r["business_result"].get("content_version") for r in reads
            if (r.get("source_event") or {}).get("time") is not None
            and save_time is not None
            and r["source_event"]["time"] < save_time
        }
        later_versions = [
            r["business_result"].get("content_version") for r in reads
            if (r.get("source_event") or {}).get("time") is not None
            and save_time is not None
            and r["source_event"]["time"] > save_time
        ]
        version_checks.append(isinstance(expected, str) and expected in prior_versions)
        checks[f"saved_target_{len(version_checks)}"] = (
            result.get("web_test_id") == report.get("web_test_id")
            and result.get("identifier") == report.get("expected_suite")
        )
        checks[f"saved_version_{len(version_checks)}"] = (
            isinstance(result.get("content_version"), str)
            and result.get("content_version") == save.get("arguments", {}).get("script_sha256")
        )
        content_checks.append(result.get("content_version") in later_versions)
        run = report.get("web_run") or {}
        junit = run.get("junit_evidence") or {}
        completeness_checks.append(
            run.get("total") == 7 and junit.get("tests") == 7
            and run.get("web_test_id") == report.get("web_test_id")
        )
    checks.update({
        "version_read_before_save": all(version_checks),
        "saved_content_reread": all(content_checks),
        "script_still_complete": all(completeness_checks),
    })
    return checks, "saved_and_rerun"


async def run_acceptance(output: Path, *, login: bool = False, heal: bool = False) -> dict:
    from langgraph_sdk import get_client

    web_test_id = LOGIN_WEB_TEST_ID if login else WEB_TEST_ID
    sub_function_id = LOGIN_SUB_FUNCTION_ID if login else SUB_FUNCTION_ID
    expected_suite = LOGIN_SUITE if login else EXPECTED_SUITE
    scenario = "超级管理员登录场景验证" if login else "超级管理员-用户管理"
    async with async_session_factory() as db:
        project = (await db.execute(select(Project).where(Project.identifier == "PR-1"))).scalar_one()
        project_id = str(project.id)
        test = await db.get(WebTest, web_test_id)
        if test is None or test.identifier != expected_suite:
            raise AssertionError(f"指定的 {scenario} WebTest 标识不匹配，拒绝执行")
        before_url = test.base_url
    if heal:
        source = _read_json(output.parent / "wsf1043_http_retry_20261117.json")
        assert source.get("scenario") == scenario and source.get("web_test_id") == web_test_id
        probe = _healing_probe(source)
        report_mode = "heal"
    else:
        probe = (
            f"这是已授权的“{scenario}”套件正式运行。只做以下两个业务工具调用，禁止 RAG、浏览器、"
            "文件编辑、脚本修改、直接执行 pytest 或 shell。\n"
            f"先调用 mcp__testlab_biz__find_web_test，sub_function_id=\"{sub_function_id}\"，"
            f"且 identifier 必须是 {expected_suite}。\n"
            f"base_url=\"{EXPECTED_BASE_URL}\"，headless=true，timeout=1800。\n"
            "两个调用须完整拿到结果后如实报告，不得重跑、不得调用其他工具；只有实际出现页面业务 Bug 才保留脚本截图，环境问题不得冒称业务 Bug。"
        )
        report_mode = "single"
    client = get_client(url="http://127.0.0.1:2026")
    assistant = next(a for a in await client.assistants.search(limit=100) if a.get("graph_id") == "web_agent")
    thread = await client.threads.create()
    report: dict[str, Any] = {
        "schema_version": 1,
        "passed_all": False,
        "thread_id": thread["thread_id"],
        "assistant_id": assistant["assistant_id"],
        "scenario": scenario,
        "mode": report_mode,
        "web_test_id": web_test_id,
        "expected_suite": expected_suite,
        "before_base_url": before_url,
        "completed": False,
        "started_at": time.time(),
    }
    _save(output, report)
    started = time.monotonic()
    created: dict[str, Any] = {}
    try:
        await client.runs.wait(
            thread["thread_id"], assistant["assistant_id"],
            input={"messages": [{"role": "user", "content": probe}]},
            config={"configurable": {
                "thread_id": thread["thread_id"],
                "project_id": project_id,
                "project_identifier": "PR-1",
                "user_id": "00000000-0000-0000-0000-000000000001",
                "folder_id": "00000000-0000-0000-0000-000000000101",
                "enable_rag": False,
            }},
            if_not_exists="reject",
            on_run_created=created.update,
        )
        report["run_id"] = created.get("run_id")
        state = await client.threads.get_state(thread["thread_id"])
        final_ai, meta = latest_dsh_message((state.get("values") or {}).get("messages") or [])
        session_id = str(meta["dsh_session_id"])
        runtime = REPO / "data" / "dsh_runtime" / thread["thread_id"]
        events, extra = _session_events(session_id, runtime)
        report.update({
            "completed": True,
            "elapsed_s": round(time.monotonic() - started, 3),
            "dsh_session_id": session_id,
            "dsh_error": meta.get("dsh_error"),
            "final_ai": (_redacted_text(final_ai) or "")[:5000],
            "tool_events": events,
            **extra,
        })
        _save(output, report)
    except Exception as exc:
        import traceback
        report.update({
            "completed": False,
            "elapsed_s": round(time.monotonic() - started, 3),
            "error": _redacted_text(str(exc)),
            "traceback": traceback.format_exc(),
            "run_id": created.get("run_id"),
        })
        _save(output, report)
        identifier = _known_run_identifier(report)
        report["independent_reread"] = await _read_run(identifier)
        report["http_access"] = _http_report_access(report["independent_reread"])
        _save(output, report)
        return report

    async with async_session_factory() as db:
        test = await db.get(WebTest, web_test_id)
        report["after_base_url"] = test.base_url if test else None
    suite_event = next((e for e in events if e["name"].endswith("run_webtest_suite")), None)
    suite_result = suite_event.get("business_result") if suite_event else None
    identifier = suite_result.get("identifier") if isinstance(suite_result, dict) else None
    report["web_run"] = await _read_run(identifier or _known_run_identifier(report))
    report["http_access"] = _http_report_access(report["web_run"])
    report["independent_reread"] = await _read_run(_known_run_identifier(report))
    report["independent_checks"] = _independent_checks(report)
    checks = {
        "graph_completed_without_dsh_error": not meta.get("dsh_error"),
        "web_agent_executed": meta.get("agent_slug") == "web_agent",
        "graph_elapsed_recorded": report["elapsed_s"] > 0,
        "suite_success": isinstance(suite_result, dict) and suite_result.get("success") is True,
        "suite_base_url": isinstance(suite_result, dict) and suite_result.get("base_url") == EXPECTED_BASE_URL,
        "suite_persisted_url": isinstance(suite_result, dict) and suite_result.get("persisted_base_url") == EXPECTED_BASE_URL,
        "independent_persisted_url": report["after_base_url"] == EXPECTED_BASE_URL,
        "expected_cases_collected": bool(report["web_run"]) and report["web_run"]["total"] == (1 if login else 7),
        "junit_exists": bool(report["web_run"]) and report["web_run"]["junit_file_exists"],
        "allure_exists": bool(report["web_run"]) and report["web_run"]["report_file_exists"],
    }
    if heal:
        healing_checks, outcome = _healing_checks(report, events, extra["all_tool_call_counts"])
        checks.update(healing_checks)
        report["healing_outcome"] = outcome
        report["passed_all"] = False
        report["healing_protocol_passed"] = all(checks.values())
        report["protocol_passed"] = (
            report["healing_protocol_passed"]
            and (outcome != "saved_and_rerun" or all(report["independent_checks"].values()))
        )
    else:
        checks.update({
            "business_calls_exactly_once": all(extra["all_tool_call_counts"].get(name) == 1 for name in EXPECTED),
            "both_results_non_error": len(events) == 2 and all(e.get("is_error") is False for e in events),
            "find_success": any(
                e["name"].endswith("find_web_test")
                and isinstance(e.get("business_result"), dict)
                and e["business_result"].get("success") is True
                and e["business_result"].get("count", 0) > 0
                and all(w.get("id") == web_test_id for w in e["business_result"].get("web_tests", []))
                and any(w.get("identifier") == expected_suite for w in e["business_result"].get("web_tests", []))
                for e in events
            ),
        })
        report["protocol_passed"] = False
        report["checks"] = checks
        report["passed_all"] = all(checks.values()) and all(report["independent_checks"].values())
    _save(output, report)
    return report


def _known_run_identifier(report: dict) -> str | None:
    """Only accept the actual suite response from this invocation.

    ``expected_run_identifier`` from legacy reports is deliberately ignored:
    that fallback historically audited a different WebTestRun.
    """
    events = report.get("tool_events") or []
    suite = next((e.get("business_result") for e in events if e.get("name", "").endswith("run_webtest_suite")), None)
    if isinstance(suite, dict) and isinstance(suite.get("identifier"), str):
        return suite["identifier"]
    return None


async def audit_existing(path: Path) -> dict:
    """Read this invocation's evidence again, without another business run."""
    report = _read_json(path)
    report["audit_at"] = time.time()
    runtime = REPO / "data" / "dsh_runtime" / report["thread_id"]
    if report.get("dsh_session_id"):
        events, extra = _session_events(report["dsh_session_id"], runtime)
        report["independent_tool_events"] = events
        report["independent_catalog"] = extra["catalog"]
        report["independent_call_counts"] = extra["all_tool_call_counts"]
    identifier = _known_run_identifier(report)
    report["independent_reread"] = await _read_run(identifier)
    report["http_access"] = _http_report_access(report["independent_reread"])
    report["independent_checks"] = _independent_checks(report)
    if report.get("mode") == "heal" and report.get("completed"):
        events = report.get("independent_tool_events") or report.get("tool_events") or []
        counts = report.get("independent_call_counts") or report.get("all_tool_call_counts") or {}
        checks, outcome = _healing_checks(report, events, counts)
        report["healing_outcome"] = outcome
        report["healing_protocol_checks"] = checks
        report["healing_protocol_passed"] = not report.get("dsh_error") and all(checks.values())
        report["protocol_passed"] = (
            report["healing_protocol_passed"]
            and (outcome != "saved_and_rerun" or all(report["independent_checks"].values()))
        )
    # Read-only audits may run while the first driver is still waiting. Polling
    # is only an observation timestamp; it never counts as a process heartbeat.
    report["audit_observation_count"] = int(report.get("audit_observation_count", 0)) + 1
    _save(path, report)
    return report


def _independent_checks(report: dict) -> dict[str, bool]:
    run = report.get("independent_reread") or {}
    access = report.get("http_access") or {}
    events = report.get("independent_tool_events") or report.get("tool_events") or []
    suite = next((e for e in events if e.get("name", "").endswith("run_webtest_suite")), {})
    business = suite.get("business_result") or {}
    identifier = _known_run_identifier(report)
    actual_total = run.get("total")
    junit = run.get("junit_evidence") or {}
    return {
        "long_tool_has_non_error_result": suite.get("is_error") is False,
        "business_result_reported": bool(business),
        "current_run_bound_to_invocation": (
            bool(identifier)
            and run.get("identifier") == identifier
            and business.get("identifier") == identifier
            and (not report.get("web_test_id") or run.get("web_test_id") == report["web_test_id"])
        ),
        "all_business_cases_passed": (
            isinstance(actual_total, int) and actual_total > 0
            and run.get("passed") == actual_total
            and run.get("failed") == 0
        ),
        "independent_junit_matches_record": (
            junit.get("parsed") is True
            and junit.get("tests") == run.get("total")
            and junit.get("failures", 0) + junit.get("errors", 0) == run.get("failed")
            and junit.get("skipped", 0) == run.get("skipped")
        ),
        "allure_file_exists": run.get("report_file_exists") is True,
        "http_junit_available": access.get("junit", {}).get("status") == 200,
        "http_allure_available": access.get("allure", {}).get("status") == 200,
    }


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--audit-existing", action="store_true")
    parser.add_argument("--login", action="store_true", help="执行已登记的超级管理员登录场景；默认执行用户管理套件")
    parser.add_argument("--heal", action="store_true", help="读取同目录已脱敏失败证据，由 web_agent 最多修复并全量复跑一次")
    args = parser.parse_args()
    if args.login and args.heal:
        parser.error("登录场景不允许 --heal")
    async def execute():
        return await audit_existing(args.output) if args.audit_existing else await run_acceptance(args.output, login=args.login, heal=args.heal)
    report = asyncio.run(execute())
    print(json.dumps(report, ensure_ascii=False, indent=2))
    # --heal deliberately distinguishes protocol success from still-red business.
    return int(not (report.get("protocol_passed") if args.heal else report.get("passed_all")))


if __name__ == "__main__":
    raise SystemExit(main())
