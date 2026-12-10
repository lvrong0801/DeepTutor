import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from fastapi import HTTPException
import pytest

from deeptutor.testlab_backend.api.v2.api_endpoints import update_attachment_content_api
from deeptutor.testlab_backend.models.attachment import AttachmentEntityType
from deeptutor.testlab_backend.models.web_function import WebSubFunction
from deeptutor.testlab_backend.services.web_function_service import WebFunctionService


def _scene(**overrides):
    values = {
        "id": uuid4(),
        "project_id": uuid4(),
        "function_id": uuid4(),
        "identifier": "WSF-test",
        "display_name": "测试场景",
        "name": "scene",
        "description": None,
        "test_type": "functional",
        "target_pages": [],
        "test_scenario": None,
        "test_data": {},
        "expected_results": [],
        "priority": "medium",
        "tags": [],
        "custom_config": {},
        "folder_id": None,
        "total_test_cases": 30,
        "total_test_runs": 0,
        "last_run_status": None,
        "sort_order": 0,
        "created_at": datetime.now(timezone.utc),
        "updated_at": None,
    }
    return SimpleNamespace(**values | overrides)


@pytest.mark.asyncio
@pytest.mark.parametrize("module_name", [
    "deeptutor.testlab_backend.agents.web_mcp.tools.test_artifacts_tools",
    "deeptutor.testlab_backend.agents.tools.web.artifacts_tools",
])
async def test_repeated_full_save_replaces_stale_count(module_name):
    import importlib

    artifacts = importlib.import_module(module_name)
    scene_id = uuid4()
    scene = SimpleNamespace(
        id=scene_id,
        project_id=uuid4(),
        display_name="用户管理",
        total_test_cases=30,
    )
    attachment = SimpleNamespace(id=uuid4(), file_size=100)
    session = Mock()
    session.execute = AsyncMock(side_effect=[
        Mock(scalar_one_or_none=Mock(return_value=scene)),
        Mock(scalar_one_or_none=Mock(return_value=attachment)),
    ])
    session.add = Mock()
    session.commit = AsyncMock()
    session.refresh = AsyncMock()

    class SessionFactory:
        async def __aenter__(self):
            return session

        async def __aexit__(self, *_args):
            return False

    cases = [{"name": f"case-{index}"} for index in range(10)]
    with patch.object(artifacts, "async_session_factory", return_value=SessionFactory()), patch.object(
        artifacts.MinIOClient, "upload_bytes"
    ) as upload:
        result = await artifacts.save_web_test_cases.coroutine(
            str(scene_id), cases, "PR-test"
        )

    assert result["success"] is True
    assert result["test_cases_count"] == 10
    assert scene.total_test_cases == 10
    assert "共 10 个" in attachment.description
    assert len(upload.call_args.kwargs["data"]) > 0


@pytest.mark.asyncio
@pytest.mark.parametrize("module_name", [
    "deeptutor.testlab_backend.agents.web_mcp.tools.test_artifacts_tools",
    "deeptutor.testlab_backend.agents.tools.web.artifacts_tools",
])
@pytest.mark.parametrize(("test_cases", "code"), [
    ('[{"name": "double serialized"}]', "invalid_test_cases_payload"),
    ('{"test_cases": [{"name": "one"}]}', "invalid_test_cases_payload"),
    ('[{"name": "truncated"}', "invalid_test_cases_payload"),
    ([{"name": "valid"}, "not an object"], "invalid_test_case_item"),
    ([{"name": object()}], "unserializable_test_case"),
])
async def test_case_full_save_rejects_malformed_payload_before_persistence(
    module_name, test_cases, code,
):
    import importlib

    artifacts = importlib.import_module(module_name)
    with (
        patch.object(artifacts, "async_session_factory") as database,
        patch.object(artifacts.MinIOClient, "upload_bytes") as upload,
    ):
        result = await artifacts.save_web_test_cases.coroutine(
            str(uuid4()), test_cases, "PR-test",
        )
    assert result["success"] is False and result["code"] == code
    database.assert_not_called()
    upload.assert_not_called()


