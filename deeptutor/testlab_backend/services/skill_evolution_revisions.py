"""Immutable, reviewed skill revisions and compensated production deployments.

The filesystem and database are not one transaction.  Every live replacement is
therefore performed inside an agent/skill file lock and is restored from its
same-filesystem backup if verification, the optimistic update, or commit fails.
"""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import sys
import time
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from threading import Thread
from typing import Any
from uuid import UUID, uuid4

import yaml
from sqlalchemy import func, select
from sqlalchemy import update as sql_update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.models.skill_evolution import (
    SkillDeployment,
    SkillEvaluation,
    SkillRevision,
)
from deeptutor.testlab_backend.services.skill_registry import agent_spec, group_dir

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[3]
DATA_ROOT = _REPO_ROOT / "data" / "skill_evolution"
DATA_ROOT_ENV = "DEEPTUTOR_SKILL_EVOLUTION_ROOT"
_SESSION_FACTORY_OVERRIDE: ContextVar[Any] = ContextVar(
    "skill_evolution_session_factory", default=None
)
_DEPLOYMENT_MARKER = ".skill-evolution.json"
_SAFE_SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
# These bounds also make staging requests safe when their payload bypasses an HTTP
# body's normal limits.  They are deliberately module constants so focused tests
# can lower them without constructing large packages.
MAX_PACKAGE_FILES = 512
MAX_FILE_BYTES = 4 * 1024 * 1024
MAX_PACKAGE_BYTES = 16 * 1024 * 1024
MAX_SOURCE_EXECUTIONS = 256
_ACTIVE_STATUSES = {"draft", "ready", "failed", "blocked", "error", "stale"}
_EVALUATABLE_STATUSES = {"draft", "evaluating", "ready", "failed", "blocked", "error"}
_HISTORICAL_STATUSES = {"adopted", "superseded", "rolled_back"}


class SkillEvolutionError(Exception):
    """Domain error with an explicit, router-friendly FastAPI status mapping."""

    status_code = 400
    code = "skill_evolution_error"

    def as_http_exception(self):
        from fastapi import HTTPException

        return HTTPException(
            status_code=self.status_code,
            detail={"code": self.code, "message": str(self)},
        )


class SkillScopeError(SkillEvolutionError):
    status_code = 403
    code = "skill_scope_forbidden"


class RevisionNotFoundError(SkillEvolutionError):
    status_code = 404
    code = "revision_not_found"


class SkillPackageError(SkillEvolutionError):
    status_code = 422
    code = "invalid_skill_package"


class RevisionConflictError(SkillEvolutionError):
    status_code = 409
    code = "deployment_conflict"


class DeploymentConflictError(RevisionConflictError):
    pass


class StaleRevisionError(DeploymentConflictError):
    code = "stale_revision"


class RevisionStateError(RevisionConflictError):
    code = "invalid_revision_state"


class DeploymentError(SkillEvolutionError):
    status_code = 500
    code = "deployment_failed"


class DeploymentRollbackError(DeploymentError):
    code = "deployment_rollback_failed"


def _session_scope() -> AsyncSession:
    factory = _SESSION_FACTORY_OVERRIDE.get() or async_session_factory
    return factory()


def _data_root() -> Path:
    override = os.environ.get(DATA_ROOT_ENV, "").strip()
    return Path(override).expanduser() if override else DATA_ROOT


def _uuid(value: UUID | str) -> UUID:
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise RevisionNotFoundError("Skill revision does not exist") from exc


def _agent_group(agent: str) -> tuple[str, str]:
    spec = agent_spec(agent)
    if spec is None:
        raise SkillScopeError("Agent is not registered for skill evolution")
    # Fetch group_dir only after resolving the caller's agent.  Neither the agent
    # name nor an arbitrary baseline path is ever allowed to select another group.
    return spec.group, str(group_dir(spec.group))


def _safe_name(value: str) -> str:
    if not isinstance(value, str):
        raise SkillPackageError("Skill name must be a string")
    name = value.strip().lower()
    if (
        not name
        or not _SAFE_SLUG.fullmatch(name)
        or name in {".", ".."}
        or any(char in value for char in ("/", "\\", "\x00", ":"))
    ):
        raise SkillPackageError(
            "Skill name must contain only lowercase letters, digits, and internal hyphens"
        )
    return name


