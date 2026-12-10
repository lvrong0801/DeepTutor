"""Persistent API case generation state and replayable event history.

Only the backend owns runners. The single-owner backend assumes responsibility
for in-flight tasks on startup and explicitly cancels their lost in-memory runners;
an ephemeral agent process must never claim or mutate another owner's runner.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hmac
import logging
import os
from uuid import UUID, uuid4

from fastapi import Request
from sqlalchemy import select

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.models.case_gen_runtime import CaseGenBackendOwner, CaseGenTaskState

logger = logging.getLogger(__name__)
_OWNER_ID = f"backend-{os.getpid()}-{uuid4().hex[:12]}"
_OWNER_GENERATION: int | None = None
_HEARTBEAT: asyncio.Task | None = None


class TaskOwnerLost(RuntimeError):
    """The old backend must stop emitting after another owner has recovered it."""


def current_owner() -> tuple[str, int]:
    if _OWNER_GENERATION is None:
        raise RuntimeError("backend API case task owner尚未启动")
    return _OWNER_ID, _OWNER_GENERATION


_LEASE_SECONDS = 90


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _pid_exists(pid: int) -> bool | None:
    """Report local liveness of `pid`; None when it cannot be determined."""
    if pid <= 0:
        return None
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            # 5 = 进程存在但当前进程无权查询(含更高级别完整性);87 = PID 不存在
            return ctypes.get_last_error() == 5
        try:
            exit_code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return None
            return exit_code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None
    return True


def _owner_pid_alive(owner_id: str | None) -> bool | None:
    """True/False when the recorded owner's backend process is locally alive/dead, else None."""
    if not owner_id:
        return None
    parts = owner_id.split("-")
    if len(parts) < 3 or parts[0] != "backend":
        return None
    try:
        pid = int(parts[1])
    except ValueError:
        return None
    return _pid_exists(pid)


async def assert_task_owner(db, task_id: str | None = None) -> None:
    """Check the fencing token before each task-state/artifact write."""
    owner_id, generation = current_owner()
    owner = await db.get(CaseGenBackendOwner, 1, with_for_update=True)
    if (
        owner is None or owner.generation != generation
        or owner.owner_id != owner_id or _utc(owner.expires_at) <= datetime.now(timezone.utc)
    ):
        raise TaskOwnerLost("backend任务宿主租约已变更；旧执行器已失去写入权")
    if task_id is not None:
        task = (
            await db.execute(select(CaseGenTaskState).where(
                CaseGenTaskState.task_id == task_id,
            ).with_for_update())
        ).scalar_one_or_none()
        if task is None or task.generation != generation or task.owner_id != owner_id:
            raise TaskOwnerLost("任务已被其他backend宿主接管，拒绝继续写入")


async def is_internal_task_actor(db, request: Request, user_id: UUID) -> bool:
    """Only a verified internal credential may delegate the project creator identity."""
    from deeptutor.testlab_backend.config.settings import settings
    from deeptutor.testlab_backend.models.user import User

    token = settings.internal_api_token
    supplied = request.headers.get("X-Internal-Token") or ""
    return (
        bool(token)
        and hmac.compare_digest(supplied, token)
        and str(user_id) == settings.default_user_id
        and await db.get(User, user_id) is not None
    )


async def task_in_project(task_id: str, project_id: UUID) -> bool:
    async with async_session_factory() as session:
        return (await session.execute(select(CaseGenTaskState.task_id).where(
            CaseGenTaskState.task_id == task_id,
            CaseGenTaskState.project_id == project_id,
        ))).scalar_one_or_none() is not None


