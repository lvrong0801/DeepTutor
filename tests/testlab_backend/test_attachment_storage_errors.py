"""Attachment storage errors must not pretend other files recovered the user's JSON."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import pytest
from fastapi import HTTPException

from deeptutor.testlab_backend.api.v2.api_endpoints import (
    download_attachment_api, get_attachment_content_api,
)
from deeptutor.testlab_backend.config.minio_client import MinIOError


ATTACHMENT_ID = UUID("5bd8a403-45b6-4559-826b-82f252aca2ae")


def attachment():
    return SimpleNamespace(
        id=ATTACHMENT_ID, file_name="test-cases.json",
        object_name="web-tests/project/scene/test-cases.json",
        content_type="application/json", created_at=datetime.now(timezone.utc),
        entity_type=SimpleNamespace(value="web_test_case"),
    )


def db_with(row):
    return SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(
        scalar_one_or_none=Mock(return_value=row),
    )))


@pytest.mark.asyncio
async def test_content_endpoint_preserves_success_contract(monkeypatch):
    monkeypatch.setattr(
        "deeptutor.testlab_backend.config.minio_client.MinIOClient.download_file",
        lambda _key: b'[{"name":"public case"}]',
    )
    response = await get_attachment_content_api(ATTACHMENT_ID, "user", db_with(attachment()))
    assert response["success"] is True
    assert response["attachment_id"] == str(ATTACHMENT_ID)
    assert response["content"] == '[{"name":"public case"}]'


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", [get_attachment_content_api, download_attachment_api])
async def test_missing_object_is_404_not_an_internal_server_error(monkeypatch, endpoint):
    monkeypatch.setattr(
        "deeptutor.testlab_backend.config.minio_client.MinIOClient.download_file",
        Mock(side_effect=MinIOError("missing", code="NoSuchKey")),
    )
    with pytest.raises(HTTPException) as caught:
        await endpoint(ATTACHMENT_ID, "user", db_with(attachment()))
    assert caught.value.status_code == 404
    assert "重新生成或上传" in caught.value.detail
    assert "不会用其他文件替代" in caught.value.detail


@pytest.mark.asyncio
async def test_storage_unavailability_is_503(monkeypatch):
    monkeypatch.setattr(
        "deeptutor.testlab_backend.config.minio_client.MinIOClient.download_file",
        Mock(side_effect=MinIOError("connection failed", code="ConnectionError")),
    )
    with pytest.raises(HTTPException) as caught:
        await download_attachment_api(ATTACHMENT_ID, "user", db_with(attachment()))
    assert caught.value.status_code == 503
    assert "暂不可用" in caught.value.detail


@pytest.mark.asyncio
async def test_unknown_attachment_is_404_without_storage_request(monkeypatch):
    monkeypatch.setattr(
        "deeptutor.testlab_backend.config.minio_client.MinIOClient.download_file",
        Mock(side_effect=AssertionError("missing metadata must not query storage")),
    )
    with pytest.raises(HTTPException) as caught:
        await get_attachment_content_api(ATTACHMENT_ID, "user", db_with(None))
    assert caught.value.status_code == 404