@pytest.mark.asyncio
async def test_scene_list_reads_verified_counts_not_cached_database_values():
    scene = _scene()
    service = WebFunctionService.__new__(WebFunctionService)
    service.project_repo = Mock(get_by_identifier=AsyncMock(return_value=SimpleNamespace(id=scene.project_id)))
    service.session = Mock()
    service.web_sub_function_repo = Mock(get_by_project=AsyncMock(return_value=([scene], 1)))

    with patch(
        "deeptutor.testlab_backend.services.web_function_service.sync_sub_function_case_counts",
        new=AsyncMock(side_effect=lambda _session, _items: setattr(scene, "total_test_cases", 10)),
    ) as sync:
        result = await service.list_web_sub_functions("PR-test")

    assert result["items"][0]["total_test_cases"] == 10
    assert sync.await_args.args[1] == [scene]


@pytest.mark.asyncio
async def test_parent_list_aggregates_all_scenes_and_empty_empty_children():
    function = SimpleNamespace(
        id=uuid4(), identifier="WF-1", display_name="用户", name="users",
        description=None, base_url=None, business_module=None, folder_id=None,
        total_test_cases=30, total_test_runs=0, last_run_status=None,
        sort_order=0, created_at=datetime.now(timezone.utc), total_sub_functions=1,
    )
    first = _scene(function_id=function.id, total_test_cases=30)
    second = _scene(function_id=function.id, total_test_cases=7)
    other_function = SimpleNamespace(**vars(function) | {"id": uuid4(), "identifier": "WF-2"})
    service = WebFunctionService.__new__(WebFunctionService)
    service.session = Mock()
    service.session.execute = AsyncMock(return_value=Mock(
        scalars=Mock(return_value=Mock(all=Mock(return_value=[first, second])))
    ))
    service.project_repo = Mock(get_by_identifier=AsyncMock(return_value=SimpleNamespace(id=uuid4())))
    service.web_function_repo = Mock(get_by_project=AsyncMock(return_value=([function, other_function], 2)))

    async def verify(_session, items):
        assert items == [first, second]
        first.total_test_cases = 10
        return {first.id: 10, second.id: 7}

    with patch(
        "deeptutor.testlab_backend.services.web_function_service.sync_sub_function_case_counts",
        new=AsyncMock(side_effect=verify),
    ):
        result = await service.list_web_functions("PR-test", limit=20)

    assert result["items"][0]["total_test_cases"] == 17
    assert result["items"][0]["total_sub_functions"] == 2
    assert result["items"][1]["total_test_cases"] == 0
    assert service.session.execute.await_count == 1


@pytest.mark.asyncio
async def test_parent_count_does_not_pretend_unverified_scenes_are_empty():
    function = SimpleNamespace(
        id=uuid4(), identifier="WF-1", display_name="用户", name="users",
        description=None, base_url=None, business_module=None, folder_id=None,
        total_test_cases=30, total_test_runs=0, last_run_status=None,
        sort_order=0, created_at=datetime.now(timezone.utc), total_sub_functions=1,
    )
    first = _scene(function_id=function.id, total_test_cases=30)
    second = _scene(function_id=function.id, total_test_cases=7)
    service = WebFunctionService.__new__(WebFunctionService)
    service.session = Mock()
    service.session.execute = AsyncMock(return_value=Mock(
        scalars=Mock(return_value=Mock(all=Mock(return_value=[first, second])))
    ))
    service.project_repo = Mock(get_by_identifier=AsyncMock(return_value=SimpleNamespace(id=uuid4())))
    service.web_function_repo = Mock(get_by_project=AsyncMock(return_value=([function], 1)))

    with patch(
        "deeptutor.testlab_backend.services.web_function_service.sync_sub_function_case_counts",
        new=AsyncMock(return_value={first.id: None, second.id: 2}),
    ) as sync:
        result = await service.list_web_functions("PR-test", limit=20)

    assert result["items"][0]["total_test_cases"] == 30
    assert first.total_test_cases == 30
    assert second.total_test_cases == 7
    assert sync.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("second_fails", "expected"), [(False, 17), (True, 30)])
