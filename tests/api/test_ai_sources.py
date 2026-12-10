from unittest.mock import AsyncMock

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from deeptutor.api.routers.ai_sources import router
from deeptutor.testlab_backend.utils.exceptions import BadRequestException
from deeptutor.testlab_backend.utils.file_parser import MAX_FILE_SIZE


def client() -> TestClient:
    app = FastAPI()
    app.include_router(router, prefix="/api/ai-sources")
    return TestClient(app)


@pytest.fixture(autouse=True)
def persistent_store(monkeypatch, tmp_path):
    from deeptutor.services.storage.ai_source_store import AISourceStore

    store = AISourceStore(tmp_path)
    monkeypatch.setattr("deeptutor.api.routers.ai_sources._store", lambda: store)
    return store


def test_projectless_image_parse_returns_content_for_the_current_assistant(monkeypatch):
    parse = AsyncMock(return_value={
        "filename": "screen.png", "file_type": "image", "text": "画面里的步骤", "chars": 6, "truncated": False,
    })
    monkeypatch.setattr("deeptutor.api.routers.ai_sources.extract_text_from_upload", parse)
    response = client().post(
        "/api/ai-sources/parse-file",
        files={"file": ("screen.png", b"synthetic-image", "image/png")},
        data={"module_id": "web_agent", "project_id": "PR-1"},
    )
    assert response.status_code == 200
    assert response.json()["text"] == "画面里的步骤"
    assert response.json()["file_type"] == "image"
    parse.assert_awaited_once_with("screen.png", b"synthetic-image", pdf_mode="text")
    result = response.json()
    assert result["module_id"] == "web_agent" and result["persisted"] is True
    original = client().get(result["download_url"])
    assert original.content == b"synthetic-image"
    loaded = client().get(f"/api/ai-sources/{result['attachment_id']}?module_id=web_agent")
    assert loaded.json()["text"] == "画面里的步骤"
    assert client().get(f"/api/ai-sources/{result['attachment_id']}?module_id=api_agent").status_code == 404


def test_pdf_parse_uses_existing_vision_extractor_without_guessing_a_project(monkeypatch):
    parse = AsyncMock(return_value={"filename": "guide.pdf", "file_type": "pdf", "text": "文档内容", "chars": 4, "truncated": False})
    monkeypatch.setattr("deeptutor.api.routers.ai_sources.extract_text_from_upload", parse)
    response = client().post(
        "/api/ai-sources/parse-file",
        files={"file": ("guide.pdf", b"synthetic-pdf", "application/pdf")},
    )
    assert response.status_code == 200
    # PDF 默认 auto:有文本层走结构化抽取,扫描页自动回退视觉识别
    parse.assert_awaited_once_with("guide.pdf", b"synthetic-pdf", pdf_mode="auto")


def test_input_failures_are_bounded_and_exposed_without_content_leaks(monkeypatch):
    parse = AsyncMock(side_effect=BadRequestException(message="unsupported-source"))
    monkeypatch.setattr("deeptutor.api.routers.ai_sources.extract_text_from_upload", parse)
    response = client().post(
        "/api/ai-sources/parse-file", files={"file": ("bad.exe", b"not-a-supported-document", "application/octet-stream")},
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "unsupported-source"
    oversize = AsyncMock()
    monkeypatch.setattr("deeptutor.api.routers.ai_sources.extract_text_from_upload", oversize)
    result = client().post(
        "/api/ai-sources/parse-file", files={"file": ("large.txt", b"x" * (MAX_FILE_SIZE + 1), "text/plain")},
    )
    assert result.status_code == 413
    assert result.json()["detail"] == "文件大小超过20MB限制"
    oversize.assert_not_awaited()
