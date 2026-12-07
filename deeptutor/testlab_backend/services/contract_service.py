"""Preserve OpenAPI revisions and turn oasdiff findings into an explicit gate."""

import hashlib
import json
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.config.settings import settings
from deeptutor.testlab_backend.models.api_contract import APIContractApproval, APISpecVersion
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.services.subprocess_utils import (
    ToolExecutionError,
    command_setting,
    is_docker_command,
    container_command,
    container_path,
    run_tool,
)


class ContractGateError(RuntimeError):
    def __init__(self, message: str, report: dict[str, Any]) -> None:
        super().__init__(message)
        self.report = report


def spec_content_hash(spec: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(spec, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


LEVELS = {1: "INFO", 2: "WARN", 3: "ERR", "1": "INFO", "2": "WARN", "3": "ERR"}
METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}


def _lines(report: Any) -> list[dict[str, Any]]:
    """Consume the pinned oasdiff JSON array, never guess severity containers."""
    if isinstance(report, list):
        return [row for item in report for row in _lines(item)]
    if not isinstance(report, dict) or set(report).difference({
        "id", "text", "comment", "level", "operation", "operationId", "path", "section",
        "fingerprint", "attributes", "disclaimers", "sharedSchema", "baseSource", "revisionSource",
    }):
        raise ToolExecutionError("oasdiff 必须是已知字段的变更对象数组")
    level = report["level"]
    if isinstance(level, bool) or not isinstance(level, (int, str)):
        raise ToolExecutionError("oasdiff 严重级别不可识别，已阻断")
    normalized = LEVELS.get(level, level.upper() if isinstance(level, str) else str(level))
    if normalized not in {"ERR", "WARN", "INFO"}:
        raise ToolExecutionError("oasdiff 包含未知严重级别，已阻断")
    if not isinstance(report.get("id"), str) or not report["id"].strip():
        raise ToolExecutionError("oasdiff 变更缺少稳定规则 ID，已阻断")
    text = report.get("text") or ""
    if not isinstance(text, str):
        raise ToolExecutionError("oasdiff 变更说明类型不可识别，已阻断")
    operation, path = report.get("operation"), report.get("path")
    if operation is not None or path is not None:
        if operation not in METHODS or not isinstance(path, str) or not path.startswith("/"):
            raise ToolExecutionError("oasdiff 操作位置不完整，不能恢复审批范围")
        scope = f"{operation} {path}"
    else:
        scope = f"components:{report.get('section', 'unspecified')}"
    result: dict[str, Any] = {
        "id": report["id"], "level": normalized, "message": text[:2000],
        "scope": scope, "fingerprint": str(report.get("fingerprint") or ""),
        "section": str(report.get("section") or ""),
        "attributes": report.get("attributes") or {},
    }
    result["change_key"] = spec_content_hash({
        "id": result["id"], "scope": scope, "fingerprint": result["fingerprint"],
    })
    return [result]


def parse_oasdiff_output(text: str) -> list[dict[str, str]]:
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ToolExecutionError("oasdiff 输出不是合法 JSON，不能放行") from exc
    changes = _lines(payload)
    if not changes and payload != []:
        raise ToolExecutionError("oasdiff JSON 缺少可识别的变更结构，不能按无变更处理")
    return changes


def change_scope(change: dict[str, Any]) -> str:
    """Prefer native structured locations; never infer global-enterprising authorization."""
    if change.get("scope"):
        return str(change["scope"])
    methods_paths = re.findall(r"\b(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+(/\S*)", change.get("message", ""), flags=re.I)
    return f"{methods_paths[0][0].upper()} {methods_paths[0][1].rstrip(':,.')}" if methods_paths else "components:unspecified"


def approval_scopes(changes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Produce exact, per-change approval requirements instead of a global ignore."""
    grouped: dict[str, dict[str, Any]] = {}
    for change in changes:
        if change["level"] != "ERR":
            continue
        scope = change_scope(change)
        key = str(change.get("change_key") or spec_content_hash({
            "id": change["id"], "scope": scope, "fingerprint": change.get("fingerprint", ""),
        }))
        entry = grouped.setdefault(key, {"change_key": key, "operation": scope, "scope": scope,
                                         "level": "ERR", "changes": []})
        entry["changes"].append({"id": change["id"], "message": change["message"]})
    return list(grouped.values())


def operation_changes(changes: list[dict[str, str]]) -> dict[str, list[dict[str, str]]]:
    grouped: dict[str, list[dict[str, str]]] = {}
    for change in changes:
        for scope in [change_scope(change)]:
            grouped.setdefault(scope, []).append(change)
    return grouped


class ContractService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def prepare(
        self,
        project_id: UUID,
        user_id: UUID,
        spec: dict[str, Any],
        *,
        source: str = "openapi",
        conversion_confirmed: bool = False,
        approvals: list[dict[str, Any]] | None = None,
    ) -> tuple[APISpecVersion, dict[str, Any]]:
        content_hash = spec_content_hash(spec)
        import_id = uuid4()
        # Serialize comparison and confirmation on PostgreSQL. MySQL/SQLite cannot
        # emulate FOR UPDATE; production uses a real row lock, never a metadata flag.
        await self.db.execute(
            select(Project.id).where(Project.id == project_id).with_for_update()
        )
        if source == "llm" and not conversion_confirmed:
            version = APISpecVersion(
                project_id=project_id, content_hash=content_hash, spec=spec,
                source=source, state="draft", import_id=import_id, created_by=user_id,
            )
            report = {"status": "review_required", "base_version_id": None}
            version.contract_check = report
            self.db.add(version)
            await self.db.flush()
            raise ContractGateError("LLM 转换稿尚未明确确认，不能作为契约基线", report)
        confirmed = (await self.db.execute(select(APISpecVersion).where(
            APISpecVersion.project_id == project_id,
            APISpecVersion.state == "confirmed",
        ).order_by(APISpecVersion.created_at.desc()))).scalars().all()
        # Project row lock establishes a linear confirmation sequence, but
        # timestamps can tie in PostgreSQL. Walk the persisted parent links to
        # find the head; an unrelated or corrupt chain fails closed.
        confirmed_by_id = {str(item.id): item for item in confirmed}
        claimed_parent_ids = {
            str((item.contract_check or {}).get("base_version_id"))
            for item in confirmed if (item.contract_check or {}).get("base_version_id")
        }
        if any((item.contract_check or {}).get("base_version_id") in confirmed_by_id
               and confirmed_by_id[str((item.contract_check or {})["base_version_id"])].created_at > item.created_at
               for item in confirmed):
            raise ContractGateError("确认基线链的时间顺序异常，不能猜测最新版本", {
                "status": "error", "error": "基线链逆序", "base_version_id": None,
            })
        heads = [item for item in confirmed if str(item.id) not in claimed_parent_ids]
        if len(heads) > 1:
            raise ContractGateError("存在多个互不衔接的确认基线，需要人工处理后再导入", {
                "status": "error", "error": "契约基线链有多个头部，不能猜测最新版本",
                "base_version_id": None,
            })
        if heads:
            baseline = heads[0]
        else:
            if confirmed:
                raise ContractGateError("没有可确认的契约基线链头部", {
                    "status": "error", "error": "基线链没有头部，请人工核对历史规格", "base_version_id": None,
                })
            baseline = None
        if baseline is None:
            version = APISpecVersion(
                project_id=project_id, content_hash=content_hash, spec=spec,
                source=source, state="draft", import_id=import_id, created_by=user_id,
            )
            self.db.add(version)
            await self.db.flush()
            report = {"status": "baseline", "base_version_id": None, "counts": {"ERR": 0, "WARN": 0, "INFO": 0}, "changes": []}
            version.state = "confirmed"
            version.contract_check = report
            await self.db.flush()
            return version, report
        if baseline.content_hash == content_hash:
            report = {"status": "unchanged", "base_version_id": str(baseline.id),
                      "revision_version_id": str(baseline.id),
                      "counts": {"ERR": 0, "WARN": 0, "INFO": 0}, "changes": []}
            return baseline, report
        version = APISpecVersion(
            project_id=project_id, content_hash=content_hash, spec=spec,
            source=source, state="draft", import_id=import_id, created_by=user_id,
        )
        self.db.add(version)
        await self.db.flush()
        report: dict[str, Any] = {"base_version_id": str(baseline.id),
                                  "revision_version_id": str(version.id),
                                  "import_id": str(import_id)}
        try:
            report.update(await compare_specs(baseline.spec, spec, settings.oasdiff_command))
            report["approved_changes"] = []
            report["operation_changes"] = operation_changes(report["changes"])
            required = approval_scopes(report["changes"])
            unknown_keys = {str(item.get("change_key", "")) for item in approvals or []} - {
                change["change_key"] for change in required
            }
            if unknown_keys:
                raise ValueError("审批包含不属于本次破坏性变更的 change_key")
            report["approval_scopes"] = required
            approvals_by_key: dict[str, Any] = {}
            for item in approvals or []:
                key = str(item.get("change_key", ""))
                if not key:
                    operation = str(item.get("operation", "")).upper()
                    matches = [change for change in required if change["operation"].upper() == operation]
                    if len(matches) != 1:
                        continue
                    key = matches[0]["change_key"]
                if key in approvals_by_key:
                    raise ValueError("同一破坏性变更不能重复提交审批记录")
                approvals_by_key[key] = item
            approved_objects: list[APIContractApproval] = []
            for required_change in required:
                approval = approvals_by_key.get(required_change["change_key"])
                if not approval:
                    raise ValueError("发现破坏性变更，必须逐条填写限时审批理由")
                reason = str(approval.get("reason", "")).strip()
                if len(reason) < 10 or len(reason) > 2000:
                    raise ValueError("破坏性变更审批理由须为 10 至 2000 个字符")
                expires_at = approval.get("expires_at")
                if isinstance(expires_at, str):
                    expires_at = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
                if not isinstance(expires_at, datetime) or expires_at.tzinfo is None:
                    raise ValueError("破坏性变更审批必须填写带时区的有效期")
                now = datetime.now(timezone.utc)
                if expires_at <= now:
                    raise ValueError("破坏性变更审批已过期")
                if expires_at > now + timedelta(days=30):
                    raise ValueError("破坏性变更审批有效期不得超过 30 天")
                approved_objects.append(APIContractApproval(
                    project_id=project_id, spec_hash=content_hash,
                    operation=required_change["operation"], change_key=required_change["change_key"],
                    base_version_id=baseline.id, revision_version_id=version.id,
                    reason=reason, approved_by=user_id, expires_at=expires_at,
                ))
                report["approved_changes"].append(required_change["change_key"])
            report["status"] = "approved" if approved_objects else "reviewed"
            self.db.add_all(approved_objects)
            version.contract_check = report
            version.state = "confirmed"
            await self.db.flush()
            await self.db.refresh(version)
            report["revision_version_id"] = str(version.id)
            version.contract_check = {**report}
            await self.db.flush()
            return version, report
        except (ToolExecutionError, ValueError, TypeError) as exc:
            # Discard any partially constructed approvals; only the blocked revision
            # is retained for later diagnosis, never an incomplete authorization.
            await self.db.rollback()
            report.pop("revision_version_id", None)
            report["status"] = "error" if isinstance(exc, ToolExecutionError) else "blocked"
            report["error"] = str(exc)
            blocked = APISpecVersion(
                project_id=project_id, content_hash=content_hash, spec=spec,
                source=source, state="blocked", import_id=import_id,
                contract_check=report, created_by=user_id,
            )
            self.db.add(blocked)
            await self.db.flush()
            raise ContractGateError(f"契约检查未放行：{exc}", report) from exc


async def compare_specs(base: dict, revision: dict, command: list[str] | None = None) -> dict[str, Any]:
    """Run a network-isolated comparison. Exterior refs are deliberately disabled."""
    # A configured native test binary is allowed as an explicit local command;
    # the production default remains the network-isolated pinned Docker image.
    configured = command or command_setting("oasdiff_command")
    if not configured:
        raise ToolExecutionError("契约检查工具未配置，已阻断新版本导入")
    tool_version = next((part for part in configured if "oasdiff" in part), "unknown")
    with tempfile.TemporaryDirectory(prefix="testlab-contract-") as raw_dir:
        directory = Path(raw_dir)
        (directory / "base.json").write_text(json.dumps(base, ensure_ascii=False), encoding="utf-8")
        (directory / "revision.json").write_text(json.dumps(revision, ensure_ascii=False), encoding="utf-8")
        args = container_command(configured, directory, network="none")
        command_line_path = lambda target: container_path(target, directory)  # noqa: E731
        command_line = [*args, "changelog", command_line_path(directory / "base.json"),
                        command_line_path(directory / "revision.json"),
                        "--format", "json", "--allow-external-refs=false", "--fail-on", "INFO"]
        result = await run_tool(command_line, directory, settings.oasdiff_timeout_seconds)
        # With --fail-on INFO, 1 is a valid findings verdict; >1 is operational failure.
        if result.returncode not in (0, 1):
            raise ToolExecutionError(f"oasdiff 执行失败(exit {result.returncode})：{result.stderr[-1200:]}")
        if not result.stdout.strip():
            raise ToolExecutionError("oasdiff 未返回 JSON，不能按无变更处理")
        changes = parse_oasdiff_output(result.stdout)
        counts = {level: sum(change["level"] == level for change in changes) for level in ("ERR", "WARN", "INFO")}
        if result.returncode == 1 and not changes:
            raise ToolExecutionError(f"oasdiff 执行失败(exit {result.returncode})：{result.stderr[-1200:]}")
        return {
            "tool": "oasdiff", "tool_version": tool_version,
            "external_refs": "disabled", "returncode": result.returncode,
            "changes": changes, "counts": counts, "raw": changes,
            "stderr": result.stderr[-2000:],
        }
