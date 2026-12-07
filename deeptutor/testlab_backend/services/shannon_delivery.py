"""Persistent Shannon lifecycle on the existing three Pentest tables."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import uuid
from typing import Any, Iterator

from sqlalchemy import func, select
from sqlalchemy.ext.mutable import MutableDict

from deeptutor.engines.shannon.runner import minimal_environment
from deeptutor.engines.shannon.source_import import import_source, verify_imported_source
from deeptutor.runtime.home import get_runtime_home
from deeptutor.testlab_backend.models.pentest import Pentest, PentestReport, PentestVulnerability
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.repositories.pentest_repo import PentestReportRepository, PentestRepository
from deeptutor.testlab_backend.security.permissions import PROJECT_ROLE_OWNER, ROLE_ADMIN, can_edit_project, can_view_project, user_project_role

from . import shannon_secrets
from .shannon_contract import (
    AuthConfig, CreateShannonRequest, ProviderMetadata, ShannonCredentialRequest, ShannonError,
    ShannonModelRequest, authentication_payload, command_arguments, configuration_document, fingerprint, model_document,
    validate_target_url,
)
from .shannon_results import EvidenceError, collect_report, file_within, media_type, read_status, verify_source_location
from .shannon_runtime import ShannonRuntime, read_task_manifest

ENGINE = "shannon"
_TERMINAL = {"completed", "partial", "failed", "stopped"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def read_config(task: Pentest) -> dict:
    return task.scan_config if isinstance(task.scan_config, dict) else {}


def update_config(task: Pentest, document: dict) -> None:
    # Whole-top-level replacement: reliable even when callers choose JSONB rather
    # than MutableJSON. The model's MutableDict below also covers nested changes.
    task.scan_config = dict(document)


def is_shannon(task: Pentest) -> bool:
    return read_config(task).get("engine") == ENGINE


def source_metadata(document: dict) -> dict | None:
    source = document.get("source")
    return {key: value for key, value in source.items() if key != "path"} if isinstance(source, dict) else None


def controlled_input_hash(document: dict) -> str:
    return fingerprint({
        "target": document.get("target"), "source_ref": document.get("source_ref"),
        "git_ref": document.get("git_ref"), "source": source_metadata(document),
        "auth": document.get("auth"), "credential": document.get("credential"),
        "model": document.get("model"), "agentic_sast": document.get("agentic_sast"),
        "blind_ssrf_proposal": document.get("blind_ssrf_proposal"),
    })


class ShannonEngine:
    """A synchronous request runs the CLI; no detached task owns its DB session."""

    def __init__(self, db, *, workspace_root: Path | None = None, import_root: Path | None = None,
                 runtime: ShannonRuntime | None = None) -> None:
        self.db = db
        self.workspace = workspace_root or get_runtime_home() / "data" / "shannon" / "workspaces"
        self.imports = import_root or get_runtime_home() / "data" / "shannon" / "imports"
        self.runtime = runtime or ShannonRuntime()

    async def project(self, identifier: str) -> Project:
        row = (await self.db.execute(select(Project).where(Project.identifier == identifier))).scalar_one_or_none()
        if row is None:
            raise ShannonError("项目不存在")
        return row

    async def authorize(self, user: User, project: Project, *, write: bool = False, owner: bool = False) -> None:
        if owner:
            allowed = user.role == ROLE_ADMIN or await user_project_role(self.db, user.id, project.id) == PROJECT_ROLE_OWNER
        elif write:
            allowed = await can_edit_project(self.db, user, project.id)
        else:
            allowed = await can_view_project(self.db, user, project.id)
        if not allowed:
            raise PermissionError("无权执行该项目 Shannon 操作")

    async def task(self, project: Project, task_id: str) -> Pentest:
        try:
            identity = uuid.UUID(task_id)
        except ValueError as exc:
            raise ShannonError("任务 UUID 无效") from exc
        task = await self.db.get(Pentest, identity)
        if task is None or task.project_id != project.id or not is_shannon(task):
            raise ShannonError("任务不存在或并非 Shannon 任务")
        return task

    def _owner(self, task: Pentest) -> str:
        owner = read_config(task).get("owner_id")
        if not owner:
            raise ShannonError("任务缺少稳定的凭据 owner，拒绝读取任意当前用户密钥")
        return owner

    @staticmethod
    def _input_revision(document: dict) -> int:
        return document.get("input_revision", 0)

    @staticmethod
    def _bump(document: dict) -> None:
        document["input_revision"] = ShannonEngine._input_revision(document) + 1
        document["phase"] = "configuration"
        for key in ("prepared_hash", "config_sha256"):
            document.pop(key, None)

    @staticmethod
    def require_generation(task: Pentest, expected: str) -> None:
        if not expected or expected != str(ShannonEngine._input_revision(read_config(task))):
            raise ShannonError("配置代次已变化或缺失；请重新读取任务后审核再操作")

    async def create(self, user: User, project: Project, request: CreateShannonRequest) -> Pentest:
        await self.authorize(user, project, write=True)
        data = {
            "engine": ENGINE, "contract": "testlab-shannon/v1", "phase": "configuration",
            "target": request.target_url, "source_ref": request.source_ref, "git_ref": request.git_ref,
            "auth": request.auth.model_dump() if request.auth else None,
            "owner_id": str(user.id), "input_revision": 0,
            "authorization": {"by": str(user.id), "at": utc_now(), "environment": request.environment_label},
            "agentic_sast": request.agentic_sast,
            "blind_ssrf_proposal": request.blind_ssrf_patterns,
            "review": {"required": True, "status": "pending", "independent_poc_replay": "not_performed"},
            "trace": {"generation_id": request.generation_id, "test_generation_id": request.test_generation_id,
                      "langgraph_thread_id": request.langgraph_thread_id, "business_id": request.business_id},
        }
        repository = PentestRepository(self.db)
        task = await repository.create(project_id=project.id, name=request.name, description=request.description,
            target=request.target_url, identifier=await repository.get_next_identifier(project.id),
            status="pending", scan_config=data, generated_by_agent=ENGINE)
        await self.db.flush()
        return task

    def out(self, task: Pentest) -> dict:
        data = read_config(task)
        credentials = [data.get("credential"), (data.get("model") or {}).get("credential")]
        delivery = data.get("delivery") or {}
        return {
            "id": str(task.id), "identifier": task.identifier, "name": task.name,
            "description": task.description, "target_url": task.target, "status": task.status,
            "phase": data.get("phase"), "input_revision": self._input_revision(data),
            "workspace": data.get("workspace"), "workflow_id": data.get("workflow_id"),
            "source": source_metadata(data), "source_aware": True,
            "credential_configured": all(value is not None for value in credentials[:1]) if not data.get("auth") else credentials[0] is not None,
            "model_configured": bool((data.get("model") or {}).get("credential")),
            "generation_ids": data.get("trace") or {},
            "started_at": data.get("started_at"), "ended_at": data.get("ended_at"),
            "elapsed_ms": data.get("elapsed_ms"), "partial_reasons": data.get("partial_reasons", []),
            "blind_ssrf_approved": bool(data.get("blind_ssrf_approval")),
            "total_vulnerabilities": task.total_vulnerabilities,
            "critical_count": task.critical_count, "high_count": task.high_count, "medium_count": task.medium_count,
            "low_count": task.low_count, "info_count": task.info_count,
            "review": data.get("review", {}), "delivery": delivery,
            "failure": {"code": data.get("error_code"), "message": data.get("error")} if data.get("error") else None,
            "created_at": iso(task.created_at), "updated_at": iso(task.updated_at),
        }

    async def list(self, project: Project, page: int, page_size: int, search: str | None = None) -> dict:
        query = select(Pentest).where(Pentest.project_id == project.id)
        rows = (await self.db.execute(query.order_by(Pentest.created_at.desc()))).scalars().all()
        selected = [row for row in rows if is_shannon(row) and (not search or search.lower() in
                    f"{row.name} {row.identifier} {row.target}".lower())]
        offset = (page - 1) * page_size
        return {"items": [self.out(row) for row in selected[offset:offset + page_size]],
                "total": len(selected), "page": page, "page_size": page_size}

    async def bind_credentials(self, user: User, task: Pentest, request: ShannonCredentialRequest,
                               expected_generation: str) -> dict:
        await self.authorize(user, await self.db.get(Project, task.project_id), owner=True)
        self.require_generation(task, expected_generation)
        data = dict(read_config(task))
        if task.status != "pending" or data.get("phase") not in {"configuration", "ready"}:
            raise ShannonError("只能修改尚未执行的配置")
        if not isinstance(data.get("auth"), dict):
            raise ShannonError("先手写出显式表单身份，再绑定 target secret")
        if request.credential_id:
            if not request.generation or not request.expected_fingerprint:
                raise ShannonError("复用凭据必须显式给出 generation 与密码 fingerprint")
            metadata = shannon_secrets.select_generation(self._owner(task), request.credential_id,
                                                         request.generation, request.expected_fingerprint)
            if metadata["kind"] != "form":
                raise ShannonError("模型凭据不能用于靶标表单")
        else:
            metadata = shannon_secrets.put(self._owner(task), uuid.uuid4().hex, uuid.uuid4().hex,
                {key.removeprefix("$"): value for key, value in (request.fields or {}).items()}, kind="form")
        data["credential"] = {key: metadata[key] for key in ("secret_id", "generation", "kind", "fingerprints")}
        self._bump(data)
        update_config(task, data)
        await self.db.flush()
        await self.db.refresh(task)
        return {"task": self.out(task), "credential": {key: value for key, value in metadata.items() if key != "values"}}

    async def bind_model(self, user: User, task: Pentest, request: ShannonModelRequest,
                         expected_generation: str) -> dict:
        await self.authorize(user, await self.db.get(Project, task.project_id), owner=True)
        self.require_generation(task, expected_generation)
        data = dict(read_config(task))
        if task.status != "pending" or data.get("phase") not in {"configuration", "ready"}:
            raise ShannonError("已运行任务不可替换模型")
        if request.credential_id:
            if not request.generation or not request.expected_fingerprint:
                raise ShannonError("引用模型凭据必须有 generation 与 api_key fingerprint")
            metadata = shannon_secrets.select_generation(self._owner(task), request.credential_id,
                request.generation, request.expected_fingerprint)
            if metadata["kind"] != "provider":
                raise ShannonError("表单凭据不能替代模型 key")
        else:
            metadata = shannon_secrets.put(self._owner(task), uuid.uuid4().hex, uuid.uuid4().hex,
                                           {"api_key": request.api_key}, kind="provider")
        data["model"] = {"provider": request.provider.model_dump(),
                         "credential": {key: metadata[key] for key in ("secret_id", "generation", "kind", "fingerprints")}}
        self._bump(data)
        update_config(task, data)
        await self.db.flush()
        await self.db.refresh(task)
        return {"task": self.out(task), "credential": {key: value for key, value in metadata.items() if key != "values"}}

    async def review_blind_ssrf(self, user: User, task: Pentest, *, expected_generation: str,
                                operator_confirmed: bool = False) -> Pentest:
        await self.authorize(user, await self.db.get(Project, task.project_id), owner=True)
        self.require_generation(task, expected_generation)
        data = dict(read_config(task))
        patterns = data.get("blind_ssrf_proposal")
        if not patterns or not operator_confirmed:
            raise ShannonError("blind SSRF 放宽需 owner/admin 审阅每一项后明确确认")
        data["blind_ssrf_approval"] = {"patterns": patterns, "by": str(user.id), "at": utc_now()}
        self._bump(data)
        update_config(task, data)
        await self.db.flush()
        await self.db.refresh(task)
        return task

    def source_root(self, task: Pentest) -> Path:
        raw = os.environ.get("TESTLAB_SHANNON_SOURCE_ROOTS", "[]")
        try:
            candidates = json.loads(raw)
            if not isinstance(candidates, list) or not all(isinstance(item, str) and item for item in candidates):
                raise ValueError
            roots = [Path(item).resolve(strict=True) for item in candidates]
        except (json.JSONDecodeError, TypeError, OSError, ValueError) as exc:
            raise ShannonError("管理员必须登记存在的受信任源码暂存区 JSON 数组") from exc
        ref = read_config(task).get("source_ref", "")
        if not isinstance(ref, str) or not Path(ref).is_absolute() or "\x00" in ref:
            raise ShannonError("source_ref 必须是登记的 POSIX/原生绝对本地 Git 根目录")
        resolved = Path(ref).resolve(strict=True)
        if not any(resolved == root for root in roots):
            raise ShannonError("source_ref 必须精确等于登记的源码根目录，拒绝任意子目录")
        return resolved

    def directories(self, task: Pentest) -> tuple[Path, Path]:
        if not isinstance(task.id, uuid.UUID):
            raise ShannonError("持久化任务必须有 UUID")
        base = self.workspace.resolve() / task.id.hex / "run"
        delivery = base / "workspaces" / task.id.hex
        private = self.workspace.resolve() / task.id.hex / "private"
        for path in (base, private):
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(path, stat.S_IRWXU)
            if path.is_symlink():
                raise ShannonError("任务目录不能是链接")
        if delivery.is_symlink():
            raise ShannonError("Shannon 交付物目录不能是链接")
        delivery.mkdir(parents=True, exist_ok=True, mode=0o700)
        return base, private

    def _delivery(self, base: Path, task_id: str) -> Path:
        directory = base / "workspaces" / task_id
        if directory.is_symlink() or not directory.is_dir():
            raise EvidenceError("Shannon 实际 workspace 缺失或类型被拒绝")
        return directory

    @contextmanager
    def _reference(self, owner: str, credential: dict, field: str) -> Iterator[str]:
        primary = "password" if credential["kind"] == "form" else "api_key"
        expected = credential["fingerprints"].get(field) if field != primary else credential["fingerprints"][primary]
        if not expected:
            raise ShannonError("所选 generation 未登记对应字段的指纹，拒绝隐式替代主字段验证")
        value = shannon_secrets.read(owner, credential["secret_id"], credential["generation"],
                                     field, expected)
        try:
            yield value
        finally:
            # Python cannot guarantee immediate memory erasure. Secrets are never
            # persisted by this context or included in output/manifests.
            del value

    def _configured_hash(self, task: Pentest) -> str:
        model = read_config(task).get("model")
        if not model:
            raise ShannonError("缺少模型元数据及所属 owner 的模型 key")
        provider = ProviderMetadata.model_validate(model["provider"])
        return fingerprint({"input": controlled_input_hash(read_config(task)),
                            "model_document": model_document(provider)})

    async def prepare(self, user: User, task: Pentest, *, expected_generation: str,
                      operator_approved: bool = False) -> Pentest:
        await self.authorize(user, await self.db.get(Project, task.project_id), owner=True)
        self.require_generation(task, expected_generation)
        data = dict(read_config(task))
        if task.status != "pending" or data.get("phase") not in {"configuration", "ready"}:
            raise ShannonError("只能准备未执行的 pending 任务")
        if not operator_approved:
            raise ShannonError("prepare 需要确认固定源码和 localhost 授权；不是在线目标探测")
        if data.get("blind_ssrf_proposal") and not data.get("blind_ssrf_approval"):
            raise ShannonError("blind SSRF 放宽尚未执行前审阅，拒绝自动批准")
        base, private = self.directories(task)
        if not data.get("source"):
            snapshot = await asyncio.to_thread(import_source, self.source_root(task), self.imports, git_ref=data["git_ref"])
            data["source"] = snapshot
            update_config(task, data)
        verify_imported_source(Path(data["source"]["path"]), data["source"])
        configuration: dict[str, Any] | None = None
        if data.get("auth"):
            if not data.get("credential"):
                raise ShannonError("表单测试必须先绑定当前 owner 的凭据 generation")
            credential = data["credential"]
            with self._reference(self._owner(task), credential, "password") as password:
                totp = None
                if "totp" in credential["fingerprints"]:
                    with self._reference(self._owner(task), credential, "totp") as secret:
                        totp = secret
                authentication = authentication_payload(AuthConfig.model_validate(data["auth"]), password=password, totp=totp)
            configuration = authentication
        document = configuration_document(target_url=task.target, agentic_sast=data["agentic_sast"],
            blind_patterns=data["blind_ssrf_proposal"] if data.get("blind_ssrf_approval") else None,
            authentication=configuration)
        # Never leave the old plaintext config after a failed binding change.
        for filename in ("config.yaml", "models.json"):
            existing = private / filename
            if existing.exists() and existing.is_symlink():
                raise ShannonError("私有配置文件不允许是链接")
            existing.unlink(missing_ok=True)
        self._exclusive_text(private / "models.json", model_document(ProviderMetadata.model_validate(data["model"]["provider"])))
        config_path = private / "config.yaml"
        self._exclusive_text(config_path, document)
        data["config_sha256"] = hashlib.sha256(config_path.read_bytes()).hexdigest()
        data["prepared_hash"] = self._configured_hash(task)
        data["phase"] = "ready"
        data["config_path"] = str(config_path)
        data["workspace"] = task.id.hex
        update_config(task, data)
        await self.db.flush()
        await self.db.refresh(task)
        return task

    def _exclusive_text(self, path: Path, value: str) -> None:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(value)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)

    def _public_environment(self, task: Pentest) -> dict[str, str]:
        names = ("SystemRoot", "USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "PATH", "TESTLAB_SHANNON_HOME")
        return {name: os.environ[name] for name in names if os.environ.get(name)} | {"CI": "1", "NO_COLOR": "1"}

    async def run(self, user: User, task: Pentest, *, expected_generation: str) -> Pentest:
        await self.authorize(user, await self.db.get(Project, task.project_id), owner=True)
        self.require_generation(task, expected_generation)
        data = dict(read_config(task))
        if task.status != "pending" or data.get("phase") != "ready":
            raise ShannonError("任务未准备或已执行")
        if data.get("prepared_hash") != self._configured_hash(task):
            raise ShannonError("配置在准备之后已变化，必须重新 prepare")
        base, private = self.directories(task)
        verify_imported_source(Path(data["source"]["path"]), data["source"])
        config_path = private / "config.yaml"
        if hashlib.sha256(config_path.read_bytes()).hexdigest() != data["config_sha256"]:
            raise ShannonError("运行前私有配置 hash 已变化，拒绝覆盖")
        execution_id = uuid.uuid4().hex
        data.update({"phase": "running", "started_at": utc_now(), "execution_id": execution_id})
        task.status = "running"
        update_config(task, data)
        await self.db.commit()
        await self.db.refresh(task)
        try:
            model = data["model"]
            provider = ProviderMetadata.model_validate(model["provider"])
            args = command_arguments(task.target, Path(data["source"]["path"]), task.id.hex,
                                     config_path, private / "models.json")
            with self._reference(self._owner(task), model["credential"], "api_key") as model_key:
                env = minimal_environment(api_key=model_key, model=f"{provider.provider_id}:{provider.model_id}")
                observations = self.runtime.execute(base, task.id.hex, args, env=env,
                    export_env=self._public_environment(task), execution_id=execution_id,
                    input_hash=data["prepared_hash"])
                async for _ in observations:
                    pass
            terminal_manifest = base / "workspaces" / task.id.hex / ".shannon" / "deliverables" / "task-adapter.json"
            terminal_ready = terminal_manifest.is_file() and not terminal_manifest.is_symlink()
        except (Exception, asyncio.CancelledError) as exc:
            interrupted = isinstance(exc, asyncio.CancelledError)
            current = dict(read_config(task))
            current.update({
                "phase": "interrupted" if interrupted else "execution-failed",
                "error_code": "run_interrupted" if interrupted else "execution_error",
                "error": "控制器中断；须显式 reconcile，不得自动判定完成或零漏洞"
                    if interrupted else f"执行未取得最终报告：{type(exc).__name__}: {str(exc)[:500]}",
                "ended_at": utc_now(),
                "terminal_stage": "unknown",
            })
            task.status = "running" if interrupted else "failed"
            update_config(task, current)
            await self.db.commit()
            await self.db.refresh(task)
            if interrupted:
                raise
            return task
        finally:
            # Once the CLI has returned, even an interrupted controller must not
            # leave plaintext model/form configuration for a later reconcile.
            for filename in ("config.yaml", "models.json"):
                (private / filename).unlink(missing_ok=True)
        if terminal_ready:
            return await self.import_current(task)
        current = dict(read_config(task))
        current.update({"phase": "execution-failed", "error_code": "missing_terminal_manifest",
            "error": "CLI 已返回但未取得与本次 execution/input 对应的终态 manifest；须核查执行环境",
            "ended_at": utc_now()})
        task.status = "failed"
        update_config(task, current)
        await self.db.commit()
        await self.db.refresh(task)
        return task

    async def _import_current(self, task: Pentest) -> Pentest:
        data = dict(read_config(task))
        base, _ = self.directories(task)
        delivery = self._delivery(base, task.id.hex)
        if not data.get("execution_id") or not data.get("prepared_hash"):
            raise EvidenceError("任务尚未提交一次可识别的执行")
        reads = await asyncio.to_thread(lambda: (
            read_task_manifest(delivery / ".shannon" / "deliverables" / "task-adapter.json", task_id=task.id.hex,
                execution_id=data["execution_id"], input_hash=data["prepared_hash"]),
            read_status(delivery, controller_root=base),
        ))
        manifest, status = reads
        if status.get("workspace") != task.id.hex or status.get("status") != manifest["status"]:
            raise EvidenceError("状态快照与本次执行终态不一致")
        controller_status = file_within(base, ".shannon/deliverables/shannon-status.json")
        imported_status = delivery / ".controller" / "shannon-status.json"
        if controller_status is None:
            raise EvidenceError("缺少可信控制器状态快照，拒绝从任务工作区猜测状态")
        # Validate the entire report and source-bound evidence before replacing
        # any previously verified controller snapshot in the delivery workspace.
        paths, findings, inventory = await asyncio.to_thread(collect_report, delivery,
            cached_status=status, verified_workspace=task.id.hex,
            status_path=controller_status)
        if status["status"] in {"failed", "stopped"} and "markdown" not in paths:
            data.update({"phase": "failed", "task_status": status["status"], "raw_status": status,
                "ended_at": status.get("endedAt", utc_now()), "workflow_id": status.get("workflowId"),
                "partial_reasons": status.get("partialReasons", []),
                "delivery": {"status_path": ".controller/shannon-status.json"},
                "error_code": "terminal_without_report", "error": str(status.get("failureMessage") or "Shannon 终态失败，未生成可导入报告")})
            task.status = status["status"]
            update_config(task, data)
            await self.db.flush()
            await self.db.refresh(task)
            return task
        if "markdown" not in paths:
            raise EvidenceError("交付物缺少 Markdown 报告，拒绝用内部 manifest 伪造已有报告")
        verify_imported_source(Path(data["source"]["path"]), data["source"])
        for finding in findings:
            verify_source_location(Path(data["source"]["path"]), finding)
        if status["status"] == "completed" and not {"markdown", "sarif"} <= set(paths):
            raise EvidenceError("completed 缺少 Markdown/SARIF；不得记为零漏洞成功")
        existing_delivery = data.get("delivery") or {}
        existing_hash = existing_delivery.get("sarif_sha256")
        new_hash = inventory.get("report.sarif", {}).get("sha256")
        if existing_hash and existing_hash != new_hash:
            raise EvidenceError("原始 SARIF 不可覆盖")
        imported_status = delivery / ".controller" / "shannon-status.json"
        imported_status.parent.mkdir(mode=0o700, exist_ok=True)
        if imported_status.is_symlink() or imported_status.parent.is_symlink():
            raise EvidenceError("控制器状态交付路径不能是链接")
        if data.get("delivery", {}).get("status_path"):
            previous_status = file_within(delivery, data["delivery"]["status_path"])
            expected_status_hash = inventory[".controller/shannon-status.json"]["sha256"]
            if previous_status is not None and sha256_file(previous_status) != expected_status_hash:
                raise EvidenceError("不可覆盖不同代次的已验证控制器状态")
        temporary = imported_status.with_suffix(".tmp")
        temporary.write_bytes(controller_status.read_bytes())
        os.chmod(temporary, stat.S_IRUSR | stat.S_IWUSR)
        os.replace(temporary, imported_status)
        _, evidence_manifest = await asyncio.to_thread(
            self._write_inventory, delivery, inventory, findings, data)
        for row in (await self.db.execute(select(PentestVulnerability).where(
            PentestVulnerability.pentest_id == task.id,
            PentestVulnerability.vuln_id.in_(data.get("imported_fingerprints", []))))).scalars().all():
            await self.db.delete(row)
        for row in (await self.db.execute(select(PentestReport).where(
            PentestReport.pentest_id == task.id, PentestReport.report_type == "shannon-final"))).scalars().all():
            await self.db.delete(row)
        await self.db.flush()
        for finding in findings:
            payload = {key: finding[key] for key in ("title", "severity", "vuln_type", "affected_url", "parameter",
                       "description", "reproduction", "evidence", "remediation")}
            self.db.add(PentestVulnerability(**payload, project_id=task.project_id, pentest_id=task.id,
                vuln_id=finding.get("fingerprint", "SH-UNKNOWN"), status="open"))
        full_markdown = None
        if paths.get("markdown"):
            path = file_within(delivery, paths["markdown"])
            full_markdown = path.read_text(encoding="utf-8")
            if len(full_markdown.encode()) > 32 * 1024 * 1024:
                raise EvidenceError("Markdown 无法读入现有报告表")
        repository = PentestReportRepository(self.db)
        report = PentestReport(project_id=task.project_id, pentest_id=task.id,
            identifier=await repository.get_next_identifier(task.project_id), name=f"Shannon {task.identifier} final",
            format="markdown", file_path=str(file_within(delivery, paths["markdown"])),
            content=full_markdown, report_type="shannon-final", generated_by_agent=ENGINE,
            summary={"status": status["status"], "partial_reasons": status.get("partialReasons", []),
                     "findings": len(findings), "environment": "source_aware_independent_engine",
                     "review": {"required": True, "independent_poc_replay": "not_performed"}})
        self.db.add(report)
        data.update({"phase": "ready-for-review" if status["status"] in {"completed", "partial"} else "failed",
            "task_status": status["status"], "raw_status": status, "elapsed_ms": status.get("elapsedMs"),
            "started_at": status.get("startedAt", data.get("started_at")), "ended_at": status.get("endedAt", utc_now()),
            "workflow_id": status.get("workflowId"), "partial_reasons": status.get("partialReasons", []),
            "delivery": {**{f"{key}_path": value for key, value in paths.items()},
                          "evidence_manifest_sha256": hashlib.sha256(evidence_manifest.read_bytes()).hexdigest(),
                          "sarif_sha256": new_hash},
            "review": {"required": True, "status": "pending", "independent_poc_replay": "not_performed"},
            "imported_fingerprints": [item["fingerprint"] for item in findings],
            "error": None, "error_code": None})
        if status["status"] in {"failed", "stopped"} and not findings:
            data["error_code"] = "terminal_without_findings"
            data["error"] = str(status.get("failureMessage") or "终态没有可导入的漏洞证据")
        task.status = status["status"]
        task.total_vulnerabilities = len(findings)
        for severity, field in (("Critical", "critical_count"), ("High", "high_count"),
                               ("Medium", "medium_count"), ("Low", "low_count"), ("Info", "info_count")):
            setattr(task, field, sum(1 for item in findings if item["severity"] == severity))
        update_config(task, data)
        await self.db.flush()
        await self.db.refresh(task)
        return task

    async def import_current(self, task: Pentest) -> Pentest:
        """Commit the evidence-error outcome inside this request's DB transaction.

        The         route maps that persisted domain failure to HTTP 422. Both the success
        outcome and bounded evidence-error outcome commit here, because the
        controller already committed its earlier running state; request-level
        rollback cannot accidentally preserve a false running task afterward.
        """
        try:
            task = await self._import_current(task)
            await self.db.commit()
            await self.db.refresh(task)
            return task
        except EvidenceError as exc:
            task_id = task.id
            await self.db.rollback()
            task = await self.db.get(Pentest, task_id)
            if task is None:
                raise EvidenceError("证据导入期间任务已不存在") from exc
            current = dict(read_config(task))
            current.update({
                "phase": "evidence-error", "error_code": "evidence_invalid",
                "error": "交付物证据无效；须核查并修复后重试",
                "ended_at": utc_now(), "terminal_stage": "unknown",
            })
            task.status = "failed"
            update_config(task, current)
            await self.db.commit()
            raise

    @staticmethod
    def _write_inventory(base: Path, inventory: dict, findings: list[dict], data: dict) -> tuple[str, list, Path]:
        document = dict(inventory)
        document["input_hash"] = data["prepared_hash"]
        document["execution_id"] = data["execution_id"]
        document["findings"] = [{"fingerprint": item["fingerprint"], "severity": item["severity"]} for item in findings]
        path = base / ".shannon" / "deliverables" / "evidence-manifest.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        marker = path.with_suffix(".tmp")
        marker.write_text(json.dumps(document, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")
        os.replace(marker, path)
        return str(path.relative_to(base).as_posix()), path

    async def reconcile(self, user: User, task: Pentest) -> Pentest:
        await self.authorize(user, await self.db.get(Project, task.project_id), owner=True)
        if task.status not in {"running", "failed"} or read_config(task).get("phase") not in {
                "running", "interrupted", "execution-failed", "evidence-error"}:
            return task
        return await self.import_current(task)

    async def stop(self, user: User, task: Pentest, *, expected_generation: str) -> Pentest:
        await self.authorize(user, await self.db.get(Project, task.project_id), owner=True)
        self.require_generation(task, expected_generation)
        if task.status != "running":
            return task
        await self.runtime.stop(task_id=task.id.hex, root=self.directories(task)[0], env=self._public_environment(task))
        # The export from the stopped CLI is the only allowed terminal proof; an
        # accepted stop request alone never becomes a fabricated stopped report.
        return await self.import_current(task)

    async def artifacts(self, user: User, project: Project, task: Pentest) -> list[dict]:
        await self.authorize(user, project)
        result = []
        for kind, path in (read_config(task).get("delivery") or {}).items():
            if not kind.endswith("_path"):
                continue
            relative = path.removeprefix("./")
            name = {"markdown_path": "markdown", "pdf_path": "pdf", "sarif_path": "sarif",
                    "status_path": "status", "session_path": "session"}.get(kind, "manifest")
            base = self._delivery(self.directories(task)[0], task.id.hex)
            resolved = file_within(base, relative)
            if resolved and resolved.is_file():
                result.append({"kind": name, "path": relative, "bytes": resolved.stat().st_size,
                               "sha256": __import__("hashlib").sha256(resolved.read_bytes()).hexdigest(),
                               "media_type": media_type(name)})
        return result

    def artifact(self, task: Pentest, kind: str) -> tuple[Path, str]:
        path = (read_config(task).get("delivery") or {}).get(f"{kind}_path")
        if not path or kind not in {"markdown", "pdf", "sarif", "status", "session", "manifest"}:
            raise EvidenceError("交付物类型无效")
        base, _ = self.directories(task)
        resolved = file_within(self._delivery(base, task.id.hex), path)
        if resolved is None:
            raise EvidenceError("交付物不存在或路径被拒绝")
        return resolved, media_type(kind)

    async def vulnerability(self, user: User, project: Project, task: Pentest, fingerprint_id: str) -> dict:
        await self.authorize(user, project)
        row = (await self.db.execute(select(PentestVulnerability).where(
            PentestVulnerability.pentest_id == task.id, PentestVulnerability.project_id == project.id,
            PentestVulnerability.vuln_id == fingerprint_id))).scalar_one_or_none()
        if row is None:
            raise ShannonError("漏洞不属于当前任务")
        raw = json.loads(row.evidence) if row.evidence else {}
        return {"id": row.vuln_id, "title": row.title, "severity": row.severity, "message": row.description,
                "affected_url": row.affected_url, "parameter": row.parameter, "reproduction": row.reproduction,
                "source": (read_config(task).get("source") or {}).get("commit"),
                "observation": raw, "review": {"required": True, "independent_poc_replay": "not_performed"}}