async def test_parent_detail_only_aggregates_verified_counts(second_fails, expected):
    first = _scene(total_test_cases=30)
    second = _scene(function_id=first.function_id, total_test_cases=7)
    function = SimpleNamespace(
        id=first.function_id, identifier="WF-1", display_name="用户", name="users",
        description=None, base_url=None, business_module=None, folder_id=None,
        navigation=None, pages=[], tags=[], custom_config={},
        total_test_cases=30, total_test_runs=0, last_run_status=None,
        sort_order=0, created_at=datetime.now(timezone.utc), updated_at=None,
        total_sub_functions=2, sub_functions=[first, second],
    )
    first_artifact = SimpleNamespace(
        id=uuid4(), entity_id=first.id, object_name="isolated/first.json",
    )
    second_artifact = SimpleNamespace(
        id=uuid4(), entity_id=second.id, object_name="isolated/second.json",
    )
    service = WebFunctionService.__new__(WebFunctionService)
    service.session = Mock(execute=AsyncMock(return_value=Mock(
        scalars=Mock(return_value=Mock(all=Mock(return_value=[first_artifact, second_artifact])))
    )), flush=AsyncMock())
    service.web_function_repo = Mock(
        get_by_id_with_relations=AsyncMock(return_value=function)
    )

    def download(name):
        if second_fails and name == second_artifact.object_name:
            raise OSError("storage unavailable")
        return (
            json.dumps([{}] * 10) if name == first_artifact.object_name
            else json.dumps([{}] * 7)
        )

    with patch(
        "deeptutor.testlab_backend.services.web_test_case_stats.MinIOClient.download_file",
        side_effect=download,
    ):
        result = await service.get_web_function(str(function.id))

    assert result["total_test_cases"] == expected
    assert first.total_test_cases == 10
    assert second.total_test_cases == 7


@pytest.mark.asyncio
async def test_single_scene_read_reconciles_before_response():
    scene = _scene()
    service = WebFunctionService.__new__(WebFunctionService)
    service.session = Mock()
    service.web_sub_function_repo = Mock(get_by_id_with_relations=AsyncMock(return_value=scene))
    with patch(
        "deeptutor.testlab_backend.services.web_function_service.sync_sub_function_case_counts",
        new=AsyncMock(),
    ) as sync:
        result = await service.get_web_sub_function(str(scene.id))
    assert result["total_test_cases"] == 30
    sync.assert_awaited_once_with(service.session, [scene])


@pytest.mark.asyncio
async def test_web_folder_badge_uses_actual_scenes_not_stale_parent_counts():
    from deeptutor.testlab_backend.models.folder_type import FolderType
    from deeptutor.testlab_backend.services.folder_service import FolderService
    folder = SimpleNamespace(
        id=uuid4(), project_id=uuid4(), name="登录", folder_type=FolderType.WEB_TEST,
        description=None, parent_id=None,
    )
    parents = [SimpleNamespace(
        id=uuid4(), identifier=f"WF-{index}", display_name=f"功能{index}", name=f"f{index}",
        description=None, base_url=None, business_module=None, folder_id=folder.id,
        total_sub_functions=count, total_test_cases=0, sort_order=index,
    ) for index, count in enumerate((13, 1, 11, 13, 1))]
    service = FolderService.__new__(FolderService)
    service.repo = Mock(get_with_counts=AsyncMock(return_value={
        "direct_cases_count": 0, "cases_count": 0, "sub_folders_count": 0,
    }))
    service.session = Mock(execute=AsyncMock(side_effect=[
        Mock(scalars=Mock(return_value=Mock(all=Mock(return_value=parents)))),
        # 当前服务先读取直属子目录，再精确读取归属这些目录的子功能数。
        Mock(scalars=Mock(return_value=Mock(all=Mock(return_value=[])))),
        Mock(scalar_one=Mock(return_value=4)),
    ]))

    result = await service._folder_to_info(folder, "PR-test")

    assert sum(parent.total_sub_functions for parent in parents) == 39
    assert result.total_sub_functions == 4
    count_query = service.session.execute.await_args_list[2].args[0]
    expected_filter = (
        (WebSubFunction.project_id == folder.project_id)
        & WebSubFunction.folder_id.in_([folder.id])
    )
    assert count_query.whereclause.compare(expected_filter)


