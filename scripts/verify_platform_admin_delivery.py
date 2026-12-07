"""Verify or repair this task's ten platform-admin formal Web suite deliveries.

Read-only by default. ``--repair-reports`` uses only the original Allure JSON
inputs, preserves mislabeled report objects and republishes the real local HTML.
It never executes browser tests or changes test counters/status/history.
"""
from __future__ import annotations

import argparse
import ast
import asyncio
import difflib
import hashlib
import json
import logging
import re
import urllib.error
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select


ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "backend/workspace/webtest"
TMP = ROOT / "data/tmp/web-admin-report-repair-20261205"
TARGETS = [
    ("WSF-1028", "WT-20261205-489E", "WTR-20261205-E744E5"),
    ("WSF-1020", "WT-20261205-289B", "WTR-20261205-568E3A"),
    ("WSF-1021", "WT-20261205-3B56", "WTR-20261205-C23845"),
    ("WSF-1029", "WT-20261205-599C", "WTR-20261205-D418D2"),
    ("WSF-1022", "WT-20261205-FF1F", "WTR-20261205-EB3418"),
    ("WSF-1023", "WT-20261205-BE24", "WTR-20261205-61963F"),
    ("WSF-1024", "WT-20261205-3978", "WTR-20261205-8D54D0"),
    ("WSF-1027", "WT-20261205-4055", "WTR-20261205-A94CD1"),
    ("WSF-1025", "WT-20261205-CBE8", "WTR-20261205-28C591"),
    ("WSF-1026", "WT-20261205-5754", "WTR-20261205-68EF54"),
]


def api_bytes(path: str = "", *, absolute: bool = False) -> tuple[bytes, int, str, str]:
    url = path if absolute else f"http://127.0.0.1:8200/api/v2{path}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(urllib.request.Request(url), timeout=30) as response:
        return (
            response.read(), response.status,
            response.headers.get("Content-Type", ""),
            response.headers.get("Content-Disposition", ""),
        )


def api_json(path: str = "", *, absolute: bool = False):
    data, _, _, _ = api_bytes(path, absolute=absolute)
    return json.loads(data)


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


async def target_records():
    from deeptutor.testlab_backend.config.database import async_session_factory
    from deeptutor.testlab_backend.models.web_function import WebSubFunction
    from deeptutor.testlab_backend.models.web_test import WebTest, WebTestRun

    async with async_session_factory() as session:
        records = []
        for scene_id, suite_id, run_id in TARGETS:
            scene = (await session.execute(select(WebSubFunction).where(
                WebSubFunction.identifier == scene_id))).scalar_one()
            suite = (await session.execute(select(WebTest).where(
                WebTest.identifier == suite_id))).scalar_one()
            run = (await session.execute(select(WebTestRun).where(
                WebTestRun.identifier == run_id))).scalar_one()
            history = list((await session.execute(select(WebTestRun).where(
                WebTestRun.web_test_id == suite.id).order_by(WebTestRun.created_at))).scalars())
            assert run.web_test_id == suite.id
            assert suite.sub_function_id == scene.id
            assert scene.project_id == suite.project_id == run.project_id
            records.append((scene, suite, run, history))
        return records


