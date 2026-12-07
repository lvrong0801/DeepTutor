"""Bounded Shannon terminal-status and exploit-mode SARIF evidence projection."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
from typing import Any

from deeptutor.testlab_backend.services.shannon_contract import ShannonError
from deeptutor.testlab_backend.services.subprocess_utils import redacted_output

_DELIVERABLES = {
    "markdown": "Security-Assessment-Report.md",
    "pdf": "Security-Assessment-Report.pdf",
    "sarif": "report.sarif",
    "status": ".shannon/deliverables/shannon-status.json",
    "session": ".shannon/session.json",
}
_TYPES = {"injection": "Injection", "xss": "Cross-Site Scripting", "ssrf": "SSRF",
          "auth": "Authentication", "authz": "Authorization", "miscellaneous": "Other"}
_SEVERITIES = {"error": "High", "warning": "Medium", "note": "Info"}
_NAMED_SEVERITIES = {name.lower(): name for name in ("Critical", "High", "Medium", "Low", "Info")}
_ARTIFACT_KEYS = {
    "codeLocation", "code_location", "codeFile", "code_file", "filePath", "file_path",
    "codePath", "code_path", "primaryCodePath", "primaryLocation", "sourceCode",
}


class EvidenceError(ShannonError):
    pass


def safe_relative(value: str) -> PurePosixPath:
    windows = PureWindowsPath(value)
    path = PurePosixPath(value)
    if ("\\" in value or "\x00" in value or windows.drive or "://" in value
            or path.is_absolute() or ".." in path.parts or not value):
        raise EvidenceError("路径必须是当前工作区内的 POSIX 相对路径")
    return path


def file_within(root: Path, relative: str) -> Path | None:
    if root.is_symlink() or not root.is_dir():
        return None
    # Do not skip the sole filename: PurePath("app.py").parts has one part and
    # every path, including the final artifact, needs an explicit regular-file
    # and symlink check. Resolving through a parent link is not sufficient.
    current = root
    for component in safe_relative(relative).parts:
        current = current / component
        if current.is_symlink():
            return None
    return current if current.is_file() else None


def verify_source_location(root: Path, finding: dict) -> None:
    """Every reported line must exist in the verified source snapshot."""
    source_file = file_within(root, finding["code_file"])
    if source_file is None:
        raise EvidenceError("漏洞源码定位不在已锁定快照内，不导入推测证据")
    line = finding.get("line")
    if line is None:
        return
    with source_file.open("rb") as handle:
        actual_lines = sum(1 for _ in handle)
    if int(line) > actual_lines:
        raise EvidenceError("漏洞源码行号超出锁定快照文件范围，不导入推测证据")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(64 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path, max_bytes: int) -> dict:
    if path.stat().st_size > max_bytes:
        raise EvidenceError("JSON 交付物超过大小上限")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise EvidenceError("JSON 交付物不可解析") from exc
    if not isinstance(data, dict):
        raise EvidenceError("JSON 交付物必须是对象")
    return data


def read_status(root: Path, *, controller_root: Path | None = None) -> dict:
    # CLI owns the status artifact in its cwd, whereas task reports are under
    # cwd/workspaces/<workspace>. Imported paths are projected into the latter.
    status_root = controller_root if controller_root is not None else root
    path = file_within(status_root, _DELIVERABLES["status"])
    if path is None:
        raise EvidenceError("缺少本次执行的状态导出快照")
    data = read_json(path, 2 * 1024 * 1024)
    if data.get("status") not in {"running", "completed", "partial", "failed", "stopped", "cancelled", "timed_out"}:
        raise EvidenceError("status.json 的 status 不受支持")
    for key in ("workspace", "workflowId"):
        value = data.get(key)
        if value is not None and (not isinstance(value, str) or not re.fullmatch(r"[ -~]{1,256}", value)):
            raise EvidenceError(f"status.json 的 {key} 必须为 ASCII")
    elapsed = data.get("elapsedMs")
    if elapsed is not None and (type(elapsed) is not int or not 0 <= elapsed <= 31_536_000_000):
        raise EvidenceError("elapsedMs 必须为 0 至一年的整数毫秒或 null")
    phases = data.get("phases", [])
    if not isinstance(phases, list) or len(phases) > 100 or any(not isinstance(item, dict) for item in phases):
        raise EvidenceError("Status phases 必须为不超过 100 个对象")
    sanitized = redacted_output(data)
    if len(json.dumps(sanitized, ensure_ascii=True).encode()) > 2 * 1024 * 1024:
        raise EvidenceError("Status 快照超过展示预算")
    return sanitized


def _rule_metadata(run: dict) -> dict[str, dict]:
    tool = run.get("tool")
    driver = tool.get("driver") if isinstance(tool, dict) else None
    rules = driver.get("rules", []) if isinstance(driver, dict) else []
    if not isinstance(rules, list) or len(rules) > 100:
        raise EvidenceError("SARIF rule 清单超过预算")
    return {rule["id"]: rule for rule in rules
            if isinstance(rule, dict) and isinstance(rule.get("id"), str)}


def _description(rule: dict | None, result: dict) -> str:
    for node in (result, rule or {}):
        for key in ("fullDescription", "description", "shortDescription", "message"):
            value = node.get(key)
            if isinstance(value, str):
                return value[:20000]
            if isinstance(value, dict) and isinstance(value.get("text"), str):
                return str(value["text"])[:20000]
    return "见原始 SARIF finding。该证据仍未做独立 PoC 回放。"


def _location(value: Any, depth: int = 0) -> tuple[str | None, int | None, str | None]:
    """Read standard locations plus explicitly source-labeled metadata, never arbitrary keys."""
    if depth > 16:
        return None, None, None
    if isinstance(value, list):
        for item in value:
            result = _location(item, depth + 1)
            if result[0] is not None:
                return result
        return None, None, None
    if not isinstance(value, dict):
        return None, None, None
    physical = value.get("physicalLocation")
    if isinstance(physical, dict):
        artifact = physical.get("artifactLocation")
        uri = artifact.get("uri") if isinstance(artifact, dict) else None
        region = physical.get("region")
        line = region.get("startLine") if isinstance(region, dict) else None
        if isinstance(uri, str) and uri:
            return uri, line, "sarif.physicalLocation"
        if uri is not None:
            raise EvidenceError("SARIF 源码 URI 必须是字符串")
    for key in _ARTIFACT_KEYS:
        candidate = value.get(key)
        if isinstance(candidate, str):
            selector = re.search(r"^(?P<path>.+?):(?P<line>\d+)$", candidate)
            if selector:
                return selector["path"], int(selector["line"]), key
            return candidate, None, key
        if isinstance(candidate, dict):
            result = _location(candidate, depth + 1)
            if result[0] is not None:
                return result
    for key, candidate in value.items():
        # Restrict recursion to evidence/property containers. Do not accept a
        # random report title, URL or remediation field as a source location.
        if isinstance(candidate, dict) and key in {
            "properties", "vulnerability", "location", "source", "sourceLocation",
            "source_location", "primary_location", "issue_location", "component",
        }:
            result = _location(candidate, depth + 1)
            if result[0] is not None:
                return result
    return None, None, None


def _endpoint(result: dict) -> str | None:
    properties = result.get("properties")
    candidates: list[Any] = []
    if isinstance(properties, dict):
        candidates.extend(properties.get(key) for key in (
            "endpoint", "url", "affectedUrl", "affected_url", "affectedEndpoint", "httpEntryPoint", "target",
        ))
    for location in result.get("locations", []):
        if isinstance(location, dict):
            logical = location.get("logicalLocations")
            if isinstance(logical, list) and logical and isinstance(logical[0], dict):
                candidates.extend((logical[0].get("fullyQualifiedName"), logical[0].get("name")))
    for candidate in candidates:
        if isinstance(candidate, str) and candidate and len(candidate) <= 2048 and candidate != ".":
            return candidate
    return None


def _parameter(result: dict) -> str | None:
    props = result.get("properties")
    if isinstance(props, dict):
        for key in ("parameter", "param", "parameterName"):
            value = props.get(key)
            if isinstance(value, str) and len(value) <= 255:
                return value
    raw = json.dumps(result, ensure_ascii=True)[:100_000]
    match = re.search(r"(?:\?|&)([a-zA-Z_][a-zA-Z0-9_.-]{0,128})=", raw)
    return match.group(1) if match else None


def parse_sarif(document: dict) -> list[dict]:
    if document.get("version") != "2.1.0" or not isinstance(document.get("runs"), list):
        raise EvidenceError("只接受 SARIF 2.1.0 runs")
    if len(document["runs"]) > 50:
        raise EvidenceError("SARIF runs 超出预算")
    records: list[dict] = []
    seen: set[str] = set()
    for run in document["runs"]:
        if not isinstance(run, dict):
            raise EvidenceError("SARIF run 必须为对象")
        metadata = _rule_metadata(run)
        results = run.get("results", [])
        if not isinstance(results, list) or len(results) > 1000:
            raise EvidenceError("SARIF results 数量无效")
        for result in results:
            if not isinstance(result, dict):
                raise EvidenceError("SARIF result 必须为对象")
            rule_id = result.get("ruleId")
            rule = metadata.get(rule_id, {})
            vuln_class = rule_id.removeprefix("shannon/") if isinstance(rule_id, str) else None
            if vuln_class not in _TYPES:
                properties = rule.get("properties") if isinstance(rule, dict) else None
                vuln_class = properties.get("vulnerabilityClass") if isinstance(properties, dict) else None
            if vuln_class not in _TYPES:
                raise EvidenceError("SARIF rule 无已支持的 Shannon 漏洞类别")
            severity = _SEVERITIES.get(result.get("level"))
            props = result.get("properties") if isinstance(result.get("properties"), dict) else {}
            native_severity = props.get("severity")
            if isinstance(native_severity, str) and native_severity.lower() in _NAMED_SEVERITIES:
                severity = _NAMED_SEVERITIES[native_severity.lower()]
            message = result.get("message")
            if severity is None or not isinstance(message, dict) or not isinstance(message.get("text"), str) or not message["text"].strip():
                raise EvidenceError("SARIF 缺少有效的严重度或 message.text")
            code_file, line, provenance = _location(result.get("locations", []))
            if code_file is None:
                # Compatible intake for a documented fall-back to an HTTP endpoint;
                # only an explicit source-code metadata field may supply this file.
                code_file, line, provenance = _location(props)
            if code_file is None:
                raise EvidenceError("finding 无源码文件；保留原始报告，不伪造源码映射")
            safe_relative(code_file)
            if line is not None and (type(line) is not int or not 1 <= line <= 10_000_000):
                raise EvidenceError("源码行号无效")
            if not code_file.lower().endswith((".py", ".js", ".jsx", ".ts", ".tsx", ".php", ".go", ".java",
                                               ".cs", ".rb", ".vue", ".html", ".jinja", ".j2", ".yaml", ".yml",
                                               ".json", ".sql", ".kt", ".swift")):
                raise EvidenceError("仅允许明确可归属源码的文件，不将 HTTP 入口点当作源码")
            raw = json.dumps(redacted_output(result), ensure_ascii=True)
            if len(raw.encode()) > 2 * 1024 * 1024:
                raise EvidenceError("单项 SARIF 超过 2MiB")
            endpoint = _endpoint(result)
            fingerprint = hashlib.sha256(json.dumps({
                "ruleId": rule_id, "message": message["text"], "codeFile": code_file,
                "line": line, "endpoint": endpoint,
            }, ensure_ascii=True, sort_keys=True).encode()).hexdigest()
            if fingerprint in seen:
                raise EvidenceError("重复 finding，拒绝静默覆盖")
            seen.add(fingerprint)
            tags = [_TYPES[vuln_class], "Shannon", "exploited"]
            review = {"required": True, "independent_poc_replay": "not_performed"}
            record = {
                "title": message["text"].strip()[:500], "severity": severity, "vuln_type": _TYPES[vuln_class],
                "affected_url": endpoint, "parameter": _parameter(result),
                "description": str(redacted_output(_description(rule, result)))[:20000],
                "reproduction": raw, "evidence": raw,
                "remediation": "人工复核源码定位和复现证据后修复；报告不代替独立 PoC 验证。",
                "status": "open", "source": "shannon", "fingerprint": fingerprint,
                "code_file": code_file, "line": str(line) if line is not None else None,
                "security_summary": {"tags": tags, "overview": "SARIF projection; human verification required.",
                                      "primary_location": {"issue_location": {"component": code_file, "line": line}},
                                      "raw_sarif": raw, "location_provenance": provenance},
                "execution": {"engine": "shannon", "phase": "reporting", "confirmation_status": "reported_exploited",
                              "static_analysis": {"status": "imported", "cwe": props.get("cwe")},
                              "dynamic": {"controller": "Shannon", "run_mode": "dynamic", "phase": "reporting"}},
                "vulnerability": {"title": message["text"], "severity": severity,
                                   "location": {"file_path": code_file, "line": line}, "tags": tags},
                "review": review, "observation": {"file_path": code_file, "startLine": line},
            }
            records.append(record)
    if len(records) > 1000:
        raise EvidenceError("漏洞总量超过 1000")
    return records


def collect_report(root: Path, *, cached_status: dict | None = None,
                   verified_workspace: str | None = None,
                   status_path: Path | None = None) -> tuple[dict[str, str], list[dict], dict]:
    paths: dict[str, str] = {}
    manifest: dict[str, Any] = {}
    for kind, relative in _DELIVERABLES.items():
        path = file_within(root, relative)
        if path is None:
            continue
        limit = 100 * 1024 * 1024 if kind == "pdf" else 32 * 1024 * 1024
        size = path.stat().st_size
        if size > limit:
            raise EvidenceError(f"{kind} 超过交付物预算")
        paths[kind] = relative
        manifest[relative] = {"bytes": size, "sha256": sha256_file(path), "media_type": media_type(kind)}
    if status_path is not None:
        # The trusted controller-root snapshot is the sole source of its hash.
        # It is copied only after all other evidence validates successfully.
        file_hash = manifest.pop(_DELIVERABLES["status"], None)
        paths.pop("status", None)
        manifest[".controller/shannon-status.json"] = {"bytes": status_path.stat().st_size,
                                     "sha256": sha256_file(status_path), "media_type": media_type("status")}
        paths["status"] = ".controller/shannon-status.json"
    status = cached_status if cached_status is not None else read_status(root)
    if verified_workspace and status.get("workspace") != verified_workspace:
        raise EvidenceError("交付物 workspace 与当前任务不一致")
    findings = parse_sarif(read_json(file_within(root, paths["sarif"]), 32 * 1024 * 1024)) if "sarif" in paths else []
    manifest["schema"] = {"value": "shannon-evidence/v1"}
    manifest["proof_coverage"] = {
        "status": status.get("status"), "exploited_findings": len(findings),
        "exploit_sarif_sha256": manifest.get("report.sarif", {}).get("sha256"),
        "blocking_observation_retained": True, "classification": "report-based-projected",
        "independent_replay": "not_performed",
    }
    return paths, findings, manifest


def media_type(kind: str) -> str:
    return {"markdown": "text/markdown; charset=utf-8", "pdf": "application/pdf",
            "sarif": "application/sarif+json", "status": "application/json",
            "session": "application/json", "manifest": "application/json"}.get(kind, "application/octet-stream")