@pytest.mark.asyncio
async def test_manual_case_edit_validates_before_upload_and_synchronizes_count():
    attachment = SimpleNamespace(
        id=uuid4(), entity_id=uuid4(), entity_type=AttachmentEntityType.WEB_TEST_CASE,
        object_name="case.json", content_type="application/json", file_size=100,
    )
    scene = _scene(id=attachment.entity_id)
    db = Mock(
        execute=AsyncMock(side_effect=[
            Mock(scalar_one_or_none=Mock(return_value=attachment)),
            Mock(scalars=Mock(return_value=Mock(all=Mock(return_value=[])))),
        ]),
        get=AsyncMock(return_value=scene), commit=AsyncMock(), rollback=AsyncMock(),
        refresh=AsyncMock(), flush=AsyncMock(),
    )
    with patch(
        "deeptutor.testlab_backend.config.minio_client.MinIOClient.download_file",
        return_value=b"[]",
    ), patch(
        "deeptutor.testlab_backend.config.minio_client.MinIOClient.upload_bytes"
    ) as upload:
        response = await update_attachment_content_api(
            attachment.id, {"content": "[]"}, uuid4(), db
        )
    assert response["success"] is True
    assert scene.total_test_cases == 0
    upload.assert_called_once()
    assert db.execute.await_count == 2
    assert db.commit.await_count == 2
    db.rollback.assert_not_awaited()

    upload.reset_mock()
    db.execute = AsyncMock(
        return_value=Mock(scalar_one_or_none=Mock(return_value=attachment))
    )
    with pytest.raises(HTTPException) as error:
        await update_attachment_content_api(
            attachment.id, {"content": "not-json"}, uuid4(), db
        )
    assert error.value.status_code == 422
    upload.assert_not_called()
    assert scene.total_test_cases == 0
    db.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_case_edit_uses_full_scene_count_and_restores_object_on_db_failure():
    attachment = SimpleNamespace(
        id=uuid4(), entity_id=uuid4(), entity_type=AttachmentEntityType.WEB_TEST_CASE,
        object_name="isolated/cases.json", content_type="application/json", file_size=100,
    )
    scene = _scene(id=attachment.entity_id)
    original_content = b'[{"name": "original-1"}, {"name": "original-2"}]'
    storage = {attachment.object_name: original_content}

    def upload_bytes(*, object_name, data, content_type):
        assert object_name == attachment.object_name
        assert content_type == attachment.content_type
        storage[object_name] = data

    db = Mock(
        execute=AsyncMock(
            return_value=Mock(scalar_one_or_none=Mock(return_value=attachment))
        ),
        get=AsyncMock(return_value=scene),
        commit=AsyncMock(side_effect=OSError("database unavailable")),
        rollback=AsyncMock(), refresh=AsyncMock(), flush=AsyncMock(),
    )
    with patch(
        "deeptutor.testlab_backend.config.minio_client.MinIOClient.download_file",
        side_effect=lambda name: storage[name],
    ), patch(
        "deeptutor.testlab_backend.config.minio_client.MinIOClient.upload_bytes",
        side_effect=upload_bytes,
    ) as upload, patch(
        "deeptutor.testlab_backend.services.web_test_case_stats.sync_sub_function_case_counts",
        new=AsyncMock(),
    ) as sync, pytest.raises(HTTPException) as error:
        await update_attachment_content_api(
            attachment.id, {"content": '[{"name": "edited"}]'}, uuid4(), db
        )

    assert error.value.status_code == 500
    assert storage[attachment.object_name] == original_content
    assert upload.call_count == 2
    sync.assert_not_awaited()
    db.rollback.assert_awaited_once()