async def audit() -> dict:
    results = []
    for scene, suite, run, history in await target_records():
        scene_id = scene.identifier
        suite_id = suite.identifier
        run_id = run.identifier
        from deeptutor.testlab_backend.config.minio_client import MinIOClient
        from deeptutor.testlab_backend.models.attachment import Attachment, AttachmentEntityType

        artifacts = api_json(
            f"/projects/PR-1/web-functions/sub-functions/{scene.id}/artifacts"
        )["data"]["artifacts"]
        by_type = {item["type"]: item for item in artifacts}
        assert {"web_test_plan", "web_test_case", "web_test_script"} <= set(by_type)
        primary_artifacts = [
            by_type[kind] for kind in ("web_test_plan", "web_test_case", "web_test_script")
        ]
        assert all(item["object_name"].startswith(
            f"web-tests/PR-1/sub-functions/{scene.id}/") for item in primary_artifacts)
        from deeptutor.testlab_backend.config.database import async_session_factory
        async with async_session_factory() as session:
            primary_rows = list((await session.execute(select(Attachment).where(
                Attachment.id.in_([item["id"] for item in primary_artifacts])
            ))).scalars())
            assert len(primary_rows) == 3
            assert all(row.project_id == scene.project_id for row in primary_rows)
            report_rows = list((await session.execute(select(Attachment).where(
                Attachment.entity_type == AttachmentEntityType.WEB_TEST_REPORT,
                Attachment.entity_id == run.id,
                Attachment.project_id == run.project_id,
            ))).scalars())
        attachment_downloads = {}
        for item in primary_artifacts:
            # Storage is read directly only to retain forensic evidence when an
            # older backend is unable to encode an HTTP Unicode header.
            payload = MinIOClient.download_file(item["object_name"])
            http_data = {}
            try:
                data, status, content_type, disposition = api_bytes(
                    f"/projects/PR-1/attachments/{item['id']}/download"
                )
                http_data = {
                    "status": status, "content_type": content_type,
                    "matches_storage": data == payload,
                    "utf8_filename": "filename*=UTF-8''" in disposition,
                    "header_ascii": disposition.isascii(),
                    "sha256": digest(data),
                }
            except urllib.error.HTTPError as exc:
                http_data = {"status": exc.code, "error": str(exc)}
            attachment_downloads[item["type"]] = http_data
        script = MinIOClient.download_file(by_type["web_test_script"]["object_name"])
        cases = json.loads(MinIOClient.download_file(by_type["web_test_case"]["object_name"]))
        plan = MinIOClient.download_file(by_type["web_test_plan"]["object_name"])
        script_path = WEB / f"tests/PR-1/{suite_id}/test_case.py"
        source = script_path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        functions = [node.name for node in ast.walk(tree)
                     if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")]
        mutations = []
        form_inputs = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            method = (node.func.attr if isinstance(node.func, ast.Attribute)
                      else node.func.id if isinstance(node.func, ast.Name) else "")
            snippet = ast.get_source_segment(source, node) or method
            if ("request." in snippet and method in {"post", "put", "patch", "delete"}) or (
                    method == "click" and any(word in snippet for word in (
                        "新增", "创建", "删除", "修改", "编辑", "保存", "下架", "充值", "支付", "发送", "重置密码"))):
                mutations.append({"line": node.lineno, "call": snippet[:220]})
            if method in {"fill", "set_input_files", "check", "select_option"}:
                form_inputs.append({"line": node.lineno, "call": snippet[:220]})
        junit_path = WEB / f"allure-reports/PR-1/{run_id}/junit.xml"
        root = ET.parse(junit_path).getroot()
        cases_xml = root.findall(".//testcase")
        expected_report = f"allure-reports/PR-1/{run_id}/index.html"
        report_path = WEB / expected_report
        allure_result_files = []
        for path in sorted((WEB / f"allure-results/PR-1/{run_id}").glob("*-result.json")):
            payload = path.read_bytes()
            allure_result_files.append({"sha256": digest(payload), "data": json.loads(payload)})
        raw_results = [item["data"] for item in allure_result_files]
        result_count = len(raw_results)
        attachment_source = script.decode("utf-8")
        local_source = script_path.read_text(encoding="utf-8")
        normalized_matches = attachment_source == local_source
        changed_lines = list(difflib.unified_diff(
            attachment_source.splitlines(), local_source.splitlines(),
            fromfile="archived-script", tofile="executed-local-script", n=1,
        )) if not normalized_matches else []
        script_comparison = {
            "attachment_bytes_equal_local": script == script_path.read_bytes(),
            "utf8_text_equal_local_after_newline_normalization": normalized_matches,
            "attachment_sha256": digest(script),
            "local_sha256": digest(script_path.read_bytes()),
            "ast_equal_local": ast.dump(ast.parse(attachment_source)) == ast.dump(ast.parse(local_source)),
            "changed_line_count": len(changed_lines),
            "unified_diff": "\n".join(changed_lines) if changed_lines else None,
        }
        cfg = run.execution_config or {}
        detail = api_json(f"/projects/PR-1/reports/runs/{run.id}")
        def optional_http(path: str):
            try:
                data, status, content_type, disposition = api_bytes(path)
                return {"payload": data, "status": status, "content_type": content_type,
                        "content_disposition": disposition}
            except (urllib.error.HTTPError, urllib.error.URLError) as exc:
                return {"status": getattr(exc, "code", None), "error": str(exc)}
        allure_response = None
        allure_download_response = None
        if detail.get("has_report"):
            response = optional_http(f"/projects/PR-1/reports/runs/{run.id}/allure")
            data = response.get("payload", b"")
            allure_response = {key: value for key, value in response.items() if key != "payload"}
            allure_response.update({
                "bytes": len(data), "matches_local": data == report_path.read_bytes(),
                "is_html": bool(re.match(br"\s*(?:<!doctype\s+html|<html[\s>])", data, re.I)),
            })
            response = optional_http(f"/projects/PR-1/reports/runs/{run.id}/allure?download=true")
            data = response.get("payload", b"")
            allure_download_response = {key: value for key, value in response.items() if key != "payload"}
            allure_download_response.update({
                "bytes": len(data), "matches_local": data == report_path.read_bytes(),
                "attachment_disposition": response.get("content_disposition", "").startswith("attachment;"),
            })
        junit_response = optional_http(f"/projects/PR-1/reports/runs/{run.id}/junit")
        junit_payload = junit_response.pop("payload", b"")
        junit_response.update({
            "bytes": len(junit_payload), "matches_local": junit_payload == junit_path.read_bytes(),
            "sha256": digest(junit_payload) if junit_payload else None,
        })
        def normalize_function(value: str | None) -> str | None:
            if not value:
                return None
            # ``tests...test_case#test_...`` contains an earlier module named
            # ``test_case``; it is not the historical test function.
            terminal = str(value).replace("::", "#").rsplit("#", 1)[-1]
            match = re.search(r"(test_[A-Za-z0-9_]+)", terminal)
            return match.group(1) if match else terminal

        case_function_links = []
        def allure_labels(result: dict) -> dict[str, list[str]]:
            labels: dict[str, list[str]] = {}
            for label in result.get("labels", []):
                labels.setdefault(label.get("name"), []).append(label.get("value"))
            return labels

        for index, case in enumerate(cases):
            declared = case.get("test_function") or case.get("function_name") or case.get("entry_function")
            case_id = case.get("id") or case.get("case_id")
            case_name = case.get("name") or case.get("title")
            scene_number = scene_id.removeprefix("WSF-").lower()
            case_number = str(case_id).rsplit("-", 1)[-1].lower()
            expected_function_prefix = f"test_wsf{scene_number}_tc{case_number}_"
            candidates = [name for name in functions if name.startswith(expected_function_prefix)]
            assert len(candidates) == 1, f"{case_id} 不能由案例 ID 唯一映射到脚本函数"
            function_name = candidates[0]
            if declared:
                assert normalize_function(declared) == function_name
            # Older cases have no persisted function key. Keep the derived
            # functional link separate from the exact historical execution IDs.
            assert functions[index] == function_name, "案例顺序与其 ID 对应的函数不一致"
            allure_matches = [result for result in raw_results
                              if normalize_function(result.get("fullName")) == function_name]
            assert len(allure_matches) == 1, f"{case_id} 的 Allure fullName 不唯一"
            labels = allure_labels(allure_matches[0])
            junit_matches = [case_node for case_node in cases_xml
                             if normalize_function(case_node.get("name")) == function_name]
            case_function_links.append({
                "case_id": case_id,
                "case_name": case_name,
                "test_function": function_name,
                "binding_source": "structured_case" if declared else "case_id_function_ordinal_and_order",
                "ordered_position": index + 1,
                "script_binding": function_name in functions,
                "allure_binding": labels.get("suite") == ["test_case"]
                                  and labels.get("parentSuite") == [f"tests.PR-1.{suite_id}"]
                                  and scene_id in labels.get("tag", [])
                                  and allure_matches[0].get("status") == "passed",
                "allure_historical_name": allure_matches[0].get("name"),
                "allure_full_name": allure_matches[0].get("fullName"),
                "junit_binding": len(junit_matches) == 1
                                  and suite_id in (junit_matches[0].get("classname") or ""),
            })
        assert [row["test_function"] for row in case_function_links] == functions, (
            "结构化案例顺序与脚本测试函数不一致，拒绝用位置补建绑定"
        )
        report_attachment_downloads = []
        for row in report_rows:
            try:
                data, status, _, _ = api_bytes(f"/projects/PR-1/attachments/{row.id}/download")
                report_attachment_downloads.append({
                    "id": str(row.id), "status": status,
                    "matches_storage": data == MinIOClient.download_file(row.object_name),
                    "sha256": digest(data),
                })
            except (urllib.error.HTTPError, urllib.error.URLError) as exc:
                report_attachment_downloads.append({"id": str(row.id), "status": exc.code})
        report_attachments = [{
            "id": str(row.id), "file_name": row.file_name, "object_name": row.object_name,
            "content_type": row.content_type, "file_size": row.file_size,
            "http_verified": any(item["id"] == str(row.id) and item["status"] == 200
                                 and item.get("matches_storage") for item in report_attachment_downloads),
        } for row in report_rows]
        # A detail availability flag is never substituted for this DB pointer.
        assert run.report_path is None or isinstance(run.report_path, str)
        results.append({
            "scene": scene_id,
            "sub_function_id": str(scene.id),
            "web_test_id": str(suite.id),
            "suite": suite_id,
            "run_id": str(run.id),
            "run": run_id,
            "artifacts_count": len(primary_artifacts),
            "primary_attachment_downloads": attachment_downloads,
            "report_attachments": report_attachments,
            "script_attachment_matches_local": script == script_path.read_bytes(),
            "script_comparison": script_comparison,
            "script_sha256": digest(script),
            "plan_bytes": len(plan),
            "case_count": len(cases),
            "case_ids": [case.get("id") or case.get("case_id") for case in cases],
            "case_names": [case.get("name") or case.get("title") for case in cases],
            "scene_test_cases": scene.total_test_cases,
            "test_function_count": len(functions),
            "test_functions": functions,
            "junit_count": len(cases_xml),
            "junit_all_passed": not any(root.findall(f".//{kind}") for kind in ("failure", "error", "skipped")),
            "junit_suite_binding": all(suite_id in (case.get("classname") or "") for case in cases_xml),
            "allure_raw_count": result_count,
            "allure_raw_sha256": sorted(item["sha256"] for item in allure_result_files),
            "shared_admin_fixture": "from utils.platform_admin_session" in source,
            "super_admin_reference": "super_admin" in source,
            "hardcoded_password_assignment": bool(re.search(
                r"(?i)(?:password|passwd)\s*=\s*[\"'][^\"']+[\"']", source)),
            "mutating_calls": mutations,
            "form_inputs": form_inputs,
            "status": run.status,
            "total": run.total_tests,
            "passed": run.passed_tests,
            "failed": run.failed_tests,
            "skipped": run.skipped_tests,
            "selection_mode": cfg.get("selection_mode"),
            "execution_started": cfg.get("execution_started"),
            "headless": cfg.get("headless"),
            "report_path": run.report_path,
            "report_pointer_correct": run.report_path == expected_report,
            "junit_sha256": digest(junit_path.read_bytes()),
            "http_detail": {key: detail.get(key) for key in ("has_report", "has_junit")},
            "allure_http": allure_response,
            "allure_download_http": allure_download_response,
            "junit_http": junit_response,
            "case_function_links": case_function_links,
            "all_suite_history": [{"run": item.identifier, "status": item.status,
                                   "total": item.total_tests, "passed": item.passed_tests,
                                   "failed": item.failed_tests, "skipped": item.skipped_tests}
                                  for item in history],
        })
    summary = {
        "scene_count": len(results),
        "structured_cases": sum(item["case_count"] for item in results),
        "test_functions": sum(item["test_function_count"] for item in results),
        "all_30_primary_artifacts": (
            all(item["artifacts_count"] == 3 for item in results) and len(results) == 10
        ),
        "all_30_primary_downloads_match": all(
            row.get("status") == 200 and row.get("matches_storage") and row.get("utf8_filename")
            and row.get("header_ascii")
            for item in results for row in item["primary_attachment_downloads"].values()
        ),
        "all_script_hashes_match": all(item["script_attachment_matches_local"] for item in results),
        "all_script_sources_equal_except_newlines": all(
            item["script_comparison"]["utf8_text_equal_local_after_newline_normalization"]
            and item["script_comparison"]["ast_equal_local"] for item in results
        ),
        "script_difference_scenes": [
            item["scene"] for item in results if not item["script_attachment_matches_local"]
        ],
        "all_count_bindings_match": all(
            item["case_count"] == item["test_function_count"] == item["junit_count"] ==
            item["allure_raw_count"] == item["scene_test_cases"] == item["passed"]
            for item in results),
        "final_10_runs_passed": all(item["status"] == "completed" and item["failed"] == 0 and
                                    item["skipped"] == 0 and item["junit_all_passed"] and
                                    item["junit_suite_binding"] for item in results),
        "all_safe_static_boundary": all(item["shared_admin_fixture"] and
                                         not item["super_admin_reference"] and
                                         not item["hardcoded_password_assignment"] and
                                         not item["mutating_calls"] for item in results),
        "report_pointers_correct": all(item["report_pointer_correct"] for item in results),
        "http_report_and_junit": all(item["http_detail"] == {"has_report": True, "has_junit": True}
                                      and item["allure_http"] and item["allure_http"]["matches_local"] and
                                      item["allure_http"]["is_html"]
                                      and item["allure_download_http"].get("matches_local")
                                      and item["allure_download_http"].get("attachment_disposition")
                                      and item["junit_http"].get("matches_local") for item in results),
        "all_case_function_links_match": all(
            row["script_binding"] and row["allure_binding"] and row["junit_binding"]
            for item in results for row in item["case_function_links"]
        ),
        "all_execution_modes_verified": all(
            item["selection_mode"] == "full_suite" and item["execution_started"] is True
            and item["headless"] is False for item in results
        ),
        "all_report_attachments_html": all(
            any(row["content_type"].startswith("text/html")
                and row["object_name"] == f"web-tests/PR-1/runs/{item['run_id']}/report-allure.html"
                and row["http_verified"]
                and item["allure_http"] is not None
                and item["allure_http"].get("status") == 200
                for row in item["report_attachments"])
            for item in results
        ),
        "all_mislabeled_xml_archives_verified": all(
            any(row["content_type"].startswith("application/xml")
                and row["object_name"] == f"web-tests/PR-1/runs/{item['run_id']}/original-mislabeled-junit.xml"
                and row["http_verified"] for row in item["report_attachments"])
            for item in results
        ),
        "history_run_count": sum(len(item["all_suite_history"]) for item in results),
        "history_failed_runs": sum(1 for item in results for row in item["all_suite_history"]
                                    if row["failed"] or row["status"] == "failed"),
    }
    return {"mode": "audit", "summary": summary, "scenarios": results}


async def preflight_reports() -> dict:
    """Prove the post-repair layout is safe without creating or editing evidence."""
    from deeptutor.testlab_backend.config.database import async_session_factory
    from deeptutor.testlab_backend.config.minio_client import MinIOClient
    from deeptutor.testlab_backend.models.attachment import Attachment, AttachmentEntityType
    from deeptutor.testlab_backend.agents.web_mcp.tools.test_artifacts_tools import _html_report_bytes
    from deeptutor.testlab_backend.services.allure_report import allure_cli_available

    if not allure_cli_available():
        return {"mode": "preflight-reports", "allowed": False, "reason": "Allure CLI unavailable"}
    results = []
    for scene, suite, run, history in await target_records():
        junit_file = WEB / f"allure-reports/PR-1/{run.identifier}/junit.xml"
        junit_bytes = junit_file.read_bytes()
        raw_files = list((WEB / f"allure-results/PR-1/{run.identifier}").glob("*-result.json"))
        assert len(raw_files) == run.total_tests
        async with async_session_factory() as session:
            rows = list((await session.execute(select(Attachment).where(
                Attachment.entity_type == AttachmentEntityType.WEB_TEST_REPORT,
                Attachment.entity_id == run.id, Attachment.project_id == run.project_id,
            ))).scalars())
        object_name = f"web-tests/PR-1/runs/{run.id}/report-allure.html"
        archive_name = f"web-tests/PR-1/runs/{run.id}/original-mislabeled-junit.xml"
        allowed = {f"web-tests/PR-1/runs/{run.id}/report.html", object_name}
        assert {row.object_name for row in rows} <= allowed
        for row in rows:
            if row.object_name == object_name:
                payload = await asyncio.to_thread(MinIOClient.download_file, row.object_name)
                assert _html_report_bytes(payload) is not None
            else:
                payload = await asyncio.to_thread(MinIOClient.download_file, row.object_name)
                assert payload == junit_bytes and _html_report_bytes(payload) is None
        results.append({"scene": scene.identifier, "run": run.identifier,
                        "run_id": str(run.id), "junit_sha256": digest(junit_bytes),
                        "allure_raw_files": len(raw_files), "current_attachments": len(rows),
                        "expected_html_object": object_name, "expected_xml_archive": archive_name,
                        "existing_html_archive": (TMP / f"{run.identifier}-existing.html").is_file()})
    return {"mode": "preflight-reports", "allowed": len(results) == 10,
            "runs_writable_by_recovery": [row["run"] for row in results], "runs": results}


async def repair_reports() -> dict:
    from deeptutor.testlab_backend.config.database import async_session_factory
    from deeptutor.testlab_backend.config.minio_client import MinIOClient
    from deeptutor.testlab_backend.models.attachment import Attachment, AttachmentEntityType
    from deeptutor.testlab_backend.agents.web_mcp.tools.test_artifacts_tools import _html_report_bytes
    from deeptutor.testlab_backend.services.allure_report import allure_cli_available, generate_single_file_report

    preflight = await preflight_reports()
    assert preflight["allowed"], "恢复前只读预检未通过"
    repairs = []
    for scene, suite, run, history in await target_records():
        expected = f"allure-reports/PR-1/{run.identifier}/index.html"
        index_file = WEB / expected
        junit_file = WEB / f"allure-reports/PR-1/{run.identifier}/junit.xml"
        junit_bytes = junit_file.read_bytes()
        junit_sha = digest(junit_bytes)
        raw_files = list((WEB / f"allure-results/PR-1/{run.identifier}").glob("*-result.json"))
        assert len(raw_files) == run.total_tests
        original_raw_state = {
            path.name: digest(path.read_bytes())
            for path in (WEB / f"allure-results/PR-1/{run.identifier}").iterdir() if path.is_file()
        }
        assert all(digest(path.read_bytes()) == original_raw_state[path.name] for path in raw_files)
        old_path = run.report_path
        old_state = (run.status, run.total_tests, run.passed_tests,
                     run.failed_tests, run.skipped_tests)
        existing = None
        if index_file.is_file():
            existing = TMP / f"{run.identifier}-existing.html"
            if existing.exists():
                assert existing.read_bytes() == index_file.read_bytes(), (
                    "留档已存在但字节变化，拒绝无覆盖审计的旧 HTML"
                )
            else:
                existing.parent.mkdir(parents=True, exist_ok=True)
                existing.write_bytes(index_file.read_bytes())
        wrong_bytes = None
        object_name = f"web-tests/PR-1/runs/{run.id}/report-allure.html"
        async with async_session_factory() as session:
            previous_rows = list((await session.execute(select(Attachment).where(
                Attachment.entity_type == AttachmentEntityType.WEB_TEST_REPORT,
                Attachment.entity_id == run.id,
                Attachment.project_id == run.project_id,
            ))).scalars())
            old_names = {row.object_name for row in previous_rows}
            allowed_old = {f"web-tests/PR-1/runs/{run.id}/report.html", object_name}
            canonical_archive = f"web-tests/PR-1/runs/{run.id}/original-mislabeled-junit.xml"
            if run.identifier not in preflight["runs_writable_by_recovery"]:
                allowed_old.add(canonical_archive)
            assert old_names <= allowed_old, f"存在未审计的历史报告对象，拒绝覆盖: {sorted(old_names)}"
            report_attachment = next((row for row in previous_rows if row.object_name == object_name), None)
            previous_state = None if report_attachment is None else {
                "file_name": report_attachment.file_name, "file_size": report_attachment.file_size,
                "content_type": report_attachment.content_type, "description": report_attachment.description,
                "created_by": report_attachment.created_by,
            }
            attachment_created = report_attachment is None
            archives = []
            for row in previous_rows:
                if row.object_name == object_name:
                    continue
                wrong_bytes = await asyncio.to_thread(MinIOClient.download_file, row.object_name)
                if _html_report_bytes(wrong_bytes) is None:
                    # A MIME label is not proof of JUnit. Require exact bytes
                    # and an independently stored pre-publish archive first.
                    assert wrong_bytes == junit_bytes, (
                        f"{row.object_name} 不是真 HTML，也不等同原 JUnit；拒绝推定为历史误传"
                    )
                    archive = TMP / f"{run.identifier}-original-object.xml"
                    if archive.exists():
                        assert archive.read_bytes() == wrong_bytes
                    else:
                        archive.parent.mkdir(parents=True, exist_ok=True)
                        archive.write_bytes(wrong_bytes)
                    archive_name = f"web-tests/PR-1/runs/{run.id}/original-mislabeled-junit.xml"
                    await asyncio.to_thread(
                        MinIOClient.upload_bytes, object_name=archive_name,
                        data=wrong_bytes, content_type="application/xml; charset=utf-8",
                    )
                    assert await asyncio.to_thread(MinIOClient.download_file, archive_name) == junit_bytes
                    row.object_name = archive_name
                    row.file_name = f"test-report-{run.identifier}-original-mislabeled.xml"
                    row.file_size = len(wrong_bytes)
                    row.content_type = "application/xml; charset=utf-8"
                    row.description = (
                        f"历史误标记 HTML 附件的留档；与原 {run.identifier} JUnit 字节一致。"
                        "保留旧对象；实际 Allure HTML 是当前 report-allure.html 附件。")
                    archives.append(row)
            raw_state_unchanged = {
                path.name: digest(path.read_bytes())
                for path in (WEB / f"allure-results/PR-1/{run.identifier}").iterdir() if path.is_file()
            }
            assert raw_state_unchanged == original_raw_state, "报告生成前原始 Allure 文件发生变化"
            generated = await asyncio.to_thread(
                generate_single_file_report, "PR-1", run.identifier, "webtest")
            assert generated == expected
            html = index_file.read_bytes()
            assert _html_report_bytes(html) == html, "Allure CLI 生成的文档未通过正式 HTML 结构校验"
            assert digest(junit_file.read_bytes()) == junit_sha
            assert {
                path.name: digest(path.read_bytes())
                for path in (WEB / f"allure-results/PR-1/{run.identifier}").iterdir() if path.is_file()
            } == original_raw_state, "Allure 生成改变了原始结果文件"
            previous_html = None
            if previous_state is not None:
                previous_html = await asyncio.to_thread(MinIOClient.download_file, object_name)
            await asyncio.to_thread(MinIOClient.upload_bytes, object_name=object_name,
                                    data=html, content_type="text/html; charset=utf-8")
            try:
                if report_attachment is None:
                    report_attachment = Attachment(
                        entity_type=AttachmentEntityType.WEB_TEST_REPORT,
                        entity_id=run.id, project_id=run.project_id, object_name=object_name,
                        created_by="web-agent-report-repair",
                    )
                    session.add(report_attachment)
                report_attachment.file_name = f"test-report-{run.identifier}.html"
                report_attachment.file_size = len(html)
                report_attachment.content_type = "text/html; charset=utf-8"
                report_attachment.description = f"{run.identifier} 原始 Allure JSON 补建的真实 HTML；未修改执行结论或 JUnit。"
                report_attachment.updated_at = datetime.now(timezone.utc)
                current_run = await session.get(type(run), run.id)
                current_run.report_path = expected
                current_run.updated_at = datetime.now(timezone.utc)
                await session.commit()
            except Exception:
                await session.rollback()
                # DB and object storage have no shared transaction. Preserve the
                # previous attachment and only restore/delete our known object;
                # never delete either the old object or the independent archive.
                if attachment_created:
                    session.expunge(report_attachment)
                if previous_state is not None:
                    await asyncio.to_thread(MinIOClient.upload_bytes, object_name=object_name,
                                            data=previous_html, content_type=previous_state["content_type"])
                else:
                    await asyncio.to_thread(MinIOClient.delete_file, object_name)
                raise
        stored_html = await asyncio.to_thread(MinIOClient.download_file, object_name)
        assert stored_html == html
        report_http, report_status, _, _ = api_bytes(
            f"/projects/PR-1/attachments/{report_attachment.id}/download")
        assert report_status == 200 and report_http == html
        report_http, report_status, _, _ = api_bytes(f"/projects/PR-1/reports/runs/{run.id}/allure")
        assert report_status == 200 and report_http == html
        junit_http, junit_status, _, _ = api_bytes(f"/projects/PR-1/reports/runs/{run.id}/junit")
        assert junit_status == 200 and junit_http == junit_file.read_bytes()
        for row in archives:
            archived = api_bytes(f"/projects/PR-1/attachments/{row.id}/download")
            assert archived[1] == 200 and archived[0] == junit_file.read_bytes()
        async with async_session_factory() as session:
            current_run = await session.get(type(run), run.id)
            assert (current_run.status, current_run.total_tests, current_run.passed_tests,
                    current_run.failed_tests, current_run.skipped_tests) == old_state
            assert current_run.report_path == expected
        assert digest(junit_file.read_bytes()) == junit_sha
        repairs.append({"scene": scene.identifier, "run": run.identifier,
                        "run_id": str(run.id), "allure_raw_count": len(raw_files),
                        "junit_unchanged": True, "original_allure_files_unchanged": True,
                        "execution_counters_unchanged": True, "old_report_pointer": old_path,
                        "report_path": expected, "html_sha256": digest(html), "html_bytes": len(html),
                        "report_attachment_id": str(report_attachment.id),
                        "report_attachment_http_verified": True,
                        "allure_http_verified": True,
                        "junit_http_verified": True,
                        "attachment_created": attachment_created,
                        "original_mislabeled_archived": wrong_bytes is not None and digest(wrong_bytes) == junit_sha,
                        "original_archive": (TMP / f"{run.identifier}-original-object.xml").relative_to(ROOT).as_posix()
                                            if wrong_bytes is not None else None,
                        "original_archive_download_verified": wrong_bytes is not None})
    return {"mode": "repair-reports", "repaired_count": len(repairs), "reports": repairs}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
def tool_contract() -> dict:
    from deeptutor.testlab_backend.agents.web_mcp.tool_registry import get_local_tools
    tools = [item for item in get_local_tools() if item.name == "save_web_test_report"]
    assert len(tools) == 1
    async def invoke():
        return await tools[0].ainvoke({
            "test_run_id": str(uuid.uuid4()), "project_identifier": "PR-1",
            "report_path": "a.html", "report_content": "<html></html>",
        })
    response = asyncio.run(invoke())
    assert isinstance(response, dict) and response["code"] == "report_input_conflict", {
        "tool_type": type(response).__name__, "response": response}
    return {"mode": "tool-contract", "fresh_registry_import": tools[0].__module__,
            "direct_conflict_code": response["code"], "write_performed": False,
            "end_to_end_agent_session_verified": False}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repair-reports", action="store_true")
    parser.add_argument("--preflight-reports", action="store_true")
    parser.add_argument("--audit-output", type=Path)
    parser.add_argument("--verify-tool-contract", action="store_true")
    args = parser.parse_args()
    logging.disable(logging.INFO)
    if args.verify_tool_contract:
        result = tool_contract()
    else:
        assert not (args.repair_reports and args.preflight_reports)
        result = asyncio.run(repair_reports() if args.repair_reports else (
            preflight_reports() if args.preflight_reports else audit()))
    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    if args.audit_output:
        output = args.audit_output.resolve()
        output.relative_to(ROOT)
        if output.exists():
            raise SystemExit(f"拒绝覆盖既有审计文件: {output}")
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)


if __name__ == "__main__":
    main()
