"""管线任务运行状态落库层

把 api_case_pipeline 的内存运行态镜像到 api_case_gen_task_state 表:
- create_task_state:启动时落 running
- touch_task_state:每事件心跳(updated_at)+ current_stage
- finish_task_state:done/error/cancelled 终态
- read_task_state:进度工具回退读
- heal_stale_task_states:进程启动疗伤——残留 pending/running 一律旋转 cancelled,
 配合消息"进程重启自动取消"(2026-10-31 号实案)
"""

from __future__ import annotations

import logging
from uuid import UUID

from sqlalchemy import select, update

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.models.case_gen_runtime import CaseGenTaskState

logger = logging.getLogger(__name__)


async def create_task_state(task_id: str, project_id: UUID) -> None:
    async with async_session_factory() as session:
        session.add(
            CaseGenTaskState(task_id=task_id, project_id=project_id, status="running")
        )
        await session.commit()


async def touch_task_state(task_id: str, **fields) -> None:
    async with async_session_factory() as session:
        row = (
            await session.execute(
                select(CaseGenTaskState).where(CaseGenTaskState.task_id == task_id)
            )
        ).scalar_one_or_none()
        if not row:
            return
        for k, v in fields.items():
            if v is not None or k == "error":
                setattr(row, k, v)
        await session.commit()


async def finish_task_state(task_id: str, status: str, error: str | None = None) -> None:
    async with async_session_factory() as session:
        row = (
            await session.execute(
                select(CaseGenTaskState).where(CaseGenTaskState.task_id == task_id)
            )
        ).scalar_one_or_none()
        if not row:
            return
        row.status = status
        if error is not None:
            row.error = error[:500]
        await session.commit()


async def read_task_state(task_id: str) -> dict | None:
    async with async_session_factory() as session:
        row = (
            await session.execute(
                select(CaseGenTaskState).where(CaseGenTaskState.task_id == task_id)
            )
        ).scalar_one_or_none()
        if not row:
            return None
        return {
            "task_id": row.task_id,
            "status": row.status,
            "current_stage": row.current_stage,
            "error": row.error,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }


async def heal_stale_task_states() -> int:
    """进程启动疗伤:逢启动时把残留 pending/running 一律标 cancelled。
    内存管线不可能跨进程存活,启动时这类行必然是尸体(2026-10-31 实案)。"""
    async with async_session_factory() as session:
        result = await session.execute(
            update(CaseGenTaskState)
            .where(CaseGenTaskState.status.in_(["pending", "running"]))
            .values(status="cancelled", error="进程重启自动取消")
        )
        await session.commit()
        n = result.rowcount or 0
        if n:
            logger.info("case gen task state 启动疗伤: %d 条残留 running → cancelled", n)
        return n
