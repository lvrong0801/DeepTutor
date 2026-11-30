"""场景顺序隔离回归；不连接开发数据库，不修改真实场景。"""
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from deeptutor.testlab_backend.api.deps import get_web_function_service
from deeptutor.testlab_backend.api.v2.web_functions import router
from deeptutor.testlab_backend.middleware.error_handler import setup_exception_handlers
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.folder import Folder
from deeptutor.testlab_backend.models.folder_type import FolderType
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.team import ProjectTeam, Team
from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.models.web_test import WebTest, WebTestRun  # noqa: F401
from deeptutor.testlab_backend.models.web_function import WebFunction, WebSubFunction
from deeptutor.testlab_backend.services.web_function_service import (
    WebFunctionService,
    WebSubFunctionOrderConflict,
)
from deeptutor.testlab_backend.utils.exceptions import BadRequestException, NotFoundException


@pytest_asyncio.fixture
async def factory():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:", poolclass=StaticPool
    )
    async with engine.begin() as connection:
        await connection.run_sync(
            lambda sync: Base.metadata.create_all(
                sync,
                tables=[
                    Project.__table__,
                    Team.__table__,
                    ProjectTeam.__table__,
                    Folder.__table__,
                    WebFunction.__table__,
                    WebSubFunction.__table__,
                ],
            )
        )
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest_asyncio.fixture
async def grouped(factory):
    async with factory() as session:
        project = Project(
            id=uuid4(), identifier="PR-isolated", name="隔离项目", created_by=uuid4()
        )
        folder = Folder(
            id=uuid4(),
            project_id=project.id,
            name="登录",
            folder_type=FolderType.WEB_TEST,
        )
        other = Folder(
            id=uuid4(),
            project_id=project.id,
            name="其他",
            folder_type=FolderType.WEB_TEST,
        )
        session.add_all([project, folder, other])
        await session.flush()
        scenes = []
        for index in range(4):
            function = WebFunction(
                id=uuid4(),
                project_id=project.id,
                folder_id=folder.id,
                identifier=f"WF-{index}",
                name=f"function-{index}",
                display_name=f"功能{index}",
            )
            scene = WebSubFunction(
                id=uuid4(),
                project_id=project.id,
                function_id=function.id,
                folder_id=folder.id,
                identifier=f"WSF-isolated-{index}",
                name=f"scene-{index}",
                display_name=f"场景{index}",
                sort_order=index + 1,
            )
            session.add_all([function, scene])
            scenes.append(scene)
        other_function = WebFunction(
            id=uuid4(),
            project_id=project.id,
            folder_id=other.id,
            identifier="WF-other",
            name="other-function",
            display_name="其他文件夹的功能",
        )
        session.add(other_function)
        await session.flush()
        unrelated = WebSubFunction(
            id=uuid4(),
            project_id=project.id,
            function_id=other_function.id,
            folder_id=other.id,
            identifier="WSF-other",
            name="other",
            display_name="不可改动",
            sort_order=7,
        )
        session.add(unrelated)
        await session.commit()
        return project, folder, scenes, unrelated


async def persisted(factory, scene):
    async with factory() as session:
        return await session.get(WebSubFunction, scene.id)


def order_payload(scenes):
    return [
        {"id": str(scene.id), "sort_order": str(scene.sort_order)}
        for scene in scenes
    ]


@pytest.mark.asyncio
async def test_four_scenes_are_reordered_atomically_and_survive_a_new_session(factory, grouped):
    project, folder, scenes, unrelated = grouped
    names = [scene.display_name for scene in scenes]
    async with factory() as session:
        result = await WebFunctionService(session).reorder_web_sub_functions(
            project.identifier,
            order_payload([scenes[3], scenes[0], scenes[1], scenes[2]]),
            folder_id=str(folder.id),
        )
        assert [item["id"] for item in result["items"]] == [
            str(scene.id) for scene in [scenes[3], scenes[0], scenes[1], scenes[2]]
        ]

    async with factory() as session:
        refreshed = (
            await session.execute(
                select(WebSubFunction)
                .where(WebSubFunction.folder_id == folder.id)
                .order_by(WebSubFunction.sort_order)
            )
        ).scalars().all()
        assert [scene.display_name for scene in refreshed] == [
            names[3], names[0], names[1], names[2]
        ]
        assert [scene.sort_order for scene in refreshed] == [1, 2, 3, 4]
    assert (await persisted(factory, unrelated)).sort_order == 7


@pytest.mark.asyncio
async def test_stale_or_partial_order_cannot_change_the_folder(factory, grouped):
    project, folder, scenes, unrelated = grouped
    async with factory() as session:
        service = WebFunctionService(session)
        with pytest.raises(WebSubFunctionOrderConflict):
            await service.reorder_web_sub_functions(
                project.identifier,
                order_payload(scenes[:2]),
                folder_id=str(folder.id),
            )
        stale = order_payload(scenes)
        stale[0]["sort_order"] = "999"
        with pytest.raises(WebSubFunctionOrderConflict):
            await service.reorder_web_sub_functions(
                project.identifier, stale, folder_id=str(folder.id)
            )
    for scene in scenes:
        stored = await persisted(factory, scene)
        assert stored.sort_order in {1, 2, 3, 4}
    assert (await persisted(factory, unrelated)).sort_order == 7


