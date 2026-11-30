"""API/性能/Android 场景排序隔离回归；只使用内存 SQLite。"""
from unittest.mock import AsyncMock, patch
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from deeptutor.testlab_backend.api.deps import get_android_test_service, get_current_user_id, get_db
from deeptutor.testlab_backend.api.v2.android_tests import router as android_router
from deeptutor.testlab_backend.api.v2.api_case_gen import (
    ScenarioBatchMove,
    ScenarioUpdate,
    batch_move_api_scenarios,
    router as api_router,
    update_api_scenario,
)
from deeptutor.testlab_backend.api.v2.perf_tests import (
    ScenarioIn,
    ScenarioPatch,
    create_scenario as create_perf_scenario,
    router as perf_router,
    update_scenario as update_perf_scenario,
)
from deeptutor.testlab_backend.middleware.error_handler import setup_exception_handlers
from deeptutor.testlab_backend.models.android_test import AndroidTestScenario
from deeptutor.testlab_backend.models.api_case import APICase
from deeptutor.testlab_backend.models.api_scenario import APIScenario
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.folder import Folder
from deeptutor.testlab_backend.models.folder_type import FolderType
from deeptutor.testlab_backend.models.perf_test import PerfScenario
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.team import ProjectTeam, Team
from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.services.android_test_service import AndroidTestService
from deeptutor.testlab_backend.services.scenario_order import (
    ScenarioOrderConflict,
    next_scenario_position,
    reorder_scenario_group,
)
from deeptutor.testlab_backend.utils.exceptions import BadRequestException, NotFoundException


TABLES = [
    User.__table__,
    Project.__table__,
    Folder.__table__,
    APIScenario.__table__,
    # 列表接口的既有统计查询需要空用例表，不改变当前按名称关联的协议。
    APICase.__table__,
    PerfScenario.__table__,
    Team.__table__,
    ProjectTeam.__table__,
    AndroidTestScenario.__table__,
]


@pytest_asyncio.fixture
async def grouped():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as connection:
        await connection.run_sync(lambda sync: Base.metadata.create_all(sync, tables=TABLES))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        user = User(id=uuid4(), email="isolated@example.com", username="isolated", password_hash="not-a-credential")
        project = Project(id=uuid4(), identifier="PR-order-isolated", name="隔离排序", created_by=user.id)
        other_project = Project(id=uuid4(), identifier="PR-order-other", name="其他项目", created_by=user.id)
        folder = Folder(id=uuid4(), project_id=project.id, name="登录隔离夹", folder_type=FolderType.API_SCENARIO)
        perf_folder = Folder(id=uuid4(), project_id=project.id, name="性能隔离夹", folder_type=FolderType.PERF_SCENARIO)
        other_folder = Folder(id=uuid4(), project_id=other_project.id, name="跨项目隔离夹", folder_type=FolderType.API_SCENARIO)
        session.add_all([user, project, other_project, folder, perf_folder, other_folder])
        await session.flush()
        base_time = datetime.now(timezone.utc) - timedelta(seconds=5)
        api_scenes = [
            APIScenario(project_id=project.id, folder_id=folder.id, name=f"API-{index}",
                        sort_order=index % 3 + 1 if index < 2 else None,
                        created_at=base_time + timedelta(seconds=index))
            for index in range(4)
        ]
        perf_scenes = [
            PerfScenario(project_id=project.id, folder_id=perf_folder.id, user_id=user.id,
                         identifier=f"PS-isolated-{index}", name=f"性能{index}", category="business",
                         config={}, sort_order=index % 3 + 1 if index < 2 else None,
                         created_at=base_time + timedelta(seconds=index))
            for index in range(4)
        ]
        android_scenes = [
            AndroidTestScenario(project_id=project.id, identifier=f"AS-isolated-{index}", name=f"安卓{index}",
                                sort_order=index % 3 + 1, created_at=base_time + timedelta(seconds=index))
            for index in range(4)
        ]
        unrelated = APIScenario(project_id=project.id, folder_id=None, name="不在目标文件夹", sort_order=8)
        foreign = APIScenario(project_id=other_project.id, folder_id=other_folder.id, name="其他项目", sort_order=9)
        session.add_all(api_scenes + perf_scenes + android_scenes + [unrelated, foreign])
        await session.commit()
        state = {
            "project": project, "other_project": other_project, "folder": folder,
            "perf_folder": perf_folder, "other_folder": other_folder,
            APIScenario: api_scenes, PerfScenario: perf_scenes,
            AndroidTestScenario: android_scenes, "unrelated": unrelated, "foreign": foreign,
        }
        yield factory, state
    await engine.dispose()


