"""宿主租约在硬杀/崩溃后的接管规则。

restart 会先 taskkill 再拉起 backend,旧宿主的租约因此可能还剩几十秒有效期。
只有「记录持有者的进程确实不存在」才允许接管,否则必须继续拒绝。
"""
import logging
from datetime import datetime, timedelta, timezone
import os

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.case_gen_runtime import CaseGenBackendOwner, CaseGenTaskState
from deeptutor.testlab_backend.services import case_gen_state


async def _factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'lease.db').as_posix()}")
    async with engine.begin() as connection:
        await connection.run_sync(lambda sync: Base.metadata.create_all(
            sync, tables=[CaseGenBackendOwner.__table__, CaseGenTaskState.__table__],
        ))
    return engine, async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def _seed_owner(factory, owner_id: str, lease_seconds: float) -> None:
    async with factory() as db:
        db.add(CaseGenBackendOwner(
            id=1, generation=7, owner_id=owner_id,
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=lease_seconds),
        ))
        await db.commit()


@pytest.mark.asyncio
async def test_dead_owner_pid_is_taken_over_inside_live_lease(monkeypatch, tmp_path, caplog):
    engine, factory = await _factory(tmp_path)
    # 999999 不可能是存活进程:模拟被 taskkill /F 打死的旧后端
    await _seed_owner(factory, "backend-999999-abcdef123456", lease_seconds=60)
    monkeypatch.setattr(case_gen_state, "async_session_factory", factory)
    try:
        with caplog.at_level(logging.WARNING, logger=case_gen_state.__name__):
            owned = await case_gen_state.start_task_owner()
        assert owned == 0
        assert case_gen_state.current_owner()[1] == 8
        assert "接管陈旧租约" in caplog.text
        async with factory() as db:
            row = await db.get(CaseGenBackendOwner, 1)
            assert row.owner_id == case_gen_state._OWNER_ID and row.generation == 8
    finally:
        await case_gen_state.stop_task_owner()
        await engine.dispose()


@pytest.mark.asyncio
async def test_live_owner_process_still_blocks_takeover(monkeypatch, tmp_path):
    engine, factory = await _factory(tmp_path)
    await _seed_owner(factory, f"backend-{os.getpid()}-liveownertest", lease_seconds=60)
    monkeypatch.setattr(case_gen_state, "async_session_factory", factory)
    try:
        with pytest.raises(RuntimeError, match="另有活跃 backend"):
            await case_gen_state.start_task_owner()
    finally:
        await case_gen_state.stop_task_owner()
        await engine.dispose()


@pytest.mark.asyncio
async def test_unparsable_owner_id_never_steals_lease(monkeypatch, tmp_path):
    engine, factory = await _factory(tmp_path)
    await _seed_owner(factory, "isolated-initial", lease_seconds=60)
    monkeypatch.setattr(case_gen_state, "async_session_factory", factory)
    try:
        with pytest.raises(RuntimeError, match="剩余 \\d+s"):
            await case_gen_state.start_task_owner()
    finally:
        await case_gen_state.stop_task_owner()
        await engine.dispose()


def test_owner_pid_alive_parsing():
    assert case_gen_state._owner_pid_alive("backend-999999-abcdef") is False
    assert case_gen_state._owner_pid_alive(f"backend-{os.getpid()}-x") is True
    assert case_gen_state._owner_pid_alive("isolated-initial") is None
    assert case_gen_state._owner_pid_alive("backend-notapid-x") is None
    assert case_gen_state._owner_pid_alive(None) is None