def _validate_skill_metadata(data: bytes, expected_name: str) -> None:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SkillPackageError("SKILL.md must be valid UTF-8") from exc
    match = re.match(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", text, re.DOTALL)
    if match is None:
        raise SkillPackageError("SKILL.md must start with complete YAML frontmatter")
    try:
        metadata = yaml.safe_load(match.group(1))
    except yaml.YAMLError as exc:
        raise SkillPackageError("SKILL.md frontmatter is not valid YAML") from exc
    if not isinstance(metadata, dict):
        raise SkillPackageError("SKILL.md frontmatter must be a YAML mapping")
    if metadata.get("name") != expected_name:
        raise SkillPackageError("SKILL.md frontmatter name must match the agent-local skill name")
    if not isinstance(metadata.get("description"), str) or not metadata["description"].strip():
        raise SkillPackageError("SKILL.md frontmatter description must be non-empty")


def _skill_name_from_key(agent: str, group: str, skill_key: str) -> str:
    if not isinstance(skill_key, str):
        raise SkillPackageError("Skill key must be a string")
    raw = skill_key.strip()
    if "/" in raw:
        key_group, separator, name = raw.partition("/")
        if not separator or key_group != group or "/" in name:
            raise SkillScopeError("Skill key is outside the agent's group")
        raw = name
    return _safe_name(raw)


def _same_path(left: Path, right: Path) -> bool:
    try:
        return left.resolve(strict=False) == right.resolve(strict=False)
    except OSError:
        return False


def _baseline_group(agent: str, group: str, expected_group_dir: str, baseline_root: str | Path) -> Path:
    if not isinstance(baseline_root, (str, os.PathLike)):
        raise SkillPackageError("Baseline root must be the agent's group directory")
    root = Path(baseline_root)
    if not _same_path(root, Path(expected_group_dir)):
        raise SkillScopeError("Baseline root is outside the agent's own group")
    return root


def _lexists(path: Path) -> bool:
    return os.path.lexists(os.fspath(path))


def _is_link(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    return bool(is_junction and is_junction())


def _relative_name(value: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise SkillPackageError("Candidate file paths must be non-empty strings")
    if "\\" in value:
        raise SkillPackageError(f"Unsafe candidate path: {value!r}")
    posix = PurePosixPath(value)
    windows = PureWindowsPath(value)
    if (
        posix.is_absolute()
        or windows.is_absolute()
        or windows.drive
        or value.startswith("/")
        or any(part in {"", ".", ".."} for part in posix.parts)
        or value.endswith("/")
    ):
        raise SkillPackageError(f"Unsafe candidate path: {value!r}")
    normalized = posix.as_posix()
    if normalized != value or normalized == _DEPLOYMENT_MARKER.lower():
        raise SkillPackageError(f"Candidate path is reserved or not normalized: {value!r}")
    return normalized


def _candidate_bytes(files: Mapping[str, str | bytes]) -> dict[str, bytes]:
    if not isinstance(files, Mapping):
        raise SkillPackageError("Candidate files must be a relative-path mapping")
    normalized: dict[str, bytes] = {}
    total = 0
    for raw_path, content in files.items():
        path = _relative_name(raw_path)
        if path in normalized:
            raise SkillPackageError(f"Duplicate candidate path: {path}")
        if isinstance(content, str):
            try:
                data = content.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise SkillPackageError(f"Candidate text is not valid UTF-8: {path}") from exc
        elif isinstance(content, bytes):
            data = content
        else:
            raise SkillPackageError(f"Candidate content must be str or bytes: {path}")
        if len(data) > MAX_FILE_BYTES:
            raise SkillPackageError(f"Candidate file exceeds the size limit: {path}")
        total += len(data)
        if total > MAX_PACKAGE_BYTES:
            raise SkillPackageError("Candidate package exceeds the total size limit")
        normalized[path] = data
    if len(normalized) > MAX_PACKAGE_FILES:
        raise SkillPackageError("Candidate package contains too many files")
    if "SKILL.md" not in normalized:
        raise SkillPackageError("Candidate changes must include SKILL.md")
    return normalized


def _read_package(root: Path) -> dict[str, bytes]:
    if _is_link(root) or not root.is_dir():
        raise SkillPackageError("Skill package must be a real directory without links")
    result: dict[str, bytes] = {}
    total = 0

    def on_walk_error(exc: OSError) -> None:
        raise SkillPackageError("Unable to read the skill package safely") from exc

    for current, directory_names, file_names in os.walk(
        root, topdown=True, followlinks=False, onerror=on_walk_error
    ):
        current_path = Path(current)
        for name in directory_names:
            child = current_path / name
            try:
                mode = child.lstat().st_mode
            except OSError as exc:
                raise SkillPackageError("Unable to inspect a skill package directory") from exc
            if _is_link(child) or not stat.S_ISDIR(mode):
                raise SkillPackageError("Skill packages cannot contain links or special directories")
        for name in file_names:
            child = current_path / name
            try:
                info = child.lstat()
            except OSError as exc:
                raise SkillPackageError("Unable to inspect a skill package file") from exc
            if _is_link(child) or not stat.S_ISREG(info.st_mode):
                raise SkillPackageError("Skill packages can contain only regular files")
            if info.st_size > MAX_FILE_BYTES:
                raise SkillPackageError("A skill package file exceeds the size limit")
            relative = child.relative_to(root).as_posix()
            try:
                data = child.read_bytes()
            except OSError as exc:
                raise SkillPackageError("Unable to read a skill package file") from exc
            if len(data) != info.st_size:
                raise SkillPackageError("Skill package changed while it was being read")
            total += len(data)
            if total > MAX_PACKAGE_BYTES:
                raise SkillPackageError("Skill package exceeds the total size limit")
            result[relative] = data
            if len(result) > MAX_PACKAGE_FILES:
                raise SkillPackageError("Skill package contains too many files")
    return result


def _write_package(root: Path, files: Mapping[str, bytes]) -> None:
    try:
        root.mkdir(parents=True, exist_ok=False)
        for relative, data in sorted(files.items()):
            target = root.joinpath(*PurePosixPath(relative).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    except OSError as exc:
        raise SkillPackageError("Unable to materialize the immutable skill package") from exc


def _business_files(files: Mapping[str, bytes]) -> dict[str, bytes]:
    return {path: data for path, data in files.items() if path != _DEPLOYMENT_MARKER}


def _bundle_hash(files: Mapping[str, bytes]) -> str:
    digest = hashlib.sha256()
    digest.update(b"deeptutor-skill-bundle-v1\x00")
    for relative, data in sorted(_business_files(files).items()):
        encoded_path = relative.encode("utf-8")
        digest.update(len(encoded_path).to_bytes(4, "big"))
        digest.update(encoded_path)
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    return digest.hexdigest()


def _disk_hash(root: Path) -> str:
    return _bundle_hash(_read_package(root))


def _decode_diff(data: bytes) -> list[str] | None:
    if b"\x00" in data:
        return None
    try:
        return data.decode("utf-8").splitlines(keepends=True)
    except UnicodeDecodeError:
        return None


def _unified_diff(baseline: Mapping[str, bytes], candidate: Mapping[str, bytes]) -> str:
    old_files = _business_files(baseline)
    new_files = _business_files(candidate)
    chunks: list[str] = []
    for relative in sorted(old_files.keys() | new_files.keys()):
        old = old_files.get(relative)
        new = new_files.get(relative)
        if old == new:
            continue
        old_lines = _decode_diff(old) if old is not None else []
        new_lines = _decode_diff(new) if new is not None else []
        if old_lines is None or new_lines is None:
            old_name = f"a/{relative}" if old is not None else "/dev/null"
            new_name = f"b/{relative}" if new is not None else "/dev/null"
            chunks.append(f"Binary files {old_name} and {new_name} differ\n")
            continue
        chunks.extend(
            difflib.unified_diff(
                old_lines,
                new_lines,
                fromfile=f"a/{relative}" if old is not None else "/dev/null",
                tofile=f"b/{relative}" if new is not None else "/dev/null",
            )
        )
    return "".join(chunks)


def _source_ids(values: Sequence[str] | None) -> list[str]:
    if values is None:
        return []
    if isinstance(values, (str, bytes)):
        raise SkillPackageError("Source execution IDs must be a sequence of strings")
    if len(values) > MAX_SOURCE_EXECUTIONS:
        raise SkillPackageError("Too many source execution IDs")
    result: list[str] = []
    for value in values:
        if not isinstance(value, str) or not value.strip() or len(value) > 80:
            raise SkillPackageError("Invalid source execution ID")
        result.append(value)
    return result


def _revision_path(revision_id: UUID, kind: str = "package") -> Path:
    return _data_root() / "revisions" / str(revision_id) / kind


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _revision_payload(row: SkillRevision) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "agent": row.agent,
        "skill_key": row.skill_key,
        "revision_no": row.revision_no,
        "parent_revision_id": str(row.parent_revision_id) if row.parent_revision_id else None,
        "operation": row.operation,
        "package_path": row.package_path,
        "bundle_sha256": row.bundle_sha256,
        "status": row.status,
        "source_execution_ids": list(row.source_execution_ids or []),
        "reason": row.reason,
        "diff": row.diff,
        "evaluation_summary": dict(row.evaluation_summary or {}),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def _deployment_payload(row: SkillDeployment) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "agent": row.agent,
        "skill_key": row.skill_key,
        "current_revision_id": str(row.current_revision_id) if row.current_revision_id else None,
        "revision": row.revision,
        "live_path": row.live_path,
        "history": list(row.history or []),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


@contextmanager
def _locked_file(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            handle.seek(0)
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@asynccontextmanager
async def _skill_lock(agent: str, skill_key: str) -> AsyncIterator[None]:
    lock_key = hashlib.sha256(f"{agent}\x00{skill_key}".encode()).hexdigest()
    path = _data_root() / "locks" / f"{lock_key}.lock"
    lock = _locked_file(path)
    await asyncio.to_thread(lock.__enter__)
    try:
        yield
    finally:
        await asyncio.to_thread(lock.__exit__, None, None, None)


async def stage_revision(
    agent: str,
    skill_name: str,
    operation: str,
    baseline_root: str | Path,
    candidate_files: Mapping[str, str | bytes],
    reason: str,
    source_execution_ids: Sequence[str],
) -> dict[str, Any]:
    """Persist a complete immutable candidate and its complete original baseline."""
    group, expected_group_dir = _agent_group(agent)
    # The normalized skill key is agent-local, not a caller-provided path.
    name = _safe_name(skill_name)
    if operation not in {"new", "update"}:
        raise SkillPackageError("Revision operation must be 'new' or 'update'")
    root = _baseline_group(agent, group, expected_group_dir, baseline_root)
    if not isinstance(reason, str) or len(reason) > 20_000:
        raise SkillPackageError("Revision reason must be bounded text")
    sources = _source_ids(source_execution_ids)
    changes = _candidate_bytes(candidate_files)
    baseline_package = root / name
    revision_id = uuid4()
    revision_root = _data_root() / "revisions" / str(revision_id)

    async with _skill_lock(agent, name):
        exists = _lexists(baseline_package)
        if operation == "new" and exists:
            raise DeploymentConflictError("Cannot create a skill over an existing package")
        if operation == "update" and not exists:
            raise StaleRevisionError("Cannot update a skill that has no current package")
        baseline: dict[str, bytes] = {}
        if exists:
            baseline = await asyncio.to_thread(_read_package, baseline_package)
        candidate = dict(baseline)
        candidate.update(changes)
        if not candidate.get("SKILL.md"):
            raise SkillPackageError("A skill package must contain a non-empty SKILL.md")
        _validate_skill_metadata(candidate["SKILL.md"], name)
        if len(candidate) > MAX_PACKAGE_FILES:
            raise SkillPackageError("Skill package contains too many files")
        if sum(map(len, candidate.values())) > MAX_PACKAGE_BYTES:
            raise SkillPackageError("Skill package exceeds the total size limit")

        bundle_hash = _bundle_hash(candidate)
        try:
            await asyncio.to_thread(_write_package, revision_root / "baseline", baseline)
            await asyncio.to_thread(_write_package, revision_root / "package", candidate)
            async with _session_scope() as session:
                duplicate = (
                    await session.execute(
                        select(SkillRevision)
                        .where(
                            SkillRevision.agent == agent,
                            SkillRevision.skill_key == name,
                            SkillRevision.bundle_sha256 == bundle_hash,
                        )
                        .order_by(SkillRevision.revision_no.desc())
                    )
                ).scalars().first()
                if duplicate is not None:
                    await asyncio.to_thread(shutil.rmtree, revision_root, True)
                    return _revision_payload(duplicate)

                deployment = (
                    await session.execute(
                        select(SkillDeployment).where(
                            SkillDeployment.agent == agent,
                            SkillDeployment.skill_key == name,
                        )
                    )
                ).scalar_one_or_none()
                parent_id = deployment.current_revision_id if deployment else None
                if operation == "new":
                    parent_id = None
                elif parent_id is not None:
                    parent = await session.get(SkillRevision, parent_id)
                    if parent is None or parent.bundle_sha256 != _bundle_hash(baseline):
                        raise StaleRevisionError(
                            "The selected baseline no longer matches the deployed parent revision"
                        )
                revision_no = (
                    await session.execute(
                        select(func.max(SkillRevision.revision_no)).where(
                            SkillRevision.agent == agent,
                            SkillRevision.skill_key == name,
                        )
                    )
                ).scalar_one()
                revision_no = int(revision_no or 0) + 1
                row = SkillRevision(
                    id=revision_id,
                    agent=agent,
                    skill_key=name,
                    revision_no=revision_no,
                    parent_revision_id=parent_id,
                    operation=operation,
                    package_path=str(revision_root / "package"),
                    bundle_sha256=bundle_hash,
                    status="draft",
                    source_execution_ids=sources,
                    reason=reason,
                    diff=_unified_diff(baseline, candidate),
                    evaluation_summary={},
                )
                session.add(row)
                await session.commit()
                await session.refresh(row)
                return _revision_payload(row)
        except Exception:
            await asyncio.to_thread(shutil.rmtree, revision_root, True)
            raise


async def list_revisions(
    agent: str | None = None, statuses: Sequence[str] | str | None = None
) -> list[dict[str, Any]]:
    if agent is not None:
        _agent_group(agent)
    statement = select(SkillRevision)
    if agent is not None:
        statement = statement.where(SkillRevision.agent == agent)
    if statuses is not None:
        if isinstance(statuses, str):
            statuses = [statuses]
        status_list = list(statuses)
        statement = statement.where(SkillRevision.status.in_(status_list))
    statement = statement.order_by(
        SkillRevision.agent,
        SkillRevision.skill_key,
        SkillRevision.revision_no.desc(),
    )
    async with _session_scope() as session:
        rows = (await session.execute(statement)).scalars().all()
        return [_revision_payload(row) for row in rows]


async def revision_details(revision_id: UUID | str) -> dict[str, Any]:
    async with _session_scope() as session:
        row = await session.get(SkillRevision, _uuid(revision_id))
        if row is None:
            raise RevisionNotFoundError("Skill revision does not exist")
        expected = _revision_path(row.id)
        if not _same_path(Path(row.package_path), expected):
            raise DeploymentError("Revision package is outside immutable revision storage")
        files = await asyncio.to_thread(_read_package, Path(row.package_path))
        if _bundle_hash(files) != row.bundle_sha256:
            raise DeploymentError("Immutable revision package failed its integrity check")
        content = files["SKILL.md"].decode("utf-8", errors="replace")
        payload = _revision_payload(row)
        payload.update(
            {
                "content": content,
                "baseline_path": str(_revision_path(row.id, "baseline")),
                "files": [
                    {
                        "path": path,
                        "size": len(data),
                        "sha256": hashlib.sha256(data).hexdigest(),
                    }
                    for path, data in sorted(files.items())
                ],
            }
        )
        return payload


async def record_evaluation_result(
    revision_id: UUID | str,
    status: str,
    report: dict[str, Any],
    reason: str = "",
    baseline_revision_id: UUID | str | None = None,
    frozen_config_sha256: str = "",
) -> dict[str, Any]:
    evaluation_status = {"pass": "passed", "passed": "passed", "fail": "failed", "failed": "failed", "blocked": "blocked", "error": "error"}.get(status)
    if evaluation_status is None:
        raise SkillPackageError("Evaluation status must be pass, fail, blocked, or error")
    if not isinstance(report, dict) or not isinstance(reason, str):
        raise SkillPackageError("Evaluation report and reason have invalid types")
    if frozen_config_sha256 and not _SHA256.fullmatch(frozen_config_sha256):
        raise SkillPackageError("Frozen configuration must be a SHA256 hex digest")
    baseline_id = _uuid(baseline_revision_id) if baseline_revision_id is not None else None

    async with _session_scope() as session:
        row = await session.get(SkillRevision, _uuid(revision_id))
        if row is None:
            raise RevisionNotFoundError("Skill revision does not exist")
        if row.status not in _EVALUATABLE_STATUSES:
            raise RevisionStateError("Only a non-adopted candidate can receive evaluation results")
        if baseline_id is not None:
            baseline = await session.get(SkillRevision, baseline_id)
            if baseline is None or baseline.agent != row.agent or baseline.skill_key != row.skill_key:
                raise SkillPackageError("Evaluation baseline must belong to the same agent skill")
        evaluation = SkillEvaluation(
            candidate_revision_id=row.id,
            baseline_revision_id=baseline_id or row.parent_revision_id,
            frozen_config_sha256=frozen_config_sha256,
            baseline_execution_id=_optional_execution_id(report.get("baseline_execution_id")),
            candidate_execution_id=_optional_execution_id(report.get("candidate_execution_id")),
            status=evaluation_status,
            report=report,
            reason=reason,
        )
        session.add(evaluation)
        await session.flush()
        row.status = {"passed": "ready", "failed": "failed", "blocked": "blocked", "error": "error"}[evaluation_status]
        row.evaluation_summary = {
            "evaluation_id": str(evaluation.id),
            "status": evaluation_status,
            "reason": reason,
            "report": report,
            "baseline_revision_id": str(evaluation.baseline_revision_id)
            if evaluation.baseline_revision_id
            else None,
            "frozen_config_sha256": frozen_config_sha256,
        }
        await session.commit()
        await session.refresh(row)
        return _revision_payload(row)


def _optional_execution_id(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 80:
        raise SkillPackageError("Execution references in evaluation reports must be short strings")
    return value


async def reject_revision(revision_id: UUID | str, reason: str = "") -> dict[str, Any]:
    if not isinstance(reason, str):
        raise SkillPackageError("Rejection reason must be text")
    async with _session_scope() as session:
        row = await session.get(SkillRevision, _uuid(revision_id))
        if row is None:
            raise RevisionNotFoundError("Skill revision does not exist")
        if row.status in _HISTORICAL_STATUSES:
            raise RevisionStateError("A revision that has participated in production cannot be rejected")
        row.status = "rejected"
        if reason:
            row.reason = reason
        await session.commit()
        await session.refresh(row)
        return _revision_payload(row)


async def _deployment_for(
    session: AsyncSession, agent: str, skill_key: str
) -> SkillDeployment | None:
    return (
        await session.execute(
            select(SkillDeployment).where(
                SkillDeployment.agent == agent,
                SkillDeployment.skill_key == skill_key,
            )
        )
    ).scalar_one_or_none()


def _check_expected_revision(
    deployment: SkillDeployment | None, expected_deployment_revision: int
) -> None:
    if not isinstance(expected_deployment_revision, int) or expected_deployment_revision < 0:
        raise SkillPackageError("Expected deployment revision must be a non-negative integer")
    current = deployment.revision if deployment is not None else 0
    if current != expected_deployment_revision:
        raise DeploymentConflictError("Deployment changed; reload before publishing")


async def _base_hash(session: AsyncSession, row: SkillRevision) -> str:
    baseline = _revision_path(row.id, "baseline")
    if not _lexists(baseline):
        raise DeploymentError("Revision baseline is missing from immutable storage")
    baseline_hash = await asyncio.to_thread(_disk_hash, baseline)
    if row.parent_revision_id is None:
        return baseline_hash
    parent = await session.get(SkillRevision, row.parent_revision_id)
    if parent is None or parent.agent != row.agent or parent.skill_key != row.skill_key:
        raise DeploymentError("Revision parent is invalid")
    if parent.bundle_sha256 != baseline_hash:
        raise DeploymentError("Revision baseline does not match its immutable parent")
    return parent.bundle_sha256


def _history_event(
    *,
    action: str,
    revision: int,
    target_revision_id: UUID | None,
    from_revision_id: UUID | None,
    bundle_sha256: str,
    operation: str = "update",
) -> dict[str, Any]:
    return {
        "action": action,
        "revision": revision,
        "target_revision_id": str(target_revision_id) if target_revision_id else None,
        "from_revision_id": str(from_revision_id) if from_revision_id else None,
        "bundle_sha256": bundle_sha256,
        "operation": operation,
        "at": datetime.now(UTC).isoformat(),
    }


def _remove_path(path: Path) -> None:
    if _is_link(path) or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        # Windows search/AV handles can briefly keep a renamed tree visible even
        # after every caller has closed its files.  Retry only tree cleanup;
        # publish/restore rename errors are never hidden by this policy.
        for attempt in range(3):
            try:
                shutil.rmtree(path)
                return
            except OSError:
                if attempt == 2:
                    raise
                time.sleep(0.02 * (attempt + 1))


def _swap_package(
    candidate: Path | None,
    target: Path,
    marker: dict[str, Any],
) -> dict[str, Any]:
    target.parent.mkdir(parents=True, exist_ok=True)
    token = uuid4().hex
    staging = target.parent / f".{target.name}.{token}.staging"
    backup = target.parent / f".{target.name}.{token}.backup"
    had_original = _lexists(target)
    original_moved = False
    new_installed = False
    try:
        if had_original and _is_link(target):
            raise SkillPackageError("Production skill path cannot be a link")
        if candidate is not None:
            shutil.copytree(candidate, staging, symlinks=False)
            (staging / _DEPLOYMENT_MARKER).write_text(
                json.dumps(marker, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                encoding="utf-8",
            )
        if had_original:
            os.replace(target, backup)
            original_moved = True
        if candidate is not None:
            os.replace(staging, target)
            new_installed = True
        return {
            "target": target,
            "staging": staging,
            "backup": backup,
            "had_original": had_original,
            "original_moved": original_moved,
            "new_installed": new_installed,
        }
    except SkillPackageError:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    except OSError as exc:
        try:
            if new_installed:
                _remove_path(target)
            if original_moved and _lexists(backup):
                os.replace(backup, target)
            shutil.rmtree(staging, ignore_errors=True)
        except OSError as rollback_exc:
            logger.exception("Skill deployment and immediate file rollback both failed")
            raise DeploymentRollbackError(
                "Publishing failed and the previous package could not be restored"
            ) from rollback_exc
        raise DeploymentError("Unable to replace the production skill package") from exc


def _restore_package(state: Mapping[str, Any]) -> None:
    target = state["target"]
    backup = state["backup"]
    staging = state["staging"]
    try:
        if state["new_installed"] and _lexists(target):
            # Move the uncommitted new package aside instead of recursively
            # deleting it before the old package is safely back in place.
            os.replace(target, staging)
        if state["original_moved"] and _lexists(backup):
            os.replace(backup, target)
    except OSError as exc:
        logger.exception("Unable to restore the previous skill package")
        raise DeploymentRollbackError(
            "Publishing failed and the previous package could not be restored"
        ) from exc
    try:
        if _lexists(staging):
            _remove_path(staging)
    except OSError:
        # The old package is already restored.  An internal staging remnant is
        # harmless and must not be misreported as a production rollback failure.
        logger.warning("Could not clean rolled-back skill staging", exc_info=True)


def _discard_backup(state: Mapping[str, Any]) -> None:
    try:
        if _lexists(state["backup"]):
            _remove_path(state["backup"])
        if _lexists(state["staging"]):
            _remove_path(state["staging"])
    except OSError:
        # Production and its durable history are already committed.  An orphaned
        # internal backup is safer than reporting that a successful adopt failed.
        logger.warning("Could not clean a skill deployment backup", exc_info=True)


@asynccontextmanager
async def _replacing_live_package(
    candidate: Path | None, target: Path, marker: dict[str, Any]
) -> AsyncIterator[None]:
    state = await asyncio.to_thread(_swap_package, candidate, target, marker)
    try:
        yield
    except BaseException as exc:
        try:
            await asyncio.to_thread(_restore_package, state)
        except DeploymentRollbackError as rollback_exc:
            raise rollback_exc from exc
        raise
    else:
        await asyncio.to_thread(_discard_backup, state)


def _validate_candidate_package(row: SkillRevision, files: Mapping[str, bytes]) -> None:
    if not files.get("SKILL.md") or _bundle_hash(files) != row.bundle_sha256:
        raise DeploymentError("Candidate package failed its immutable integrity check")
    _validate_skill_metadata(files["SKILL.md"], row.skill_key)


async def _save_deployment(
    session: AsyncSession,
    deployment: SkillDeployment | None,
    *,
    agent: str,
    skill_key: str,
    target: Path,
    current_revision_id: UUID | None,
    expected_revision: int,
    event: dict[str, Any],
) -> SkillDeployment:
    history = list(deployment.history or []) if deployment is not None else []
    history.append(event)
    next_revision = expected_revision + 1
    if deployment is None:
        if expected_revision != 0:
            raise DeploymentConflictError("Deployment changed; reload before publishing")
        deployment = SkillDeployment(
            agent=agent,
            skill_key=skill_key,
            current_revision_id=current_revision_id,
            revision=next_revision,
            live_path=str(target),
            history=history,
        )
        session.add(deployment)
        return deployment
    result = await session.execute(
        sql_update(SkillDeployment)
        .where(
            SkillDeployment.id == deployment.id,
            SkillDeployment.revision == expected_revision,
        )
        .values(
            current_revision_id=current_revision_id,
            revision=next_revision,
            live_path=str(target),
            history=history,
        )
    )
    if result.rowcount != 1:
        raise DeploymentConflictError("Deployment changed; reload before publishing")
    deployment.current_revision_id = current_revision_id
    deployment.revision = next_revision
    deployment.live_path = str(target)
    deployment.history = history
    return deployment


async def adopt_revision(
    revision_id: UUID | str, expected_deployment_revision: int
) -> dict[str, Any]:
    async with _session_scope() as session:
        candidate = await session.get(SkillRevision, _uuid(revision_id))
        if candidate is None:
            raise RevisionNotFoundError("Skill revision does not exist")
        agent, name = candidate.agent, candidate.skill_key
    try:
        async with _skill_lock(agent, name):
            async with _session_scope() as session:
                candidate = await session.get(SkillRevision, _uuid(revision_id))
                if candidate is None:
                    raise RevisionNotFoundError("Skill revision does not exist")
                if candidate.status != "ready":
                    raise RevisionStateError("Only a passed, ready revision can be adopted")
                group, _ = _agent_group(candidate.agent)
                target = Path(group_dir(group)) / candidate.skill_key
                deployment = await _deployment_for(session, candidate.agent, candidate.skill_key)
                _check_expected_revision(deployment, expected_deployment_revision)
                base_hash = await _base_hash(session, candidate)
                exists = await asyncio.to_thread(_lexists, target)
                if candidate.operation == "update" and not exists:
                    candidate.status = "stale"
                    await session.commit()
                    raise StaleRevisionError("Current production no longer contains the update baseline")
                if candidate.operation == "new" and (
                    exists or (deployment and deployment.current_revision_id is not None)
                ):
                    candidate.status = "stale"
                    await session.commit()
                    raise StaleRevisionError("A new skill already has a production deployment")
                if candidate.operation == "update":
                    current_hash = await asyncio.to_thread(_disk_hash, target)
                    if current_hash != base_hash:
                        candidate.status = "stale"
                        await session.commit()
                        raise StaleRevisionError(
                            "Current production hash no longer matches the candidate baseline"
                        )

                candidate_path = Path(candidate.package_path)
                if not _same_path(candidate_path, _revision_path(candidate.id)):
                    raise DeploymentError("Candidate is outside immutable revision storage")
                files = await asyncio.to_thread(_read_package, candidate_path)
                _validate_candidate_package(candidate, files)
                from_revision_id = deployment.current_revision_id if deployment else None
                previous = (
                    await session.get(SkillRevision, from_revision_id)
                    if from_revision_id is not None
                    else None
                )
                next_revision = expected_deployment_revision + 1
                marker = {
                    "agent": candidate.agent,
                    "skill_key": candidate.skill_key,
                    "revision_id": str(candidate.id),
                    "deployment_revision": next_revision,
                    "bundle_sha256": candidate.bundle_sha256,
                }
                async with _replacing_live_package(candidate_path, target, marker):
                    live_hash = await asyncio.to_thread(_disk_hash, target)
                    if live_hash != candidate.bundle_sha256:
                        raise DeploymentError("Published package failed its hash reconciliation")
                    if previous is not None:
                        previous.status = "superseded"
                    candidate.status = "adopted"
                    event = _history_event(
                        action="adopt",
                        revision=next_revision,
                        target_revision_id=candidate.id,
                        from_revision_id=from_revision_id,
                        bundle_sha256=candidate.bundle_sha256,
                        operation=candidate.operation,
                    )
                    deployment = await _save_deployment(
                        session,
                        deployment,
                        agent=candidate.agent,
                        skill_key=candidate.skill_key,
                        target=target,
                        current_revision_id=candidate.id,
                        expected_revision=expected_deployment_revision,
                        event=event,
                    )
                    try:
                        await session.commit()
                    except SQLAlchemyError as exc:
                        raise DeploymentError("Unable to commit the skill deployment") from exc
                await session.refresh(candidate)
                await session.refresh(deployment)
                result = _revision_payload(candidate)
                result["deployment"] = _deployment_payload(deployment)
                result["deployment_revision"] = deployment.revision
                return result
    except Exception:
        # AsyncSession closes and rolls back on exit; this handler intentionally
        # leaves the original domain exception and its HTTP mapping untouched.
        raise


async def revert_skill(
    agent: str,
    skill_key: str,
    target_revision_id: UUID | str | None,
    expected_deployment_revision: int,
) -> dict[str, Any]:
    group, _ = _agent_group(agent)
    name = _skill_name_from_key(agent, group, skill_key)
    target_id = _uuid(target_revision_id) if target_revision_id is not None else None
    async with _skill_lock(agent, name):
        async with _session_scope() as session:
            deployment = await _deployment_for(session, agent, name)
            if deployment is not None and _agent_group(agent)[0] != group:
                raise SkillScopeError("Deployment belongs to another agent group")
            _check_expected_revision(deployment, expected_deployment_revision)
            if deployment is None:
                raise RevisionStateError("There is no deployment to revert")
            history = list(deployment.history or [])
            target: SkillRevision | None = None
            if target_id is not None:
                target = await session.get(SkillRevision, target_id)
                if target is None or target.agent != agent or target.skill_key != name:
                    raise RevisionNotFoundError("Historical skill revision does not exist for this agent")
                adopted_before = any(
                    item.get("target_revision_id") == str(target_id)
                    and item.get("action") in {"adopt", "revert"}
                    for item in history
                )
                if not adopted_before:
                    raise RevisionStateError("Only a previously adopted revision can be restored")
            else:
                had_new_skill_baseline = any(
                    item.get("action") == "adopt"
                    and item.get("from_revision_id") is None
                    and item.get("operation") == "new"
                    for item in history
                )
                if not had_new_skill_baseline:
                    raise RevisionStateError(
                        "The empty production state is available only for a skill first added by evolution"
                    )
            if deployment.current_revision_id == target_id:
                raise RevisionStateError("The requested revision is already deployed")

            current: SkillRevision | None = None
            if deployment.current_revision_id is not None:
                current = await session.get(SkillRevision, deployment.current_revision_id)
                if current is None:
                    raise DeploymentError("Current deployment references a missing revision")
            live = Path(deployment.live_path)
            expected_live = Path(group_dir(group)) / name
            if not _same_path(live, expected_live):
                raise SkillScopeError("Deployment live path is outside the agent's skill group")
            exists = await asyncio.to_thread(_lexists, live)
            if current is None:
                if exists:
                    raise DeploymentConflictError("Unexpected production files block this rollback")
            else:
                if not exists or await asyncio.to_thread(_disk_hash, live) != current.bundle_sha256:
                    raise DeploymentConflictError(
                        "Current production changed; reconcile it before rolling back"
                    )

            files: dict[str, bytes] = {}
            if target is not None:
                target_path = Path(target.package_path)
                if not _same_path(target_path, _revision_path(target.id)):
                    raise DeploymentError("Rollback package is outside immutable revision storage")
                files = await asyncio.to_thread(_read_package, target_path)
                _validate_candidate_package(target, files)
            next_revision = expected_deployment_revision + 1
            marker = {
                "agent": agent,
                "skill_key": name,
                "revision_id": str(target.id) if target else None,
                "deployment_revision": next_revision,
                "bundle_sha256": target.bundle_sha256 if target else "",
                "reverted": True,
            }
            candidate_path = Path(target.package_path) if target is not None else None
            async with _replacing_live_package(candidate_path, live, marker):
                if target is not None:
                    restored_hash = await asyncio.to_thread(_disk_hash, live)
                    if restored_hash != target.bundle_sha256:
                        raise DeploymentError("Restored package failed its hash reconciliation")
                elif await asyncio.to_thread(_lexists, live):
                    raise DeploymentError("New-skill rollback left production files behind")
                if current is not None:
                    current.status = "rolled_back"
                if target is not None:
                    target.status = "adopted"
                event = _history_event(
                    action="revert",
                    revision=next_revision,
                    target_revision_id=target_id,
                    from_revision_id=deployment.current_revision_id,
                    bundle_sha256=target.bundle_sha256 if target else "",
                    operation=target.operation if target else "new",
                )
                deployment = await _save_deployment(
                    session,
                    deployment,
                    agent=agent,
                    skill_key=name,
                    target=live,
                    current_revision_id=target_id,
                    expected_revision=expected_deployment_revision,
                    event=event,
                )
                try:
                    await session.commit()
                except SQLAlchemyError as exc:
                    raise DeploymentError("Unable to commit the skill rollback") from exc
            await session.refresh(deployment)
            if target is not None:
                await session.refresh(target)
            return {
                "agent": agent,
                "skill_key": name,
                "target_revision_id": str(target_id) if target_id else None,
                "revision": _revision_payload(target) if target is not None else None,
                "deployment": _deployment_payload(deployment),
                "deployment_revision": deployment.revision,
                "file_count": len(_business_files(files)),
            }


def stage_upstream_revision_blocking(agent: str, skill_name: str, source_dir: Path) -> str:
    """Stage an upstream replacement without overwriting local evolved content.

    Legacy installers are synchronous. The snapshot runs on its own event loop
    and is joined before their temporary clone can be removed.
    """

    async def stage() -> dict[str, Any]:
        from deeptutor.testlab_backend.config import database

        upstream_engine = create_async_engine(
            database.engine.url.render_as_string(hide_password=False),
            poolclass=NullPool,
        )
        token = _SESSION_FACTORY_OVERRIDE.set(async_sessionmaker(
            upstream_engine, class_=AsyncSession, expire_on_commit=False,
        ))
        try:
            group, _ = _agent_group(agent)
            package = await asyncio.to_thread(_read_package, Path(source_dir))
            return await stage_revision(
                agent, skill_name, "update", group_dir(group), package,
                "Upstream replacement staged for evaluation and review", ["upstream-sync"],
            )
        finally:
            _SESSION_FACTORY_OVERRIDE.reset(token)
            await upstream_engine.dispose()

    result: list[dict[str, Any]] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            # Never dispose or reuse the application's event-loop-owned pool here.
            with asyncio.Runner(
                loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None
            ) as runner:
                result.append(runner.run(stage()))
        except BaseException as exc:  # propagate to the synchronous installer
            errors.append(exc)

    worker = Thread(target=run, name="skill-upstream-snapshot")
    worker.start()
    worker.join()
    if errors:
        raise errors[0]
    return result[0]["id"]


__all__ = [
    "DATA_ROOT",
    "DATA_ROOT_ENV",
    "DeploymentConflictError",
    "DeploymentError",
    "DeploymentRollbackError",
    "RevisionConflictError",
    "RevisionNotFoundError",
    "RevisionStateError",
    "SkillEvolutionError",
    "SkillPackageError",
    "SkillScopeError",
    "StaleRevisionError",
    "adopt_revision",
    "list_revisions",
    "record_evaluation_result",
    "reject_revision",
    "revert_skill",
    "revision_details",
    "stage_revision",
    "stage_upstream_revision_blocking",
]
