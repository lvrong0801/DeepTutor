"""Bounded, backup-first cleanup for one Web sub-function's generated artifacts.

PostgreSQL, MinIO and the workspace are not one transaction. Failure recovery is
therefore an explicitly reported best-effort compensation, never a rollback claim
for resources whose transaction has already committed.
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone
import hashlib
import logging
import json
from pathlib import Path, PurePosixPath
import shutil
from typing import Any
from uuid import UUID, uuid4
from contextlib import asynccontextmanager
from zipfile import ZIP_DEFLATED, ZipFile

from langchain_core.tools import tool
from langchain_core.runnables import ensure_config
from sqlalchemy import inspect, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.config.minio_client import MinIOClient, MinIOError
from deeptutor.testlab_backend.models.attachment import Attachment, AttachmentEntityType
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.web_function import WebFunction, WebSubFunction
from deeptutor.testlab_backend.models.web_test import WebTest, WebTestResult, WebTestRun
from deeptutor.testlab_backend.services import webtest_workspace

SCENE_ARTIFACT_TYPES = (
    AttachmentEntityType.WEB_TEST_PLAN,
    AttachmentEntityType.WEB_TEST_CASE,
    AttachmentEntityType.WEB_TEST_SCRIPT,
    AttachmentEntityType.WEB_TEST_REPORT,  # The former TypeScript runner used the scene UUID.
)
ACTIVE_RUN_STATUSES = frozenset({"pending", "running"})
_BACKUP_ROOT = Path(__file__).resolve().parents[3] / "data" / "webtest-backups"


async def _settled(awaitable):
    """Wait for a finite external call even when the caller is cancelled.

    Cancelling ``to_thread`` does not cancel its OS/network operation.  Returning
    while that operation is still running could undo a just-completed recovery.
    The production MinIO client supplies its own socket timeout; the caller must
    drain every underlying operation before compensating.  Cancellation is
    suppressed until that outcome is known, including repeated cancellation.
    A local filesystem operation that never returns cannot be made finite by
    asyncio; reject it explicitly rather than claiming a universal timeout.
    """
    task = asyncio.ensure_future(awaitable)
    cancellation = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as error:
            cancellation = error
            asyncio.current_task().uncancel()
        except Exception:
            break
    if cancellation is not None:
        raise cancellation
    return task.result()


def _real_storage() -> dict[str, Any]:
    return {
        "download": lambda name: asyncio.to_thread(MinIOClient.download_file, name),
        "exists": lambda name: asyncio.to_thread(MinIOClient.file_exists, name),
        "list": lambda prefix: asyncio.to_thread(_list_objects, prefix),
        "delete": lambda name: asyncio.to_thread(MinIOClient.delete_file, name),
        "restore": lambda name, content: asyncio.to_thread(MinIOClient.upload_bytes, name, content),
    }


class CleanupRejected(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _entity_type(value: Any) -> str:
    return value.value if isinstance(value, AttachmentEntityType) else str(value)


def _json(value: Any) -> Any:
    if isinstance(value, (datetime, date, UUID)):
        return str(value) if isinstance(value, UUID) else value.isoformat()
    if isinstance(value, dict):
        return {key: _json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json(item) for item in value]
    return value


def _record(item: Any) -> dict[str, Any]:
    return {column.name: _json(getattr(item, column.name)) for column in item.__table__.columns}


def _list_objects(prefix: str) -> list[dict[str, Any]]:
    client = MinIOClient.get_client()
    from deeptutor.testlab_backend.config.settings import settings
    return [{"object_name": entry.object_name, "size": entry.size}
            for entry in client.list_objects(settings.minio_bucket, prefix=prefix, recursive=True)]


_REAL_STORAGE = _real_storage()


async def _storage() -> dict[str, Any]:
    return dict(_REAL_STORAGE)


def _valid_name(name: Any) -> bool:
    return bool(name) and not PurePosixPath(str(name)).is_absolute() and ".." not in PurePosixPath(str(name)).parts


def _inside(root: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def _reparse_point(path: Path) -> bool:
    """lstat detects dangling links and Windows junctions, not just symlinks."""
    if path.is_symlink() or path.is_junction():
        return True
    try:
        import stat
        return bool(path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except (AttributeError, FileNotFoundError):
        return False
    except OSError as error:
        raise CleanupRejected("unsafe_workspace_path", f"无法核验路径 {path}: {error}") from error


def _validate_directory(root: Path, directory: Path) -> None:
    """The complete ancestor chain and every descendant must be link-free."""
    try:
        directory.relative_to(root)
    except ValueError as error:
        raise CleanupRejected("unsafe_workspace_path", f"路径越出受控目录: {directory}") from error
    if not _inside(root, directory):
        raise CleanupRejected("unsafe_workspace_path", f"目录无法安全解析: {directory}")
    current = directory
    while True:
        if _reparse_point(current):
            raise CleanupRejected("unsafe_workspace_path", f"拒绝跟随链接或重解析点: {current}")
        if current == root:
            break
        if root not in current.parents:
            raise CleanupRejected("unsafe_workspace_path", f"目录不是工作区后代: {directory}")
        current = current.parent
    if directory.exists() and not directory.is_dir():
        raise CleanupRejected("unsafe_workspace_path", f"工作区目标不是目录: {directory}")
    for path in directory.rglob("*"):
        if _reparse_point(path):
            raise CleanupRejected("unsafe_workspace_path", f"目录包含链接或重解析点: {path}")
        if path.is_file() and not _inside(directory, path):
            raise CleanupRejected("unsafe_workspace_path", f"文件越出受控目录: {path}")


def _run_prefix(project: Project, run: WebTestRun) -> str:
    return f"web-tests/{project.identifier}/runs/{run.id}/"


def _run_object(run: WebTestRun, project: Project, name: str | None) -> str | None:
    if not _valid_name(name):
        return None
    prefix = _run_prefix(project, run)
    return name if name == f"{prefix}report.html" or name.startswith(f"{prefix}screenshots/") else None


def _run_directories(project: Project, run: WebTestRun) -> list[Path]:
    root = webtest_workspace.webtest_root()
    candidates = [root / "allure-reports" / project.identifier / run.identifier,
                  root / "allure-results" / project.identifier / run.identifier]
    if run.report_path and not str(run.report_path).startswith("web-tests/"):
        if (root / str(run.report_path)).resolve() != (candidates[0] / "index.html").resolve():
            raise CleanupRejected("report_path_mismatch", "运行报告路径不属于该场景的项目和运行目录，已停止清理")
    for path in candidates:
        _validate_directory(root, path)
    return [path for path in candidates if path.exists()]


def _snapshots(run: WebTestRun) -> list[dict]:
    config = run.execution_config or {}
    results = [item for item in config.get("scenarios") or [] if isinstance(item, dict)]
    if results:
        # Legacy single-suite execution overwrites its configuration with this result form.
        return results
    selected = [item for item in config.get("selected_scenarios") or [] if isinstance(item, dict)]
    return selected or ([{"web_test_id": str(run.web_test_id)}] if run.web_test_id else [])


def _references(run: WebTestRun, sub_id: UUID) -> tuple[bool, bool]:
    own, shared = False, False
    for item in _snapshots(run):
        scene = str(item.get("scenario_id") or item.get("sub_function_id") or "")
        suite = str(item.get("web_test_id") or "")
        if scene:
            own |= scene == str(sub_id)
            shared |= scene != str(sub_id)
        elif suite and str(run.web_test_id) == suite and run.web_test_id is not None:
            own = True
    if run.web_test_id is None and not any(
        item.get("scenario_id") or item.get("sub_function_id") or item.get("web_test_id")
        for item in _snapshots(run)
    ):
        # Legacy records without ownership metadata cannot be safely attributed.
        raise CleanupRejected("ownership_unknown", f"运行 {run.identifier} 缺少场景归属，拒绝推测删除")
    return own, shared


async def _inventory(session: AsyncSession, sub_function_id: str, *, lock: bool) -> dict[str, Any]:
    try:
        sub_uuid = UUID(sub_function_id)
    except (ValueError, AttributeError) as error:
        raise CleanupRejected("invalid_sub_function_id", "场景 ID 必须是有效 UUID") from error
    query = select(WebSubFunction).where(WebSubFunction.id == sub_uuid)
    sub = (await session.execute(query)).scalar_one_or_none()
    if sub is None:
        raise CleanupRejected("not_found", "场景不存在")
    # All execution and cleanup writers take the project row before a scene.
    # Reversing these locks can deadlock exactly during deletion/re-creation.
    project_query = select(Project).where(Project.id == sub.project_id)
    project = (await session.execute(project_query.with_for_update() if lock else project_query)).scalar_one_or_none()
    if project is None:
        raise CleanupRejected("project_not_found", "场景归属的项目不存在")
    if lock:
        sub = (await session.execute(query.with_for_update())).scalar_one()
    query = select(WebTest).where(WebTest.sub_function_id == sub.id, WebTest.project_id == project.id)
    tests = list((await session.execute(query.with_for_update() if lock else query)).scalars().all())
    if any(test.sub_function_id != sub.id for test in tests):
        raise CleanupRejected("scope_mismatch", "用例库与场景归属不一致，已停止清理")
    # Multi-scenario runs have no web_test_id, hence this bounded project read.
    query = select(WebTestRun).where(WebTestRun.project_id == project.id)
    candidates = list((await session.execute(query.with_for_update() if lock else query)).scalars().all())
    owned, shared = [], []
    test_ids = [test.id for test in tests]
    for run in candidates:
        if run.web_test_id is not None and run.web_test_id not in test_ids:
            # A single-suite run can only belong to its explicitly linked suite.
            # Aggregate runs use web_test_id=None plus scenario snapshots.
            continue
        own, is_shared = _references(run, sub.id)
        if not own:
            # An active run belonging to another scene must not freeze every
            # unrelated scene in this project.
            continue
        if str(run.status).lower() in ACTIVE_RUN_STATUSES:
            # Only a writer producing results for this exact scene conflicts
            # with deleting its definition and artifacts.
            raise CleanupRejected("active_execution", f"当前场景有正在等待或执行的运行: {run.identifier}")
        (shared if is_shared else owned).append(run)
    run_ids = [run.id for run in owned]
    test_ids = [test.id for test in tests]
    result_query = select(WebTestResult).where(WebTestResult.test_run_id.in_(run_ids)) if run_ids else None
    if result_query is not None and lock:
        result_query = result_query.with_for_update()
    results = list((await session.execute(result_query)).scalars().all()) if result_query is not None else []
    result_ids = [result.id for result in results]
    shared_result_query = select(WebTestResult).where(
        WebTestResult.web_test_id.in_(test_ids),
        WebTestResult.test_run_id.not_in(run_ids or [UUID(int=0)]),
    )
    if lock:
        shared_result_query = shared_result_query.with_for_update()
    shared_results = list((await session.execute(shared_result_query)).scalars().all()) if test_ids else []
    shared_result_ids = {result.id for result in shared_results}
    filters = [(Attachment.entity_id == sub.id) & Attachment.entity_type.in_(SCENE_ARTIFACT_TYPES)]
    if run_ids:
        filters.append((Attachment.entity_id.in_(run_ids))
                       & (Attachment.entity_type == AttachmentEntityType.WEB_TEST_REPORT))
    attachment_ids = result_ids + list(shared_result_ids)
    if attachment_ids:
        filters.append((Attachment.entity_id.in_(attachment_ids)) & Attachment.entity_type.in_(
            (AttachmentEntityType.TEST_RESULT, AttachmentEntityType.TEST_STEP_RESULT),
        ))
    query = select(Attachment).where(Attachment.project_id == project.id, or_(*filters))
    attachments = list((await session.execute(query.with_for_update() if lock else query)).scalars().all())
    run_by_id = {run.id: run for run in owned}
    result_parents = {result.id: result.test_run_id for result in results}
    preserved_attachments, removable = [], []
    seen_objects = {}
    for attachment in attachments:
        name = attachment.object_name
        previous = seen_objects.get(name)
        if previous is not None and previous.entity_type == attachment.entity_type and previous.entity_id == attachment.entity_id:
            raise CleanupRejected("scope_mismatch", f"同一实体对象存在重复附件记录: {name}")
        seen_objects[name] = attachment
        if attachment.entity_id in shared_result_ids:
            preserved_attachments.append(attachment)
            continue
        if not _valid_name(name):
            raise CleanupRejected("scope_mismatch", f"附件对象路径无效: {name}")
        if attachment.entity_id == sub.id:
            if not name.startswith(f"web-tests/{project.identifier}/sub-functions/{sub.id}/"):
                raise CleanupRejected("scope_mismatch", f"场景附件对象不属于受控目录: {name}")
        elif attachment.entity_id in run_by_id:
            if name != _run_object(run_by_id[attachment.entity_id], project, name):
                raise CleanupRejected("scope_mismatch", f"运行附件对象与运行目录不匹配: {name}")
        elif attachment.entity_id in result_parents:
            run = run_by_id[result_parents[attachment.entity_id]]
            if name != _run_object(run, project, name):
                raise CleanupRejected("scope_mismatch", "结果附件不属于本场景独占运行")
        else:
            raise CleanupRejected("scope_mismatch", "附件不属于目标场景或其独占运行，已停止清理")
        removable.append(attachment)
    script_paths = [test.script_path for test in tests if test.script_path]
    shared_scripts = list((await session.execute(select(WebTest).where(
        WebTest.sub_function_id != sub.id, WebTest.project_id == project.id,
        WebTest.script_path.in_(script_paths),
    ))).scalars().all()) if script_paths else []
    if shared_scripts:
        raise CleanupRejected("scope_mismatch", "其他场景仍引用目标套件脚本路径，拒绝删除")
    return {"sub": sub, "project": project, "tests": tests, "runs": owned, "shared": shared,
            "attachments": removable, "results": results, "shared_results": shared_results,
            "preserved_attachments": preserved_attachments,
            "preserved_attachment_ids": {item.id for item in preserved_attachments}}


def _summary(scope: dict[str, Any], require_confirmation: bool) -> dict[str, Any]:
    sub = scope["sub"]
    return {"success": True, "requires_confirmation": require_confirmation,
            "sub_function_id": str(sub.id), "scene_identifier": sub.identifier,
            "display_name": sub.display_name,
            "project_identifier": scope["project"].identifier,
            "artifact_counts": {"suites": len(scope["tests"]), "runs": len(scope["runs"]),
                                "attachments": len(scope["attachments"])},
            "artifacts": [_entity_type(item.entity_type) for item in scope["attachments"]],
            "suites": [item.identifier for item in scope["tests"]],
            "removable_runs": [item.identifier for item in scope["runs"]],
            "preserved_shared_runs": [{"id": str(run.id), "identifier": run.identifier,
                                       "reason": "运行包含其他场景，整份原始执行证据保留"} for run in scope["shared"]],
            "protected_results": len(scope["shared_results"]),
            "protected_result_attachments": len(scope["preserved_attachments"]),
            "object_definition_preserved": True}


async def _backup(scope, backup_parent) -> tuple[Path, dict, dict[str, bytes], list[Path]]:
    sub, project = scope["sub"], scope["project"]
    root = webtest_workspace.webtest_root()
    parent = (_BACKUP_ROOT if backup_parent is None else backup_parent).resolve()
    if _inside(root, parent):
        raise CleanupRejected("unsafe_workspace_path", "备份目录不得位于待清理工作区内")
    _validate_directory(parent.parent, parent)
    parent.mkdir(parents=True, exist_ok=True)
    _validate_directory(parent.parent, parent)
    backup = parent / f"{sub.identifier}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{uuid4().hex[:10]}"
    archive = backup / "artifacts.zip"
    backup.mkdir(parents=False, exist_ok=False)
    storage = await _storage()
    object_data, object_records, directories = {}, [], []
    for test in scope["tests"]:
        directory = webtest_workspace.suite_dir(project.identifier, test.identifier)
        expected = root / "tests" / project.identifier / test.identifier
        if directory != expected:
            raise CleanupRejected("unsafe_workspace_path", f"套件路径不符合受控目录约定: {directory}")
        _validate_directory(root, directory)
        if directory.exists():
            directories.append(directory)
    for run in scope["runs"]:
        directories.extend(_run_directories(project, run))
    inventory = []
    for kind, rows in (
        ("suite", scope["tests"]), ("owned_run", scope["runs"]),
        ("owned_result", scope["results"]), ("shared_run", scope["shared"]),
        ("shared_result", scope["shared_results"]),
    ):
        for row in rows:
            related_run = row if kind == "owned_run" or kind == "shared_run" else None
            inventory.append({
                "kind": kind, "id": str(row.id), "identifier": getattr(row, "identifier", None),
                "updated_at": _json(row.updated_at),
                "snapshot": _json(related_run.execution_config) if related_run else None,
            })
    with ZipFile(archive, "x", compression=ZIP_DEFLATED) as package:
        package.writestr("inventory.json", json.dumps(inventory, ensure_ascii=False, indent=2))
        package.writestr("database.json", json.dumps({
            "scene_identifier": sub.identifier, "web_sub_function": _record(sub),
            "web_tests": [_record(item) for item in scope["tests"]],
            "runs": [_record(item) for item in scope["runs"]],
            "results": [_record(item) for item in scope["results"]],
            "attachments": [_record(item) for item in scope["attachments"]],
            "shared_results": [_record(item) for item in scope["shared_results"]],
            "preserved_shared_runs": [_record(run) for run in scope["shared"]],
        }, ensure_ascii=False, indent=2))

        package.writestr("preserved_attachments.json", json.dumps(
            [_record(item) for item in scope["preserved_attachments"]], ensure_ascii=False, indent=2,
        ))

        async def save(name, *, expected_size=None):
            try:
                content = await storage["download"](name)
            except (MinIOError, OSError) as error:
                try:
                    exists = await storage["exists"](name)
                except Exception as exists_error:
                    raise CleanupRejected("backup_failed", f"无法核实对象 {name}: {exists_error}") from exists_error
                if exists:
                    raise CleanupRejected("backup_failed", f"对象 {name} 备份失败: {error}") from error
                object_records.append({"object_name": name, "status": "missing", "detail": str(error)})
                return
            if expected_size is not None and len(content) != expected_size:
                raise CleanupRejected("backup_failed", f"附件对象大小已变化，拒绝删除: {name}")
            object_data[name] = content
            package.writestr(f"objects/{name}", content)
            object_records.append({"object_name": name, "status": "present", "size": len(content),
                                   "sha256": hashlib.sha256(content).hexdigest()})

        for attachment in scope["attachments"]:
            await save(attachment.object_name, expected_size=attachment.file_size)
        for run in scope["runs"]:
            for listed in await storage["list"](_run_prefix(project, run)):
                name = listed["object_name"]
                if _run_object(run, project, name) is None:
                    raise CleanupRejected("scope_mismatch", f"不同意范围的运行对象: {name}")
                if name not in object_data:
                    await save(name)
            report = _run_object(run, project, run.report_path)
            if report and report not in object_data:
                object_records.append({"object_name": report, "status": "missing"})
        for index, directory in enumerate(directories):
            for path in sorted(directory.rglob("*")):
                if path.is_file():
                    package.write(path, f"workspace/{index}/{path.relative_to(directory).as_posix()}")
    with ZipFile(archive) as package:
        corrupt = package.testzip()
        if corrupt:
            raise CleanupRejected("backup_failed", f"备份压缩包校验失败: {corrupt}")
        for record in object_records:
            if record["status"] == "present" and hashlib.sha256(package.read("objects/" + record["object_name"])).hexdigest() != record["sha256"]:
                raise CleanupRejected("backup_failed", "对象备份哈希与原始下载内容不一致")
    manifest = {"archive": archive.name, "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                "scene": sub.identifier, "created_at": datetime.now(timezone.utc).isoformat(),
                "objects": object_records, "local_directories": [str(path) for path in directories]}
    (backup / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return backup, manifest, object_data, directories


async def _require_shared_evidence_schema(session: AsyncSession) -> None:
    """Reject before backup or deletion when the live database can cascade evidence.

    SQLite preserves the modeled SET NULL when creating its isolated tables. Production
    PostgreSQL may lag behind the model, which must never be treated as migrated merely
    because source declarations have changed.
    """
    def schema_mismatch(sync_session) -> dict[str, Any]:
        violations = {}
        inspector = inspect(sync_session.connection())
        for table in (WebTestRun.__tablename__, WebTestResult.__tablename__):
            nullable = next((column["nullable"] for column in inspector.get_columns(table)
                             if column["name"] == "web_test_id"), None)
            actions = {foreign["options"].get("ondelete", "").lower()
                       for foreign in inspector.get_foreign_keys(table)
                       if foreign["constrained_columns"] == ["web_test_id"]}
            if nullable is not True or actions != {"set null"}:
                violations[table] = {"web_test_id_nullable": nullable, "ondelete": sorted(actions)}
        return violations

    violations = await session.run_sync(schema_mismatch)
    if violations:
        raise CleanupRejected(
            "schema_migration_required",
            f"真实数据库尚未保留共享证据，禁止确认清理；需先审核并应用迁移: {violations}",
        )


async def _commit_state(probe: AsyncSession, scope, reference) -> str:
    """Use the pre-opened, independent read session under READ COMMITTED."""
    ids = [UUID(str(item)) for item in reference["test_ids"]]
    scene_id = UUID(str(reference["scene_id"]))
    try:
        if reference.get("delete_definition") and await probe.get(WebSubFunction, scene_id) is not None:
            await probe.rollback()
            return "rolled_back"
        removed_suite = not ids or (await probe.execute(select(WebTest.id).where(
            WebTest.id.in_(ids),
        ))).first() is None
        total_cases = 0 if reference.get("delete_definition") else await probe.scalar(
            select(WebSubFunction.total_test_cases).where(WebSubFunction.id == scene_id),
        )
        await probe.rollback()  # Release the read transaction before recovery.
        if removed_suite and total_cases == 0:
            return "committed"
        return "rolled_back"
    except BaseException:
        # Network/driver errors are not evidence of a rollback.  Returning a
        # falsely negative state would restore old objects over a newer run.
        logging.getLogger(__name__).exception("Unable to classify cleanup commit")
        return "unknown"


async def _abort_cleanup(session, probe, scope, references, storage, deleted_objects, object_data, moves, backup, error) -> None:
    """Rollback, classify commit, and only then decide whether recovery is safe."""
    await _settled(session.rollback())
    # Rollback expires pending model state. Do not assign fabricated counters
    # here: a subsequent SELECT in the same session could otherwise commit them.
    # The independent probe below is the only source of commit classification.
    if probe is None:
        errors = await _settled(_recover(storage, deleted_objects, object_data, moves, backup,
                                        root=webtest_workspace.webtest_root()))
        if errors:
            raise CleanupRejected("recovery_failed", f"数据库无需提交；对象/目录恢复失败: {errors}; 备份位于 {backup}") from error
        return
    commit_state = await _settled(_commit_state(probe, scope, references))
    if commit_state == "committed":
        raise CleanupRejected("compensation_required",
                              f"数据库已提交，禁止用旧备份覆盖新状态；备份保留在 {backup}: {error}") from error
    if commit_state == "unknown":
        raise CleanupRejected("commit_state_unknown",
                              f"提交状态未知，停止外部补偿；备份保留在 {backup}: {error}") from error
    errors = await _settled(_recover(storage, deleted_objects, object_data, moves, backup,
                                    root=webtest_workspace.webtest_root()))
    detail = f"；补偿恢复异常: {errors}" if errors else "；已恢复已删除对象和已移动目录"
    raise CleanupRejected("cleanup_incomplete", f"清理未完成；备份保留在 {backup}{detail}: {error}") from error


async def _recover(storage, deleted_objects, object_data, moves, backup, *, root) -> list[str]:
    errors = []
    for name in deleted_objects:
        try:
            await _settled(storage["restore"](name, object_data[name]))
            content = await _settled(storage["download"](name))
            if hashlib.sha256(content).digest() != hashlib.sha256(object_data[name]).digest():
                errors.append(f"对象恢复后哈希不一致: {name}")
        except BaseException as error:
            errors.append(f"对象恢复失败 {name}: {error}")
    recovery_root = backup / "removed-workspace"
    _validate_directory(backup, recovery_root)
    recovery_root.mkdir(exist_ok=True)
    _validate_directory(backup, recovery_root)
    for original, destination in reversed(moves):
        try:
            _validate_directory(root, original)
            _validate_directory(backup / "removed-workspace", destination)
            if not _reparse_point(destination) and not destination.exists():
                errors.append(f"底层目录操作完成后未产生恢复来源，需使用 artifacts.zip: {original}")
                continue
            if original.exists() or _reparse_point(original):
                raise CleanupRejected("recovery_conflict", f"原目录已存在，备份位于 {destination}")
            original.parent.mkdir(parents=True, exist_ok=True)
            await _settled(asyncio.to_thread(shutil.move, str(destination), str(original)))
        except BaseException as error:
            errors.append(f"目录恢复失败 {original}: {error}")
    try:
        (backup / "recovery.json").write_text(json.dumps(
            {"recovery_errors": errors}, ensure_ascii=False, indent=2,
        ), encoding="utf-8")
    except BaseException as error:
        errors.append(f"恢复凭据写入失败: {error}")
    return errors


def _read_backup_snapshots(backup: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    try:
        with ZipFile(backup / "artifacts.zip") as package:
            database = json.loads(package.read("database.json"))
            attachments = json.loads(package.read("preserved_attachments.json"))
        if not isinstance(database, dict) or not isinstance(attachments, list):
            raise TypeError("备份数据库或附件快照的结构不是预期对象")
        return database, attachments
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise CleanupRejected("verification_failed", f"无法读取清理前备份快照: {backup}") from error


def _same_except_suite_link(actual: dict[str, Any], original: dict[str, Any]) -> bool:
    """Allow only unlinking and the audit timestamp maintained by the database."""
    unlinked = actual.get("web_test_id") is None
    actual["web_test_id"] = original["web_test_id"]
    # Do not relax this comparison to ignore arbitrary updates: configuration,
    # reports, status and execution evidence must remain byte-for-byte identical.
    actual["updated_at"] = original["updated_at"]
    return unlinked and actual == original


def _same_evidence_record(live: Any, original: dict[str, Any]) -> bool:
    return _record(live) == original


async def _check_definition_parent(session, scope, *, lock: bool) -> None:
    """Validate the parent without any object or database deletion yet."""
    query = select(WebFunction).where(WebFunction.id == scope["sub"].function_id)
    parent = (await session.execute(query.with_for_update() if lock else query)).scalar_one_or_none()
    if parent is None or parent.project_id != scope["project"].id or parent.total_sub_functions < 1:
        raise CleanupRejected("scope_mismatch", "场景的父功能不存在、跨项目或计数异常，未开始删除")
    scope["parent"] = parent
    scope["parent_previous_count"] = parent.total_sub_functions


async def _verify_clear(session, scope, backup, object_data, directories, storage):
    scope["_backup_database"], scope["_backup_attachments"] = _read_backup_snapshots(backup)
    scope["_original_shared_ids"] = {item.id for item in scope["shared"]}
    scene_summary = _summary(scope, False)
    if scope.get("delete_definition"):
        if await session.scalar(select(WebSubFunction.id).where(
            WebSubFunction.id == UUID(scene_summary["sub_function_id"]),
        )) is not None:
            raise CleanupRejected("verification_failed", f"场景定义提交后仍存在；备份保留在 {backup}")
        live_scope = {"tests": [], "runs": [], "attachments": [], "shared_results": [], "shared": []}
    else:
        live_scope = await _inventory(session, scene_summary["sub_function_id"], lock=False)
    newly_created = any(item.id not in scope["_original_shared_ids"] for item in live_scope["shared"])
    if live_scope["tests"] or live_scope["runs"] or live_scope["attachments"] or live_scope["shared_results"] or newly_created:
        raise CleanupRejected("verification_failed", f"删除后仍有目标成果记录或新共享证据；备份保留在 {backup}")
    names = set(object_data)
    prefix = f"web-tests/{scene_summary['project_identifier']}/sub-functions/{scene_summary['sub_function_id']}/"
    for listed in await storage["list"](prefix):
        names.add(listed["object_name"])
    for run in scope["runs"]:
        run_prefix = _run_prefix(scope["project"], run)
        for listed in await storage["list"](run_prefix):
            name = listed["object_name"]
            if _run_object(run, scope["project"], name) is not None:
                names.add(name)
        if await session.scalar(select(WebTestRun.id).where(WebTestRun.id == run.id)) is not None:
            raise CleanupRejected("verification_failed", "目标运行仍存在")
    for original in scope["_backup_database"]["preserved_shared_runs"]:
        actual = (await session.execute(select(WebTestRun).where(WebTestRun.id == UUID(original["id"])))).scalar_one_or_none()
        if actual is None:
            raise CleanupRejected("verification_failed", f"共享运行被意外修改: {original['identifier']}; 备份位于 {backup}")
        actual = _record(actual)
        differences = {
            key: {"before": original[key], "after": actual.get(key)}
            for key in original if original[key] != actual.get(key) and key != "updated_at"
        }
        if not _same_except_suite_link(actual, original):
            raise CleanupRejected(
                "verification_failed",
                f"共享运行被意外修改: {original['identifier']}; 字段差异: {differences}; 备份位于 {backup}",
            )
        # ``updated_at`` is normal audit metadata and may also be advanced by a
        # concurrent reader. It is not execution evidence; all other columns have
        # already been compared strictly above, including status/configuration.
    if scope.get("delete_definition"):
        parent_reference = scope["_parent_reference"]
        parent_id = parent_reference["id"]
        parent = (await session.execute(select(WebFunction).where(WebFunction.id == parent_id))).scalar_one_or_none()
        if parent is None or parent.total_sub_functions != parent_reference["previous_count"] - 1:
            raise CleanupRejected("verification_failed", f"父功能场景计数提交后不正确；备份保留在 {backup}")
    for result_id, expected in {
        UUID(row["id"]): row for row in scope["_backup_database"]["shared_results"]
    }.items():
        live = (await session.execute(select(WebTestResult).where(WebTestResult.id == result_id))).scalar_one_or_none()
        if live is None or not _same_except_suite_link(_record(live), expected):
            raise CleanupRejected("verification_failed", f"共享结果被意外修改或删除: {result_id}")
    for attachment_id, original in {
        UUID(row["id"]): row for row in scope["_backup_attachments"]
    }.items():
        live = (await session.execute(select(Attachment).where(Attachment.id == attachment_id))).scalar_one_or_none()
        if live is None or not _same_evidence_record(live, original):
            raise CleanupRejected("verification_failed", "共享结果附件被意外删除或修改")
    remaining = [name for name in names if await storage["exists"](name)]
    remaining_directories = [str(path) for path in directories if path.exists() or _reparse_point(path)]
    if remaining or remaining_directories:
        raise CleanupRejected("verification_failed", f"删除后仍检测到对象 {remaining} 或目录 {remaining_directories}；备份保留在 {backup}")


@asynccontextmanager
async def _commit_probe(session_factory, reference):
    """Close the pre-opened independent read session on every exit path."""
    test_ids = reference["test_ids"]
    if not test_ids and not reference.get("delete_definition"):
        yield None
        return
    async with session_factory() as probe:
        before = (await probe.execute(select(WebTest.id).where(WebTest.id.in_(test_ids)))).first()
        if reference.get("delete_definition"):
            if await probe.get(WebSubFunction, reference["scene_id"]) is None:
                raise CleanupRejected("not_found", "场景已删除，无需重试；请刷新场景列表")
        elif before is None:
            raise CleanupRejected("concurrent_change", "确认前原套件已不存在，停止删除；请重新盘点")
        yield probe


async def _clear_confirmed(session, scope, *, expected_identifier, backup_parent, session_factory=async_session_factory):
    if expected_identifier != scope["sub"].identifier:
        await session.rollback()
        raise CleanupRejected("confirmation_mismatch", "expected_identifier 必须与数据库当前场景编号精确匹配")
    await _require_shared_evidence_schema(session)
    try:
        backup, manifest, object_data, directories = await _backup(scope, backup_parent)
    except BaseException as error:
        await session.rollback()
        if isinstance(error, CleanupRejected):
            raise
        raise CleanupRejected("backup_failed", f"备份未完成，未开始删除: {error}") from error
    storage = await _storage()
    scene_summary = _summary(scope, False)
    scene_id = scope["sub"].id
    parent_reference = {
        "id": scope["parent"].id, "previous_count": scope["parent_previous_count"],
    } if scope.get("delete_definition") else None
    scope["_parent_reference"] = parent_reference
    deleted = {"suites": [], "runs": [], "attachment_records": [], "objects": []}
    deleted_objects, moves = [], []
    test_ids, run_ids = [test.id for test in scope["tests"]], [
        run.id for run in scope["runs"]
    ]
    commit_reference = {
        "test_ids": test_ids, "scene_id": scene_id,
        "delete_definition": bool(scope.get("delete_definition")),
    }
    shared_ids = [run.id for run in scope["shared"] if run.web_test_id in set(test_ids)]
    async with _commit_probe(session_factory, commit_reference) as probe:
        try:
            for name in sorted(object_data):
                content = await _settled(storage["download"](name))
                if hashlib.sha256(content).digest() != hashlib.sha256(object_data[name]).digest():
                    raise CleanupRejected("cleanup_incomplete", f"备份后对象内容已变化，停止删除: {name}")
                deleted_objects.append(name)
                deleted["objects"].append(name)
                await _settled(storage["delete"](name))
                if await _settled(storage["exists"](name)):
                    raise CleanupRejected("cleanup_incomplete", f"对象存储未确认删除: {name}")
            for directory in directories:
                destination = backup / "removed-workspace" / uuid4().hex
                moves.append((directory, destination))
                await _settled(asyncio.to_thread(shutil.move, str(directory), str(destination)))
                if directory.exists() or not destination.is_dir():
                    raise CleanupRejected("cleanup_incomplete", f"目录移动未完成: {directory}")
            if shared_ids:
                await session.execute(update(WebTestRun).where(WebTestRun.id.in_(shared_ids)).values(
                    web_test_id=None,
                ))
            if test_ids:
                retained = select(WebTestResult.id).where(
                    WebTestResult.web_test_id.in_(test_ids),
                    WebTestResult.test_run_id.not_in(run_ids or [UUID(int=0)]),
                )
                await session.execute(update(WebTestResult).where(WebTestResult.id.in_(retained)).values(
                    web_test_id=None,
                ))
            for attachment in scope["attachments"]:
                deleted["attachment_records"].append(str(attachment.id))
                await session.delete(attachment)
            for run in scope["runs"]:
                deleted["runs"].append(run.identifier)
                await session.delete(run)
            for test in scope["tests"]:
                deleted["suites"].append(test.identifier)
                await session.delete(test)
            scope["sub"].total_test_cases = 0
            scope["sub"].total_test_runs = len(scope["shared"])
            latest = max(scope["shared"], key=lambda run: run.created_at, default=None)
            scope["sub"].last_run_status = latest.status if latest else None
            if scope.get("delete_definition"):
                deleted["definition"] = scene_summary["scene_identifier"]
                scope["parent"].total_sub_functions = parent_reference["previous_count"] - 1
                await session.delete(scope["sub"])
                await session.flush()
                if await session.get(WebSubFunction, scene_id) is not None:
                    raise RuntimeError("场景定义删除未生效")
            # Do not access ORM attributes after this point. _backup() touches
            # filesystem data and many adapters reset ORM values when reading.
            # Everything required for summary/recovery/verification was captured
            # above; commit() may safely expire all remaining ORM attributes.
            await session.commit()
        except BaseException as error:
            await _abort_cleanup(
                session, probe, scope, commit_reference, storage,
                deleted_objects, object_data, moves, backup, error,
            )
    try:
        await _verify_clear(session, scope, backup, object_data, directories, storage)
    except BaseException as error:
        if isinstance(error, CleanupRejected):
            raise
        raise CleanupRejected("verification_failed", f"数据库变更已提交，但清理核验失败: {error}; 备份保留在 {backup}，不得宣称已回滚") from error
    result = _summary(scope, False)
    result.update({"deleted": deleted,
                   "missing_objects": [item["object_name"] for item in manifest["objects"] if item["status"] == "missing"],
                   "backup_path": str(backup), "backup_manifest": str(backup / "manifest.json"),
                   "moved_workspace_count": len(directories),
                   "object_definition_preserved": not scope.get("delete_definition", False),
                   "verification": {"database_empty": True, "objects_absent": True, "workspaces_absent": True,
                                    **({"definition_absent": True, "parent_count_updated": True}
                                       if scope.get("delete_definition") else {})},
                   "message": "场景及其专属成果已删除，备份已保留；共享运行及证据未删除"
                              if scope.get("delete_definition") else "场景专属成果已清理，场景定义保留",
                   "requires_confirmation": False,
                   "transaction_committed": True, "recovery_errors": []})
    return result


async def clear_sub_function_artifacts(session: AsyncSession, sub_function_id: str, *, confirm: bool = False,
                                       expected_identifier: str | None = None, backup_parent: Path | None = None,
                                       session_factory=async_session_factory,
                                       authorization_check=None) -> dict:
    """Never remove the scene definition, shared execution evidence, or unrelated artifacts.

    The service intentionally does not mint permissions. Only the MCP wrapper
    supplies an authorization callback with the real project from this inventory.
    """
    scope = await _inventory(session, sub_function_id, lock=confirm)
    if not confirm:
        return _summary(scope, True)
    if authorization_check is not None:
        failure = authorization_check(scope["project"].identifier)
        if failure is not None:
            await session.rollback()
            return failure
    return await _clear_confirmed(
        session, scope, expected_identifier=expected_identifier,
        backup_parent=backup_parent, session_factory=session_factory,
    )


async def delete_sub_function_with_artifacts(
    session: AsyncSession,
    project_identifier: str,
    sub_function_id: str,
    *,
    confirm: bool = False,
    expected_identifier: str | None = None,
    backup_parent: Path | None = None,
    session_factory=async_session_factory,
) -> dict:
    """Human-confirmed UI deletion of one scene and its exclusively owned artifacts.

    This entry point never mints AI permissions. The route requires the project,
    current scene identifier, and an explicit confirmation body. The database,
    object storage and local workspace still follow backup-first compensation.
    """
    if not isinstance(confirm, bool):
        raise CleanupRejected("confirmation_required", "删除确认必须是布尔值")
    project = (await session.execute(select(Project).where(
        Project.identifier == project_identifier,
    ))).scalar_one_or_none()
    if project is None:
        raise CleanupRejected("project_not_found", "当前项目不存在")
    scope = await _inventory(session, sub_function_id, lock=confirm)
    if scope["project"].id != project.id:
        await session.rollback()
        raise CleanupRejected("scope_mismatch", "场景不存在或不属于当前项目，未开始删除")
    await _check_definition_parent(session, scope, lock=confirm)
    if not confirm:
        result = _summary(scope, True)
        result["message"] = "请确认当前场景及其专属成果的删除范围，提交后才会执行备份和删除"
        return result
    scope["delete_definition"] = True
    result = await _clear_confirmed(
        session, scope, expected_identifier=expected_identifier,
        backup_parent=backup_parent, session_factory=session_factory,
    )
    return result


@tool
async def clear_web_sub_function_artifacts(sub_function_id: str, expected_identifier: str, confirm: bool = False) -> dict:
    """清理一个场景的计划、用例、脚本、套件和其独占报告，先备份再删除。

    共享给其他场景的运行会完整保留。场景定义、功能、数据集和其他角色成果不变。
    confirm=true 还要求下一条真实用户消息明确确认该场景编号，不能替代人工授权。
    """
    from langchain_core.runnables import ensure_config
    from deeptutor.testlab_backend.services.destructive_confirmation import operation_allowed
    config = ensure_config()

    def authorize(project_identifier: str):
        allowed, code = operation_allowed(
            config, action="clear_web_sub_function_artifacts",
            project_identifier=project_identifier, sub_function_id=sub_function_id,
            expected_identifier=expected_identifier,
        )
        if not allowed:
            return {"success": False, "code": code,
                    "error": f"请先预览，再在下一条用户消息明确写出“确认清理场景 {expected_identifier}”；不能仅凭工具参数清理"}
        return None

    if not isinstance(confirm, bool):
        return {"success": False, "code": "confirmation_required", "error": "confirm 必须是布尔值 true，不能以字符串代替"}
    async with async_session_factory() as session:
        try:
            return await clear_sub_function_artifacts(
                session, sub_function_id, confirm=confirm,
                expected_identifier=expected_identifier, authorization_check=authorize,
            )
        except CleanupRejected as error:
            await session.rollback()
            return {"success": False, "code": error.code, "error": str(error)}
