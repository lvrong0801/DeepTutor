"""本轮调度边界隔离冒烟：内存库 + Mock，不连接开发库，不执行真实任务。"""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from deeptutor.testlab_backend.api.v2.scheduled_tasks import TaskPatch, update_task
from deeptutor.testlab_backend.agents.scheduler.tools import scheduler_tools
from deeptutor.testlab_backend.models.android_test import AndroidTestScenario
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.attachment import Attachment
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.scheduled_task import ScheduledTask, ScheduledTaskRun
from deeptutor.testlab_backend.services.schedule_validation import validate_schedule
from deeptutor.testlab_backend.services.testcase_gen_service import resolve_project


class FakeFactory:
    def __init__(self, factory):
        self.factory = factory

    def __call__(self):
        return self.factory()

    async def __aenter__(self):
        self.session = self.factory()
        return self.session

    async def __aexit__(self, *_):
        await self.session.close()


@pytest_asyncio.fixture
async def factory():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    index = next(index for index in ScheduledTaskRun.__table__.indexes
                 if index.name == "uq_scheduled_task_runs_running_task")
    ScheduledTaskRun.__table__.indexes.discard(index)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(lambda conn: Base.metadata.create_all(conn, tables=[
                Project.__table__, AndroidTestScenario.__table__, ScheduledTask.__table__,
                ScheduledTaskRun.__table__, Attachment.__table__,
            ]))
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        ScheduledTaskRun.__table__.indexes.add(index)
        await engine.dispose()


async def seed(factory):
    first = Project(id=uuid4(), identifier="PR-1", name="本项目", created_by=uuid4())
    second = Project(id=uuid4(), identifier="PR-2", name="其他项目", created_by=uuid4())
    scenario = AndroidTestScenario(id=uuid4(), project_id=first.id, identifier="AND-1", name="本场景")
    foreign = AndroidTestScenario(id=uuid4(), project_id=second.id, identifier="AND-2", name="其他场景")
    task = ScheduledTask(id=uuid4(), project_id=first.id, name="原任务", module="android",
                         target_type="scenarios", target_ids=[str(scenario.id)], target_config={},
                         trigger_type="interval", trigger_config={"minutes": 5}, rounds_done=0,
                         status="paused", created_by=first.created_by)
    async with factory() as session:
        session.add_all([first, second, scenario, foreign, task])
        await session.commit()
    return first, second, scenario, foreign, task


@pytest.mark.asyncio
async def test_schedule_rejects_canonical_duplicate_and_foreign_target(factory):
    _, _, scenario, foreign, _ = await seed(factory)
    async with factory() as session:
        project = await resolve_project(session, "PR-1")
        for target_ids in (
            [scenario.id, str(foreign.id)],
            [scenario.id, str(scenario.id).upper()],
        ):
            errors = await validate_schedule(
                session, project, module="android", target_type="scenarios",
                target_ids=target_ids, target_config={}, trigger_type="interval",
            )
            # 无效归属和重复选择均在访问目标表前返回，不继续查不存在的前置配置。
            assert any("不存在或不属于当前项目" in error or "不能重复" in error
                       for error in errors)


@pytest.mark.asyncio
async def test_schedule_rejects_blank_dataset_and_invalid_timeout_before_query(factory):
    _, _, scenario, _, _ = await seed(factory)
    mock_execute = AsyncMock(side_effect=AssertionError("非法参数不得查询业务数据"))
    async with factory() as session:
        project = await resolve_project(session, "PR-1")
        session.execute = mock_execute
        for module, target_type, config in [
            ("api", "api_scenarios", {"dataset_name": "  "}),
            ("api", "test_scenarios", {"dataset_name": "  "}),
            ("web", "sub_functions", {"timeout": 10}),
        ]:
            errors = await validate_schedule(
                session, project, module=module, target_type=target_type,
                target_ids=[str(scenario.id)], target_config=config, trigger_type="interval",
            )
            session.execute.assert_not_awaited()
            assert errors
    async with factory() as session:
        project = await resolve_project(session, "PR-1")
        # 空 device_id 表示不明确指定设备，保持原有合法配置语义。
        assert await validate_schedule(
            session, project, module="android", target_type="scenarios",
            target_ids=[str(scenario.id)], target_config={"device_id": " "},
            trigger_type="interval",
        ) == []
        mock_execute.reset_mock()
        session.execute = mock_execute
        errors = await validate_schedule(
            session, project, module="android", target_type="scenarios",
            target_ids=[str(scenario.id)], target_config={"timeout": True},
            trigger_type="interval",
        )
        mock_execute.assert_not_awaited()
        assert errors


@pytest.mark.asyncio
async def test_rest_invalid_patch_does_not_mutate_task(factory, monkeypatch):
    _, _, scenario, foreign, task = await seed(factory)
    async with factory() as session:
        stored = await session.get(ScheduledTask, task.id)
        with pytest.raises(HTTPException) as exc:
            await update_task("PR-1", str(task.id), TaskPatch(
                name="不应保存", target_ids=[str(foreign.id)],
            ), session, str(task.created_by))
        assert exc.value.status_code == 400
        await session.rollback()
        stored = await session.get(ScheduledTask, task.id)
        assert stored.name == "原任务" and stored.target_ids == [str(scenario.id)]


@pytest.mark.asyncio
async def test_rest_and_agent_reject_active_task_update(factory, monkeypatch):
    first, _, _, _, task = await seed(factory)
    async with factory() as session:
        session.add(ScheduledTaskRun(task_id=task.id, round_no=1, status="running", started_at=__import__("datetime").datetime.now(__import__("datetime").timezone.utc)))
        await session.commit()
        with pytest.raises(HTTPException) as exc:
            await update_task("PR-1", str(task.id), TaskPatch(name="REST 不保存"), session, "user")
        assert exc.value.status_code == 409
        await session.rollback()
        assert (await session.get(ScheduledTask, task.id)).name == "原任务"
    monkeypatch.setattr(scheduler_tools, "async_session_factory", FakeFactory(factory))
    result = json.loads(await scheduler_tools.update_scheduled_task.coroutine(
        "PR-1", str(task.id), name="Agent 不保存",
    ))
    assert result["success"] is False and "正在执行" in result["error"]
    async with factory() as session:
        assert (await session.get(ScheduledTask, task.id)).name == "原任务"


@pytest.mark.asyncio
async def test_agent_mutation_checks_project_before_touching_task(factory, monkeypatch):
    _, _, _, _, task = await seed(factory)
    monkeypatch.setattr(scheduler_tools, "async_session_factory", FakeFactory(factory))
    for function in (scheduler_tools.run_task_now, scheduler_tools.toggle_scheduled_task):
        result = json.loads(await function.coroutine("PR-2", str(task.id)))
        assert result["success"] is False and "不属于当前项目" in result["error"]
    async with factory() as session:
        assert (await session.get(ScheduledTask, task.id)).status == "paused"
        assert not (await session.execute(select(ScheduledTaskRun))).scalars().all()
