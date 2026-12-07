"""Stable identity and artifact ownership for API cases."""
from __future__ import annotations

import logging
import os
from pathlib import Path
import re
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.models.api_case import APICase
from deeptutor.testlab_backend.models.api_test import APITest
from deeptutor.testlab_backend.models.project import Project

logger = logging.getLogger(__name__)


async def allocate_case_no(db: AsyncSession, project_id: UUID) -> str:
    """Allocate the next project-local number while holding the project row lock.

    On PostgreSQL the transaction-level lock remains held while the caller
    commits the insert. The caller must propagate commit failures. Existing
    duplicate numbers are retained for a separately reviewed data migration.
    """
    project = (
        await db.execute(
            select(Project).where(Project.id == project_id).with_for_update()
        )
    ).scalar_one_or_none()
    if project is None:
        raise ValueError("项目不存在")
    numbers = (
        await db.execute(
            select(APICase.case_no).where(
                APICase.project_id == project_id,
                APICase.case_no.isnot(None),
            )
        )
    ).scalars().all()
    largest = max(
        (int(match.group(1)) for no in numbers if (match := re.fullmatch(r"AC-(\d+)", no or ""))),
        default=0,
    )
    return f"AC-{largest + 1:03d}"


def case_script_path(case: APICase, project: Project, root: Path) -> Path:
    """A case UUID, not a renameable/non-unique display number, owns a file."""
    slug = re.sub(r"[^a-z0-9_]+", "_", (case.case_no or "case").lower()).strip("_")
    return root / "tests" / project.identifier / f"test_{slug}_{case.id.hex[:12]}.py"


def case_test_identifier(project: Project, case: APICase) -> str:
    return f"{project.identifier[:30]}-CASE-{case.id.hex[:12]}"


async def bind_case_script(
    db: AsyncSession,
    project: Project,
    case: APICase,
    path: Path,
    root: Path,
    generated_by: str,
    generation_params: dict | None = None,
    task_id: str | None = None,
) -> str:
    """Bind exactly one execution record to a case; reject legacy ambiguous links."""
    if task_id is not None:
        from deeptutor.testlab_backend.services.case_gen_state import assert_task_owner

        await assert_task_owner(db, task_id)
    relative = str(path.relative_to(root)).replace("\\", "/")
    row = await db.get(APICase, case.id, with_for_update=True)
    if row is None:
        raise ValueError("用例不存在")
    api_test = await db.get(APITest, row.api_test_id) if row.api_test_id else None
    if api_test is None:
        candidates = (
            await db.execute(
                select(APITest).where(
                    APITest.project_id == project.id,
                    APITest.test_config["case_id"].astext == str(row.id),
                )
            )
        ).scalars().all()
        if len(candidates) > 1:
            raise ValueError("用例关联了多条执行记录，请先修复关联，不能自动选择")
        api_test = candidates[0] if candidates else None
    if api_test is not None and (
        api_test.project_id != project.id
        or (api_test.test_config or {}).get("case_id") != str(row.id)
    ):
        raise ValueError("执行记录已归属其他用例，拒绝覆盖其脚本和关联")
    if api_test is None:
        api_test = APITest(
            project_id=project.id,
            identifier=case_test_identifier(project, row),
            test_config={"case_id": str(row.id)},
        )
        db.add(api_test)
    api_test.name = row.title[:200]
    api_test.description = f"由 {generated_by} 生成，关联用例 {row.case_no}"
    api_test.script_path = str(path)
    api_test.script_format = "pytest"
    api_test.script_language = "python"
    api_test.generated_by_agent = generated_by
    if generation_params is not None:
        api_test.generation_params = generation_params
    config = dict(api_test.test_config or {})
    if config.get("case_id") not in (None, str(row.id)):
        raise ValueError("执行记录属于其他用例，拒绝改写")
    config["case_id"] = str(row.id)
    api_test.test_config = config
    api_test.total_endpoints = len(row.endpoint_ids or []) or 1
    api_test.total_scenarios = 1 if row.is_scenario else 0
    await db.flush()
    row.api_test_id = api_test.id
    row.script_path = relative
    row.script_stale = False
    await db.commit()
    return relative


async def publish_case_script(
    db: AsyncSession,
    project: Project,
    case: APICase,
    root: Path,
    code: str,
    generated_by: str,
    generation_params: dict | None = None,
    task_id: str | None = None,
) -> str:
    """Write a UUID-owned file before atomically committing its DB binding.

    The previous content remains recoverable if either the file operation or DB
    commit fails. No execution record, run history, or unrelated script is deleted.
    """
    case_id = case.id
    expected_path = case_script_path(case, project, root)
    pending = expected_path.with_name(f".{expected_path.name}.{os.getpid()}.{id(code):x}.pending")
    previous: bytes | None = None
    had_previous = False
    published = False
    pending.parent.mkdir(parents=True, exist_ok=True)
    try:
        pending.write_text(code, encoding="utf-8")
        if expected_path.exists():
            previous = await db.run_sync(lambda _: expected_path.read_bytes())
            had_previous = True
        await db.run_sync(lambda _: os.replace(pending, expected_path))
        published = True
        await bind_case_script(
            db, project, case, expected_path, root, generated_by, generation_params, task_id,
        )
        return str(expected_path.relative_to(root)).replace("\\", "/")
    except Exception as exc:
        await db.rollback()
        if published:
            # Rollback cannot restore files. Recover the prior bytes before any
            # best-effort stale-state commit, preserving the primary error.
            try:
                await db.run_sync(
                    lambda _: expected_path.unlink() if not had_previous
                    else expected_path.write_bytes(previous),
                )
            except OSError as restore_error:
                logger.error("API case script restore failed for %s: %s", case_id, restore_error)
                raise RuntimeError(
                    f"脚本发布失败且文件恢复失败：{restore_error}；请人工核对 {expected_path}"
                ) from exc
        from deeptutor.testlab_backend.services.case_gen_state import TaskOwnerLost

        if isinstance(exc, TaskOwnerLost):
            raise
        # Re-query both rows because rollback expires attributes on new APITest rows.
        row = await db.get(APICase, case_id)
        current = await db.get(APITest, row.api_test_id) if row and row.api_test_id else None
        if current is not None and str(current.script_path) == str(expected_path):
            current.generation_params = {
                **(current.generation_params or {}),
                "artifact_state": "write_or_bind_failed",
            }
        if row is not None:
            row.script_stale = True
        await db.commit()
        raise
    finally:
        await db.run_sync(lambda _: pending.unlink(missing_ok=True))
