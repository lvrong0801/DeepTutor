import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from sqlalchemy import create_engine, event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

import pytest
import pytest_asyncio

from deeptutor.testlab_backend.models.attachment import (
    Attachment,
    AttachmentEntityType,
)
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.web_function import WebSubFunction
from deeptutor.testlab_backend.services.web_test_case_stats import (
    count_web_test_cases,
    sync_sub_function_case_counts,
)


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (json.dumps([{"name": "case"}], ensure_ascii=False), 1),
        ('{"test_cases": [{"name": "one"}, {"name": "two"}]}', 2),
        ('{"cases": [{"name": "one"}]}', 1),
        ('{"test_cases": null, "cases": [{"name": "one"}]}', 1),
        ("[]", 0),
        ('{"test_cases": []}', 0),
        ('{"cases": []}', 0),
        (b"\xef\xbb\xbf[{}]", 1),
    ],
)
def test_count_web_test_cases_supports_all_persisted_shapes(content, expected):
    assert count_web_test_cases(content) == expected


@pytest.mark.parametrize("content", ["{}", '{"test_cases": {}}', "not-json", "null"])
def test_count_web_test_cases_rejects_invalid_structure(content):
    with pytest.raises(ValueError):
        count_web_test_cases(content)


def _artifact_result(attachments):
    result = Mock()
    result.scalars.return_value.all.return_value = attachments
    return result


@pytest.mark.asyncio
async def test_reconciles_stale_counts_from_artifacts_without_adding_history():
    scene = SimpleNamespace(id=uuid4(), total_test_cases=30)
    other = SimpleNamespace(id=uuid4(), total_test_cases=10)
    attachments = [
        SimpleNamespace(id=uuid4(), entity_id=scene.id, object_name="first"),
        SimpleNamespace(id=uuid4(), entity_id=scene.id, object_name="second"),
        SimpleNamespace(id=uuid4(), entity_id=other.id, object_name="empty"),
    ]
    session = Mock(
        execute=AsyncMock(return_value=_artifact_result(attachments)),
        flush=AsyncMock(),
    )
    content = {"first": '[{"name": "one"}]', "second": '{"test_cases": [{}, {}]}', "empty": "[]"}

    with patch(
        "deeptutor.testlab_backend.services.web_test_case_stats.MinIOClient.download_file",
        side_effect=lambda name: content[name],
    ):
        counts = await sync_sub_function_case_counts(session, [scene, other])

    assert counts == {scene.id: 3, other.id: 0}
    assert scene.total_test_cases == 3
    assert other.total_test_cases == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["download", "json"])
async def test_failed_artifact_never_zeroes_last_known_count(failure):
    scene = SimpleNamespace(id=uuid4(), total_test_cases=30)
    attachments = [
        SimpleNamespace(id=uuid4(), entity_id=scene.id, object_name="good"),
        SimpleNamespace(id=uuid4(), entity_id=scene.id, object_name="bad"),
    ]
    session = Mock(execute=AsyncMock(return_value=_artifact_result(attachments)))

    def download(name):
        if name == "bad" and failure == "download":
            raise OSError("storage unavailable")
        return "not-json" if name == "bad" else '[{"name": "one"}]'

    with patch(
        "deeptutor.testlab_backend.services.web_test_case_stats.MinIOClient.download_file",
        side_effect=download,
    ):
        counts = await sync_sub_function_case_counts(session, [scene])

    assert counts == {scene.id: None}
    assert scene.total_test_cases == 30


@pytest.mark.asyncio
async def test_id_input_does_not_require_orm_objects():
    scene_id = uuid4()
    other_id = uuid4()
    session = Mock(execute=AsyncMock(return_value=_artifact_result([])))

    assert await sync_sub_function_case_counts(session, (scene_id, other_id)) == {
        scene_id: 0,
        other_id: 0,
    }
    assert await sync_sub_function_case_counts(session, []) == {}


@pytest_asyncio.fixture
async def sqlite_stats_session():
    # The shared test engine is in-memory only; no business tables are created.
    sync_engine = create_engine("sqlite://")

    @event.listens_for(sync_engine, "connect")
    def _support_uuid_values(dbapi_connection, _record):
        dbapi_connection.create_function("gen_random_uuid", 0, lambda: str(uuid4()))

    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"uri": True},
        poolclass=StaticPool,
        creator=lambda: sync_engine.raw_connection().driver_connection,
    )
    async with engine.begin() as connection:
        await connection.run_sync(
            lambda sync_connection: Base.metadata.create_all(
                sync_connection,
                tables=[WebSubFunction.__table__, Attachment.__table__],
            )
        )
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with session_factory() as session:
            yield session
    finally:
        await engine.dispose()
        sync_engine.dispose()


@pytest.mark.asyncio
async def test_real_orm_reconciliation_is_flushed_for_service_aggregation(sqlite_stats_session):
    scene_id = uuid4()
    scene = WebSubFunction(
        id=scene_id,
        project_id=uuid4(),
        function_id=uuid4(),
        identifier="WSF-isolated",
        display_name="隔离场景",
        name="isolated",
        total_test_cases=30,
    )
    sqlite_session = sqlite_stats_session
    sqlite_session.add(scene)
    sqlite_session.add(
        Attachment(
            id=uuid4(),
            entity_id=scene_id,
            entity_type=AttachmentEntityType.WEB_TEST_CASE,
            project_id=scene.project_id,
            file_name="test-cases.json",
            file_size=2,
            content_type="application/json",
            object_name="isolated/test-cases.json",
        )
    )
    await sqlite_session.commit()

    with patch(
        "deeptutor.testlab_backend.services.web_test_case_stats.MinIOClient.download_file",
        return_value="[]",
    ):
        assert await sync_sub_function_case_counts(sqlite_session, [scene]) == {scene_id: 0}

    from sqlalchemy import inspect

    assert not inspect(scene).attrs.total_test_cases.history.has_changes()
    await sqlite_session.refresh(scene)
    assert scene.total_test_cases == 0
    assert scene.updated_at is not None