@pytest.mark.asyncio
async def test_reordering_does_not_rename_or_reassign_scenes(factory, grouped):
    project, folder, scenes, unrelated = grouped
    async with factory() as session:
        await WebFunctionService(session).reorder_web_sub_functions(
            project.identifier,
            order_payload([scenes[1], scenes[0], scenes[2], scenes[3]]),
            folder_id=str(folder.id),
        )
    for scene in scenes:
        stored = await persisted(factory, scene)
        assert stored.display_name == scene.display_name
        assert stored.folder_id == folder.id
        assert stored.function_id == scene.function_id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs",
    [
        {"folder_id": str(uuid4()), "function_id": str(uuid4())},
        {"folder_id": "not-a-uuid"},
    ],
)
async def test_invalid_order_scope_or_position_is_a_client_error(factory, grouped, kwargs):
    project, folder, scenes, _ = grouped
    async with factory() as session:
        with pytest.raises(BadRequestException) as error:
            await WebFunctionService(session).reorder_web_sub_functions(
                project.identifier, order_payload(scenes), **kwargs
            )
        assert error.value.status_code == 400

    async with factory() as session:
        with pytest.raises(BadRequestException):
            await WebFunctionService(session).reorder_web_sub_functions(
                project.identifier, order_payload(scenes[:1]), folder_id=str(folder.id)
            )
        with pytest.raises(BadRequestException):
            await WebFunctionService(session).reorder_web_sub_functions(
                project.identifier,
                [order_payload(scenes)[0], order_payload(scenes)[0]],
                folder_id=str(folder.id),
            )
        invalid = order_payload(scenes)
        invalid[0]["sort_order"] = "-1"
        with pytest.raises(BadRequestException):
            await WebFunctionService(session).reorder_web_sub_functions(
                project.identifier, invalid, folder_id=str(folder.id)
            )


@pytest.mark.asyncio
async def test_parent_from_another_project_is_never_reordered(factory, grouped):
    project, folder, scenes, _ = grouped
    other_project = Project(
        id=uuid4(), identifier="PR-other", name="其他项目", created_by=uuid4()
    )
    async with factory() as session:
        session.add(other_project)
        await session.commit()

    with pytest.raises(NotFoundException) as error:
        async with factory() as session:
            await WebFunctionService(session).reorder_web_sub_functions(
                other_project.identifier, order_payload(scenes), folder_id=str(folder.id)
            )
    assert error.value.status_code == 404


@pytest.mark.asyncio
async def test_function_scope_does_not_change_other_functions(factory, grouped):
    project, _, scenes, unrelated = grouped
    target_function = scenes[0].function_id
    other_scene = WebSubFunction(
        id=uuid4(),
        project_id=project.id,
        function_id=scenes[1].function_id,
        folder_id=scenes[1].folder_id,
        identifier="WSF-other-function",
        name="other-function",
        display_name="另一功能的场景",
        sort_order=8,
    )
    async with factory() as session:
        session.add(other_scene)
        for scene in scenes:
            stored_scene = await session.get(WebSubFunction, scene.id)
            assert stored_scene is not None
            stored_scene.function_id = target_function
        await session.commit()

    async with factory() as session:
        result = await WebFunctionService(session).reorder_web_sub_functions(
            project.identifier,
            order_payload(scenes),
            function_id=str(target_function),
        )
        assert [scene.sort_order for scene in scenes] == [1, 2, 3, 4]
        assert result["scope"] == "function"
        assert [item["sort_order"] for item in result["items"]] == [1, 2, 3, 4]
    assert (await persisted(factory, unrelated)).sort_order == 7
    assert (await persisted(factory, other_scene)).sort_order == 8


@pytest.mark.asyncio
async def test_commit_failure_rolls_back_every_scene_and_reports_rollback(factory, grouped):
    project, folder, scenes, _ = grouped
    original = [scene.sort_order for scene in scenes]
    async with factory() as session:
        service = WebFunctionService(session)
        rolled_back = False

        async def fail_commit():
            raise RuntimeError("simulated isolated commit failure")

        async def record_rollback():
            nonlocal rolled_back
            rolled_back = True
            await real_rollback()

        real_rollback = session.rollback
        session.commit = fail_commit
        session.rollback = record_rollback
        with pytest.raises(RuntimeError, match="simulated isolated commit failure"):
            await service.reorder_web_sub_functions(
                project.identifier,
                order_payload([scenes[3], scenes[0], scenes[1], scenes[2]]),
                folder_id=str(folder.id),
            )
        assert rolled_back

    for scene, position in zip(scenes, original):
        assert (await persisted(factory, scene)).sort_order == position


@pytest.mark.asyncio
async def test_static_order_route_returns_single_confirmed_order_and_maps_errors(factory, grouped):
    project, folder, scenes, _ = grouped
    app = FastAPI()
    app.include_router(router)
    setup_exception_handlers(app)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://isolated"
    ) as client:
        async with factory() as session:
            app.dependency_overrides[get_web_function_service] = (
                lambda: WebFunctionService(session)
            )
            response = await client.put(
                f"/projects/{project.identifier}/web-functions/sub-functions/order",
                json={
                    "folder_id": str(folder.id),
                    "items": order_payload([scenes[3], scenes[0], scenes[1], scenes[2]]),
                },
            )
        assert response.status_code == 200
        assert [item["sort_order"] for item in response.json()["data"]["items"]] == [1, 2, 3, 4]

        conflict = await client.put(
            f"/projects/{project.identifier}/web-functions/sub-functions/order",
            json={
                "folder_id": str(folder.id),
                "items": order_payload(scenes[:2]),
            },
        )
        assert conflict.status_code == 409
        invalid = await client.put(
            f"/projects/{project.identifier}/web-functions/sub-functions/order",
            json={"folder_id": "not-a-uuid", "items": order_payload(scenes)},
        )
        assert invalid.status_code == 400

        missing_property = await client.put(
            f"/projects/{project.identifier}/web-functions/sub-functions/order",
            json={"folder_id": str(folder.id), "items": [{"id": str(scenes[0].id)}]},
        )
        assert missing_property.status_code == 422
    app.dependency_overrides.clear()