async def start_task_owner() -> int:
    global _OWNER_GENERATION, _HEARTBEAT
    await stop_task_owner()
    generation = 0
    async with async_session_factory() as session:
        async with session.begin():
            owner = await session.get(CaseGenBackendOwner, 1, with_for_update=True)
            now = datetime.now(timezone.utc)
            if owner is not None and _utc(owner.expires_at) > now:
                # 硬杀或崩溃的旧宿主不会释放租约,未到期前必须先确认其进程是否还活着,
                # 否则 restart 会在 90 秒租约窗口内反复启动失败。
                if _owner_pid_alive(owner.owner_id) is not False:
                    remaining = max(0, int((_utc(owner.expires_at) - now).total_seconds()))
                    raise RuntimeError(
                        "另有活跃 backend 持有API用例生成宿主租约，不能误取消其任务"
                        f"（owner={owner.owner_id}, 剩余 {remaining}s）"
                    )
                logger.warning(
                    "接管陈旧租约: 记录持有者 %s 的 backend 进程已不存在 (generation %s)",
                    owner.owner_id, owner.generation,
                )
            generation = (owner.generation if owner else 0) + 1
            if owner is None:
                owner = CaseGenBackendOwner(id=1, generation=generation, owner_id=_OWNER_ID, expires_at=now)
                session.add(owner)
            owner.generation = generation
            owner.owner_id = _OWNER_ID
            owner.expires_at = now + timedelta(seconds=_LEASE_SECONDS)
            tasks = (
                await session.execute(select(CaseGenTaskState).where(
                    CaseGenTaskState.status.in_(["pending", "running"]),
                ).with_for_update())
            ).scalars().all()
            for task in tasks:
                task.owner_id = _OWNER_ID
                task.generation = generation
                task.status = "cancelled"
                task.error = "原执行器已停止，后端已接管并收口；已生成的部分用例与脚本保留"
                task.event_seq += 1
                task.events = [*(task.events or []), {
                    "seq": task.event_seq, "type": "cancelled", "message": task.error,
                }]
    _OWNER_GENERATION = generation

    async def heartbeat():
        while True:
            await asyncio.sleep(_LEASE_SECONDS // 3)
            try:
                async with async_session_factory() as session:
                    async with session.begin():
                        owner = await session.get(CaseGenBackendOwner, 1, with_for_update=True)
                        if owner is None or owner.generation != _OWNER_GENERATION or owner.owner_id != _OWNER_ID:
                            logger.critical("backend API generation owner lease lost")
                            return
                        owner.expires_at = datetime.now(timezone.utc) + timedelta(seconds=_LEASE_SECONDS)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("backend API generation owner heartbeat failed")
    _HEARTBEAT = asyncio.create_task(heartbeat(), name="api-case-owner-heartbeat")
    return len(tasks)


async def stop_task_owner() -> None:
    """Stop heartbeats, release this owner's lease, then fence later writes."""
    global _HEARTBEAT, _OWNER_GENERATION
    if _HEARTBEAT is not None:
        _HEARTBEAT.cancel()
        try:
            await _HEARTBEAT
        except asyncio.CancelledError:
            pass
        _HEARTBEAT = None
    generation = _OWNER_GENERATION
    try:
        if generation is not None:
            async with async_session_factory() as session:
                async with session.begin():
                    owner = await session.get(CaseGenBackendOwner, 1, with_for_update=True)
                    if (
                        owner is not None and owner.owner_id == _OWNER_ID
                        and owner.generation == generation
                    ):
                        owner.expires_at = datetime.now(timezone.utc)
    except Exception:
        # A release failure must not leave this process writing as a live owner.
        logger.exception("backend API generation owner lease release failed")
    finally:
        _OWNER_GENERATION = None


async def create_task_state(
    task_id: str, project_id: UUID, payload: dict | None = None,
) -> None:
    owner_id, generation = current_owner()
    async with async_session_factory() as session:
        async with session.begin():
            await assert_task_owner(session)
            session.add(CaseGenTaskState(
                task_id=task_id, project_id=project_id, status="pending", owner_id=owner_id,
                generation=generation, payload=payload, events=[],
            ))


async def append_event(task_id: str, frame: dict) -> None:
    """Persist exact frames, fencing stale writers in the same transaction."""
    owner_id, generation = current_owner()
    async with async_session_factory() as session:
        async with session.begin():
            # All writers lock the owner before the task, preventing cross-lock cycles.
            await assert_task_owner(session)
            row = (
                await session.execute(
                    select(CaseGenTaskState).where(CaseGenTaskState.task_id == task_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if row is None:
                return
            if row.generation != generation or row.owner_id != owner_id:
                raise TaskOwnerLost("任务已被其他backend宿主接管，拒绝继续写入")
            seq = int(frame.get("seq") or 0)
            if seq <= row.event_seq or any(
                event.get("seq") == seq for event in (row.events or [])
            ):
                return
            row.events = [*(row.events or []), dict(frame)]
            row.event_seq = seq
            row.updated_at = datetime.now(timezone.utc)
            event_type = frame.get("type")
            if frame.get("stage") in ("research", "points", "cases", "scripts"):
                row.current_stage = frame["stage"]
            if event_type == "stage_start":
                row.status = "running"
            if event_type == "complete":
                row.status = "done"
            elif event_type == "cancelled":
                row.status = "cancelled"
                row.error = str(frame.get("message") or "任务已取消")[:500]
            elif event_type == "error":
                row.status = "error"
                row.error = str(frame.get("message") or "生成失败")[:500]
            elif event_type == "script" and row.payload:
                scripts = dict(row.payload.get("scripts") or {})
                scripts[str(frame.get("case_id"))] = frame.get("script_path")
                row.payload = {**row.payload, "scripts": scripts}


async def _locked_task(session, task_id: str) -> CaseGenTaskState | None:
    """Acquire task locks with the same owner -> task ordering as every writer."""
    await assert_task_owner(session)
    row = (
        await session.execute(
            select(CaseGenTaskState).where(CaseGenTaskState.task_id == task_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    await assert_task_owner(session, task_id)
    return row


async def read_events(task_id: str, after: int = 0) -> dict | None:
    async with async_session_factory() as session:
        row = (
            await session.execute(
                select(CaseGenTaskState).where(CaseGenTaskState.task_id == task_id)
            )
        ).scalar_one_or_none()
        if not row:
            return None
        events = [event for event in (row.events or []) if event.get("seq", 0) > after]
        return {
            **read_state(row),
            "events": events,
            "event_seq": row.event_seq,
        }


async def touch_task_state(task_id: str, **fields) -> None:
    async with async_session_factory() as session:
        async with session.begin():
            row = await _locked_task(session, task_id)
            if row is None:
                return
            for key, value in fields.items():
                if value is not None or key == "error":
                    setattr(row, key, value)


async def finish_task_state(task_id: str, status: str, error: str | None = None) -> None:
    async with async_session_factory() as session:
        async with session.begin():
            row = await _locked_task(session, task_id)
            if row is None:
                return
            row.status = status
            if error is not None:
                row.error = error[:500]


async def record_script(task_id: str, case_id: str, relative_path: str) -> None:
    async with async_session_factory() as session:
        async with session.begin():
            row = await _locked_task(session, task_id)
            if row is None:
                return
            payload = row.payload or {}
            row.payload = {
                **payload,
                "scripts": {**(payload.get("scripts") or {}), case_id: relative_path},
            }


def read_state(row: CaseGenTaskState) -> dict:
    return {
        "task_id": row.task_id,
        "project_id": str(row.project_id),
        "status": row.status,
        "current_stage": row.current_stage if row.current_stage in STAGE_NAMES else None,
        "error": row.error,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


STAGE_NAMES = {"research", "points", "cases", "scripts"}


async def read_task_state(task_id: str) -> dict | None:
    async with async_session_factory() as session:
        row = (
            await session.execute(
                select(CaseGenTaskState).where(CaseGenTaskState.task_id == task_id)
            )
        ).scalar_one_or_none()
        return read_state(row) if row else None


async def list_tasks(project_id: UUID) -> list[dict]:
    async with async_session_factory() as session:
        rows = (
            await session.execute(
                select(CaseGenTaskState).where(CaseGenTaskState.project_id == project_id)
                .order_by(CaseGenTaskState.created_at.desc())
            )
        ).scalars().all()
        return [
            {
                **read_state(row), "id": row.task_id,
                "mode": (row.payload or {}).get("mode", "single"),
                "endpoint_count": len((row.payload or {}).get("endpoint_ids") or []),
            }
            for row in rows
        ]


async def heal_stale_task_states() -> int:
    """Compatibility entry: acquire the lease before orphan reconciliation."""
    return await start_task_owner()