def payload(scenes):
    return [
        {"id": str(scene.id), "sort_order": str(scene.sort_order) if scene.sort_order is not None else None}
        for scene in scenes
    ]


async def reorder(factory, state, model, scenes, *, project=None, scope="folder", folder=True):
    async with factory() as session:
        return await reorder_scenario_group(
            session, model=model,
            project_identifier=(project or state["project"]).identifier,
            items=payload(scenes), scope=scope,
            folder_id=str(state["perf_folder" if model is PerfScenario else "folder"].id) if folder else None,
        )


async def persisted(factory, model, scene):
    async with factory() as session:
        return await session.get(model, scene.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("model,scope", [(APIScenario, "folder"), (PerfScenario, "folder"), (AndroidTestScenario, "project")])
async def test_full_group_commits_once_survives_refresh_and_stops_at_scope(grouped, model, scope):
    factory, state = grouped
    scenes = state[model]
    original = [scene.folder_id if hasattr(scene, "folder_id") else None for scene in scenes]
    before_name = [scene.name for scene in scenes]
    target = [scenes[3], scenes[0], scenes[1], scenes[2]]
    await reorder(factory, state, model, target, scope=scope, folder=scope == "folder")
    for scene, folder_id, name in zip(scenes, original, before_name):
        stored = await persisted(factory, model, scene)
        assert stored.name == name
        if hasattr(stored, "folder_id"):
            assert stored.folder_id == folder_id
    result = await persisted(factory, model, target[0])
    assert result.sort_order == 1
    async with factory() as session:
        conditions = [model.project_id == state["project"].id]
        if scope == "folder":
            conditions.append(model.folder_id == scenes[0].folder_id)
        ordered = (await session.execute(
            select(model).where(*conditions).order_by(model.sort_order)
        )).scalars().all()
        assert [scene.id for scene in ordered] == [scene.id for scene in target]
        assert [scene.sort_order for scene in ordered] == [1, 2, 3, 4]
    assert (await persisted(factory, APIScenario, state["unrelated"])).sort_order == 8
    assert (await persisted(factory, APIScenario, state["foreign"])).sort_order == 9


@pytest.mark.asyncio
@pytest.mark.parametrize("model,scope", [(APIScenario, "folder"), (PerfScenario, "folder"), (AndroidTestScenario, "project")])
async def test_partial_duplicate_and_stale_groups_are_rejected_without_partial_write(grouped, model, scope):
    factory, state = grouped
    scenes = state[model]
    originals = {scene.id: scene.sort_order for scene in scenes}
    for target in (scenes[:2], [scenes[0], scenes[0]]):
        with pytest.raises((ScenarioOrderConflict, BadRequestException)):
            await reorder(factory, state, model, target, scope=scope, folder=scope == "folder")
    stale = payload(scenes)
    stale[0]["sort_order"] = "999"
    async with factory() as session:
        with pytest.raises(ScenarioOrderConflict):
            await reorder_scenario_group(
                session, model=model, project_identifier=state["project"].identifier,
                items=stale, scope=scope,
                folder_id=str(scenes[0].folder_id) if scope == "folder" else None,
            )
    for scene in scenes:
        assert (await persisted(factory, model, scene)).sort_order == originals[scene.id]


@pytest.mark.asyncio
@pytest.mark.parametrize("model,folder_attr,scope", [
    (APIScenario, "folder", "folder"),
    (PerfScenario, "perf_folder", "folder"),
    (AndroidTestScenario, None, "project"),
])
async def test_commit_failure_rolls_back_every_model(grouped, model, folder_attr, scope):
    factory, state = grouped
    scenes = state[model]
    async with factory() as session:
        rolled_back = False
        real_rollback = session.rollback

        async def fail_commit():
            raise RuntimeError("isolated commit failure")

        async def record_rollback():
            nonlocal rolled_back
            rolled_back = True
            await real_rollback()

        session.commit = fail_commit
        session.rollback = record_rollback
        with pytest.raises(RuntimeError, match="isolated commit failure"):
            await reorder_scenario_group(
                session, model=model, project_identifier=state["project"].identifier,
                items=payload(list(reversed(scenes))), scope=scope,
                folder_id=str(state[folder_attr].id) if folder_attr else None,
            )
        assert rolled_back
    assert (await persisted(factory, model, scenes[0])).sort_order == scenes[0].sort_order


@pytest.mark.asyncio
async def test_invalid_scope_malformed_positions_and_cross_project_parent_are_safe(grouped):
    factory, state = grouped
    with pytest.raises(NotFoundException):
        await reorder(
            factory, state, APIScenario, state[APIScenario],
            project=state["other_project"],
        )
    with pytest.raises(BadRequestException):
        await reorder(factory, state, AndroidTestScenario, state[AndroidTestScenario], scope="project", folder=True)
    invalid = payload(state[APIScenario])
    invalid[0]["sort_order"] = "01"
    with pytest.raises(BadRequestException):
        await reorder_scenario_group(None, model=APIScenario, project_identifier=state["project"].identifier,
                                     items=invalid, scope="folder", folder_id=str(state["folder"].id))
    invalid_null = payload(state[AndroidTestScenario])
    invalid_null[0]["sort_order"] = None
    async with factory() as session:
        with pytest.raises(BadRequestException):
            await reorder_scenario_group(session, model=AndroidTestScenario,
                                         project_identifier=state["project"].identifier,
                                         items=invalid_null, scope="project")


@pytest.mark.asyncio
async def test_api_list_exposes_position_and_static_route_is_not_a_scenario_id(grouped):
    factory, state = grouped
    app = FastAPI()
    app.include_router(api_router)
    setup_exception_handlers(app)
    app.dependency_overrides[get_current_user_id] = lambda: state["project"].created_by
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://isolated") as client:
        async with factory() as session:
            # Override the original dependency key, never a router parameter name.
            from deeptutor.testlab_backend.api.deps import get_db
            app.dependency_overrides[get_db] = lambda: session
            scenes = state[APIScenario]
            response = await client.put(
                f"/projects/{state['project'].identifier}/api-scenarios/order",
                json={"folder_id": str(state["folder"].id), "items": payload(list(reversed(scenes)))},
            )
            assert response.status_code == 200
            assert [item["sort_order"] for item in response.json()["items"]] == [1, 2, 3, 4]
            listing = await client.get(
                f"/projects/{state['project'].identifier}/api-scenarios",
                params={"folder_id": str(state["folder"].id)},
            )
            assert listing.status_code == 200
            assert [scene["id"] for scene in listing.json()["items"]] == [str(scene.id) for scene in reversed(scenes)]
            conflict = await client.put(
                f"/projects/{state['project'].identifier}/api-scenarios/order",
                json={"folder_id": str(state["folder"].id), "items": payload(scenes)},
            )
            assert conflict.status_code == 409
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_perf_and_android_static_routes_return_complete_confirmation(grouped):
    factory, state = grouped
    app = FastAPI()
    app.include_router(perf_router)
    app.include_router(android_router)
    setup_exception_handlers(app)
    app.dependency_overrides[get_current_user_id] = lambda: state["project"].created_by
    async with factory() as session:
        app.dependency_overrides[get_android_test_service] = lambda: AndroidTestService(session)
        from deeptutor.testlab_backend.api.deps import get_db
        app.dependency_overrides[get_db] = lambda: session
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://isolated") as client:
            perf_scenes = state[PerfScenario]
            response = await client.put(
                f"/projects/{state['project'].identifier}/perf-scenarios/order",
                json={"folder_id": str(state["perf_folder"].id), "items": payload(list(reversed(perf_scenes)))},
            )
            assert response.status_code == 200
            assert [item["sort_order"] for item in response.json()["items"]] == [1, 2, 3, 4]
            android_scenes = state[AndroidTestScenario]
            response = await client.put(
                f"/projects/{state['project'].identifier}/android-tests/scenarios/order",
                json={"items": payload(list(reversed(android_scenes)))},
            )
            assert response.status_code == 200
            assert [item["sort_order"] for item in response.json()["data"]["items"]] == [1, 2, 3, 4]
            # 旧数组现在已过期；若被 /{scenario_id} 捕获则会变成无效 UUID 500，不能返回 200。
            conflict = await client.put(
                f"/projects/{state['project'].identifier}/perf-scenarios/order",
                json={"folder_id": str(state["perf_folder"].id), "items": payload(perf_scenes)},
            )
            assert conflict.status_code == 409
    app.dependency_overrides.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("model,scope", [(APIScenario, "folder"), (PerfScenario, "folder"), (AndroidTestScenario, "project")])
async def test_new_scenario_normalizes_legacy_positions_before_appending(grouped, model, scope):
    """历史 NULL 保留原显示顺序并落连续位置，新成员只能追加到末尾。"""
    factory, state = grouped
    scenes = state[model]
    async with factory() as session:
        for scene in scenes:
            scene.sort_order = None
        await session.flush()
        position = await next_scenario_position(
            session, model=model,
            scene=model(project_id=state["project"].id, folder_id=scenes[0].folder_id)
            if scope == "folder" else model(project_id=state["project"].id),
            scope=scope,
        )
        assert position == len(scenes) + 1
        # 刷新数据库再读，不能让 ORM identity map 掩盖未持久化的本地赋值。
        stored = list((await session.execute(
            select(model).where(model.id.in_([scene.id for scene in scenes]))
            .order_by(model.sort_order)
        )).scalars().all())
        assert [scene.sort_order for scene in stored] == [1, 2, 3, 4]
        assert all(scene.project_id == state["project"].id for scene in stored)
        await session.rollback()


@pytest.mark.asyncio
async def test_batch_move_appends_in_existing_target_without_aggregate_lock(grouped):
    factory, state = grouped
    target_folder = Folder(
        id=uuid4(), project_id=state["project"].id,
        name="API 目标隔离夹", folder_type=FolderType.API_SCENARIO,
    )
    async with factory() as session:
        session.add(target_folder)
        await reorder_scenario_group(
            session, model=APIScenario, project_identifier=state["project"].identifier,
            items=payload(state[APIScenario]), scope="folder", folder_id=str(state["folder"].id),
        )
    async with factory() as session:
        await batch_move_api_scenarios(
            state["project"].identifier,
            ScenarioBatchMove(
                ids=[str(state[APIScenario][1].id), str(state[APIScenario][0].id)],
                folder_id=str(target_folder.id),
            ), session, state["project"].created_by,
        )
        target = list((await session.execute(
            select(APIScenario).where(APIScenario.folder_id == target_folder.id)
            .order_by(APIScenario.sort_order)
        )).scalars().all())
        assert [scene.id for scene in target] == [state[APIScenario][0].id, state[APIScenario][1].id]
        assert [scene.sort_order for scene in target] == [1, 2]
    assert (await persisted(factory, APIScenario, state["unrelated"])).sort_order == 8


@pytest.mark.asyncio
async def test_batch_move_rejects_duplicates_cross_project_and_unfiled_sources(grouped):
    factory, state = grouped
    cases = [
        [str(state[APIScenario][0].id), str(state[APIScenario][0].id)],
        [str(state["foreign"].id)],
        [str(state["unrelated"].id)],
    ]
    for ids in cases:
        async with factory() as session:
            with pytest.raises(Exception) as error:
                await batch_move_api_scenarios(
                    state["project"].identifier,
                    ScenarioBatchMove(ids=ids, folder_id=str(state["folder"].id)),
                    session, state["project"].created_by,
                )
            assert error.value.status_code in (400, 404)
            await session.rollback()


@pytest.mark.asyncio
async def test_perf_create_normalizes_legacy_positions_and_validates_parent(grouped):
    factory, state = grouped
    async with factory() as session:
        for scene in state[PerfScenario]:
            scene.sort_order = None
        await session.commit()
        with patch(
            "deeptutor.testlab_backend.api.v2.perf_tests.perf_script.write_scenario_script",
            AsyncMock(return_value="isolated/perf-script.py"),
        ):
            created = await create_perf_scenario(
                state["project"].identifier,
                ScenarioIn(
                    name="新建隔离场景", category="business",
                    config={"url": "https://isolated.example.test", "method": "GET"},
                    folder_id=state["perf_folder"].id,
                ),
                state["project"].created_by, session,
            )
            assert created["folder_id"] == str(state["perf_folder"].id)
            assert created["sort_order"] == 5
            with pytest.raises(Exception) as error:
                await create_perf_scenario(
                    state["project"].identifier,
                    ScenarioIn(
                        name="越权隔离场景", category="business",
                        config={"url": "https://isolated.example.test", "method": "GET"},
                        folder_id=state["other_folder"].id,
                    ),
                    state["project"].created_by, session,
                )
            assert error.value.status_code == 404


@pytest.mark.asyncio
async def test_single_moves_append_after_existing_members(grouped):
    """从完整源组移动一项，目的组旧成员位置保持连续，移入项只在尾部。"""
    factory, state = grouped
    target_api = Folder(
        id=uuid4(), project_id=state["project"].id,
        name="API 单移动目标夹", folder_type=FolderType.API_SCENARIO,
    )
    target_perf = Folder(
        id=uuid4(), project_id=state["project"].id,
        name="性能单移动目标夹", folder_type=FolderType.PERF_SCENARIO,
    )
    async with factory() as session:
        session.add_all([target_api, target_perf])
        session.add(APIScenario(
            project_id=state["project"].id, folder_id=target_api.id,
            name="API 目标旧成员", sort_order=2,
        ))
        session.add(PerfScenario(
            project_id=state["project"].id, folder_id=target_perf.id,
            identifier="PS-existing-target", name="性能目标旧成员", category="business",
            user_id=state["project"].created_by, config={}, sort_order=None,
        ))
        await session.commit()
        await update_api_scenario(
            state["project"].identifier, str(state[APIScenario][0].id),
            ScenarioUpdate(folder_id=str(target_api.id)),
            session, state["project"].created_by,
        )
        with patch(
            "deeptutor.testlab_backend.api.v2.perf_tests.perf_script.write_scenario_script",
            AsyncMock(return_value="isolated/perf-script.py"),
        ):
            updated = await update_perf_scenario(
                state["project"].identifier, state[PerfScenario][0].id,
                ScenarioPatch(folder_id=target_perf.id),
                state["project"].created_by, session,
            )
        assert updated["sort_order"] == 2
        for model, target in ((APIScenario, target_api), (PerfScenario, target_perf)):
            rows = list((await session.execute(
                select(model).where(model.folder_id == target.id).order_by(model.sort_order)
            )).scalars().all())
            assert [row.sort_order for row in rows] == [1, 2]
            assert rows[-1].id == state[model][0].id
    assert (await persisted(factory, APIScenario, state[APIScenario][0])).folder_id == target_api.id
    assert (await persisted(factory, PerfScenario, state[PerfScenario][0])).folder_id == target_perf.id


@pytest.mark.asyncio
async def test_android_create_appends_position_in_project(grouped):
    factory, state = grouped
    async with factory() as session:
        service = AndroidTestService(session)
        service.repo.get_next_identifier = AsyncMock(return_value="AS-isolated-created")
        result = await service.create_scenario(
            state["project"].identifier, name="安卓新建隔离场景",
            folder_id=str(state["folder"].id),
        )
        assert result["sort_order"] == 5
        await session.commit()
    async with factory() as session:
        listing = await AndroidTestService(session).list_scenarios(state["project"].identifier, limit=20)
        assert listing["items"][-1]["name"] == "安卓新建隔离场景"
        assert listing["items"][-1]["sort_order"] == 5
