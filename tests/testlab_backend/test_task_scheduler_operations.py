"""调度轮次和 Android 父运行的隔离测试；只使用 aiosqlite 临时内存库。"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from sqlalchemy.dialects import postgresql
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.scheduled_task import ScheduledTask, ScheduledTaskRun
from deeptutor.testlab_backend.services import task_scheduler


async def memory_factory():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    # 部分唯一索引是 PostgreSQL 并发防线；SQLite 无 WHERE 语义，不能在隔离库变成 task_id 全表唯一。
    index = next(index for index in ScheduledTaskRun.__table__.indexes
                 if index.name == "uq_scheduled_task_runs_running_task")
    ScheduledTaskRun.__table__.indexes.discard(index)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(
                lambda conn: Base.metadata.create_all(
                    conn, tables=[Project.__table__, ScheduledTask.__table__, ScheduledTaskRun.__table__]
                )
            )
    finally:
        ScheduledTaskRun.__table__.indexes.add(index)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def seed(factory, **overrides):
    project_id, task_id = uuid4(), uuid4()
    values = dict(project_id=project_id, name="调度任务", module="android", target_type="scenarios",
                  target_ids=[], target_config={}, trigger_type="interval", trigger_config={"minutes": 5},
                  max_rounds=None, status="active", created_by=uuid4())
    values.update(overrides)
    async with factory() as session:
        session.add(Project(id=project_id, identifier=f"PR-{project_id.hex[:12]}", name="隔离项目", created_by=uuid4()))
        task = ScheduledTask(id=task_id, **values)
        session.add(task)
        await session.commit()
    return project_id, task_id


@pytest.mark.asyncio
async def test_claim_reserves_round_and_settles_it_exactly_once():
    engine, factory = await memory_factory()
    try:
        _, task_id = await seed(factory, max_rounds=1)
        async with factory() as session:
            claimed = await task_scheduler.claim_run(session, str(task_id))
            assert claimed and claimed.round_no == 1
            assert await task_scheduler.claim_run(session, str(task_id)) is None
            assert await task_scheduler.claim_run(session, str(task_id)) is None
            run_id = str(claimed.id)
        task_scheduler._EXECUTORS[("android", "scenarios")] = AsyncMock(return_value=[
            {"target_id": "-", "name": "本次操作", "status": "passed", "detail": "完成",
             "parent_run_id": str(uuid4()), "parent_run_identifier": "ADR-1"},
        ])
        result = await task_scheduler.execute_task(str(task_id), run_id=run_id, session=factory())
        assert result["started"] is True
        assert result["round_no"] == 1
        assert await task_scheduler.execute_task(str(task_id), run_id=run_id, session=factory()) == {
            "started": False, "reason": "调度轮次不存在、已结束或不属于该任务",
        }
        async with factory() as session:
            task = await session.get(ScheduledTask, task_id)
            rows = (await session.scalars(select(ScheduledTaskRun))).all()
            assert task.rounds_done == 1 and task.status == "completed"
            assert len(rows) == 1 and rows[0].status == "passed"
    finally:
        task_scheduler._EXECUTORS.pop(("android", "scenarios"), None)
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("age", [timedelta(hours=7), timedelta(hours=24)])
async def test_claim_keeps_long_running_round_for_full_24_hour_window(age, monkeypatch):
    """超过 6 小时的长压测以及恰好 24 小时的运行都不能被调度结案。"""
    engine, factory = await memory_factory()
    try:
        now = datetime.now(timezone.utc)
        monkeypatch.setattr(task_scheduler, "_now", lambda: now)
        _, task_id = await seed(factory)
        started_at = now - age
        async with factory() as session:
            running = ScheduledTaskRun(task_id=task_id, round_no=1, status="running",
                                       started_at=started_at)
            session.add(running)
            await session.commit()
            running_id = running.id
            assert await task_scheduler.claim_run(session, str(task_id)) is None
        async with factory() as session:
            running = await session.get(ScheduledTaskRun, running_id)
            task = await session.get(ScheduledTask, task_id)
            # SQLite 返回 naive datetime；生产 PostgreSQL timezone=True。比较同一 UTC 时刻而非 tzinfo 表示。
            stored_started_at = running.started_at.replace(tzinfo=timezone.utc)
            assert running.status == "running" and running.finished_at is None
            assert running.summary == [] and stored_started_at == started_at
            assert task.rounds_done == 0
            rows = (await session.scalars(select(ScheduledTaskRun))).all()
            assert [row.id for row in rows] == [running_id]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_claim_closes_stale_round_without_reusing_its_number():
    engine, factory = await memory_factory()
    try:
        _, task_id = await seed(factory)
        async with factory() as session:
            task = await session.get(ScheduledTask, task_id)
            assert task.rounds_done == 0
            task.rounds_done = 1
            stale = ScheduledTaskRun(task_id=task_id, round_no=1, status="running",
                                     started_at=datetime.now(timezone.utc) - timedelta(hours=25))
            session.add(stale)
            await session.commit()
            stale_id = stale.id
            claimed = await task_scheduler.claim_run(session, str(task_id))
            assert claimed and claimed.round_no == 2
            assert claimed.id != stale_id
        async with factory() as session:
            stale = await session.get(ScheduledTaskRun, stale_id)
            assert stale.status == "error"
            assert "24 小时" in stale.summary[0]["detail"]
            assert "未自动重跑" in stale.summary[0]["detail"]
            assert "未终止实际测试进程" in stale.summary[0]["detail"]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("values", [
    {"trigger_type": "once", "rounds_done": 1},
    {"trigger_type": "interval", "rounds_done": 2, "max_rounds": 2},
])
async def test_claim_respects_once_and_max_round_boundaries(values):
    engine, factory = await memory_factory()
    try:
        _, task_id = await seed(factory, **values)
        async with factory() as session:
            assert await task_scheduler.claim_run(session, str(task_id)) is None
    finally:
        await engine.dispose()


def test_running_round_unique_index_is_explicit_in_model_metadata():
    indexes = [index for index in ScheduledTaskRun.__table__.indexes if index.name == "uq_scheduled_task_runs_running_task"]
    assert len(indexes) == 1
    clause = indexes[0].dialect_options["postgresql"]["where"]
    assert indexes[0].unique is True
    from sqlalchemy.dialects import postgresql
    dialect = postgresql.dialect()
    assert str(clause.compile(dialect=dialect, compile_kwargs={"literal_binds": True})) == "status = 'running'"


@pytest.mark.asyncio
async def test_android_executor_reuses_selected_project_scenarios(monkeypatch):
    ids = [uuid4(), uuid4()]
    project = SimpleNamespace(id=uuid4(), identifier="PR-1")
    task = SimpleNamespace(target_ids=[], target_config={"device_id": "emulator-1", "timeout": 90})
    # 按实际选择展开，验证顺序、同项目过滤和只提交一个聚合服务。

    task.target_ids = [str(ids[1]), str(ids[0]), str(ids[0])]
    scenarios = [SimpleNamespace(id=ids[0], project_id=project.id, name="登录"),
                 SimpleNamespace(id=ids[1], project_id=project.id, name="下单")]
    execute = AsyncMock(return_value={"run_id": str(uuid4()), "identifier": "ADR-1", "status": "running"})
    wait = AsyncMock()
    parent = SimpleNamespace(id=execute.return_value["run_id"], identifier="ADR-1", status="completed",
                             total_tests=2, failed_tests=0, execution_config={"scenarios": [
                                 {"scenario_id": str(ids[1]), "name": "下单", "status": "completed"},
                                 {"scenario_id": str(ids[0]), "name": "登录", "status": "completed"},
                             ]})
    session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(scalars=lambda: scenarios)),
                              get=AsyncMock(return_value=parent))
    monkeypatch.setattr("deeptutor.testlab_backend.services.android_operation.execute_android_scenarios", execute)
    monkeypatch.setattr("deeptutor.testlab_backend.services.test_execution_aggregation.wait", wait)
    result = await task_scheduler._exec_android(session, project, task)
    execute.assert_awaited_once_with(session, project, [scenarios[1], scenarios[0]],
                                     execution_config=task.target_config)
    wait.assert_awaited_once_with(result[0]["parent_run_id"])
    assert [row["parent_run_id"] for row in result] == [parent.id, parent.id, parent.id]
    assert [row["status"] for row in result] == ["passed", "passed", "passed"]


@pytest.mark.asyncio
async def test_android_executor_rejects_missing_or_foreign_targets():
    ids = [uuid4(), uuid4()]
    session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(
        scalars=lambda: [SimpleNamespace(id=ids[0], name="本项目场景")]
    )))
    result = await task_scheduler._exec_android(session, SimpleNamespace(id=uuid4()),
                                                SimpleNamespace(target_ids=[str(v) for v in ids], target_config={}))
    assert len(result) == 1 and result[0]["target_id"] == str(ids[1])
    assert result[0]["status"] == "error"


@pytest.mark.asyncio
async def test_execute_rejects_missing_task_and_foreign_claimed_round():
    engine, factory = await memory_factory()
    try:
        _, first_task_id = await seed(factory)
        _, second_task_id = await seed(factory)
        async with factory() as session:
            claimed = await task_scheduler.claim_run(session, str(first_task_id))
        foreign = await task_scheduler.execute_task(
            str(second_task_id), run_id=str(claimed.id), session=factory(),
        )
        missing = await task_scheduler.execute_task(
            str(uuid4()), run_id=str(claimed.id), session=factory(),
        )
        assert foreign == {"started": False, "reason": "调度轮次不存在、已结束或不属于该任务"}
        assert missing == foreign
        async with factory() as session:
            stored = await session.get(ScheduledTaskRun, claimed.id)
            assert stored.status == "running" and stored.finished_at is None
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("summary, expected", [
    ([{"target_id": "1", "name": "无可用设备", "status": "skipped", "detail": "全部跳过"}], "passed"),
    ([{"target_id": "1", "name": "异常", "status": "error", "detail": "执行失败"}], "error"),
])
async def test_execute_preserves_skip_only_and_error_summary(summary, expected):
    engine, factory = await memory_factory()
    try:
        _, task_id = await seed(factory)
        async with factory() as session:
            claimed = await task_scheduler.claim_run(session, str(task_id))
        task_scheduler._EXECUTORS[("android", "scenarios")] = AsyncMock(return_value=summary)
        result = await task_scheduler.execute_task(str(task_id), run_id=str(claimed.id), session=factory())
        assert result["started"] is True and result["status"] == expected
        async with factory() as session:
            stored = await session.get(ScheduledTaskRun, claimed.id)
            assert stored.status == expected and stored.summary == summary
    finally:
        task_scheduler._EXECUTORS.pop(("android", "scenarios"), None)
        await engine.dispose()


def test_parent_summary_preserves_partial_cancel_and_mixed_targets():
    run_id, web_id, suite_id = uuid4(), uuid4(), uuid4()
    web_run = SimpleNamespace(id=run_id, identifier="WTR-1", status="failed", total_tests=4, failed_tests=1,
                              execution_config={"scenarios": [
                                  {"scenario_id": str(web_id), "web_test_id": str(suite_id),
                                   "status": "completed", "failed": 0},
                                  {"scenario_id": str(web_id), "web_test_id": str(uuid4()),
                                   "status": "failed", "failed": 1, "error_message": "断言失败"},
                              ]})
    result = task_scheduler._parent_summary(web_run, [SimpleNamespace(id=web_id, display_name="购买流程")])
    assert result[0]["status"] == "failed"
    assert result[1]["target_id"] == str(web_id) and result[1]["status"] == "failed"
    assert all(row["parent_run_id"] == str(run_id) for row in result)
    cancelled = SimpleNamespace(id=uuid4(), identifier="ADR-2", status="cancelled", total_tests=3, failed_tests=0,
                                execution_config={"scenarios": [{"scenario_id": str(web_id), "status": "cancelled"}]})
    assert task_scheduler._parent_summary(cancelled, [SimpleNamespace(id=web_id, name="Android")])[0]["status"] == "failed"
    skipped = SimpleNamespace(id=uuid4(), identifier="WTR-2", status="completed", total_tests=0, failed_tests=0,
                              execution_config={"scenarios": [
                                  {"scenario_id": str(web_id), "status": "skipped"},
                                  {"scenario_id": str(web_id), "status": "cancelled"},
                              ]})
    assert task_scheduler._parent_summary(skipped, [SimpleNamespace(id=web_id, display_name="购买流程")])[1]["status"] == "skipped"
