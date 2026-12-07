"""Report attachment and UTF-8 download regressions; no live DB or target site required."""
from httpx import ASGITransport, AsyncClient
import pytest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from deeptutor.testlab_backend.api.v2 import api_endpoints, attachments
from deeptutor.testlab_backend.api.deps import get_current_user_id


MODULES = [
    "deeptutor.testlab_backend.agents.web_mcp.tools.test_artifacts_tools",
    "deeptutor.testlab_backend.agents.tools.web.artifacts_tools",
]


def _module(name):
    import importlib
    return importlib.import_module(name)


class _Session:
    def __init__(self, project):
        self.run = SimpleNamespace(
            project_id=project.id, identifier="WTR-1",
            report_path="allure-reports/PR-1/WTR-1/index.html",
        )
        self.project = project
        self.execute = AsyncMock(return_value=Mock(scalar_one_or_none=Mock(return_value=self.run)))
        self.get = AsyncMock(return_value=project)
        self.add = Mock()
        self.flush = AsyncMock()
        self.commit = AsyncMock()
        self.rollback = AsyncMock()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False


@pytest.mark.asyncio
@pytest.mark.parametrize("module_name", MODULES)
@pytest.mark.parametrize("content", [
    '<?xml version="1.0" encoding="utf-8"?><testsuite tests="41" />',
    '<html>', '{"html": "only JSON"}', '<html><body></html>',
])
async def test_report_rejects_non_html_before_upload_or_pointer_change(module_name, content):
    artifacts = _module(module_name)
    session = _Session(SimpleNamespace(id=uuid4(), identifier="PR-1"))
    pointer = session.run.report_path
    with patch.object(artifacts, "async_session_factory", return_value=session), patch.object(
        artifacts.MinIOClient, "upload_bytes"
    ) as upload:
        result = await artifacts.save_web_test_report.coroutine(
            str(uuid4()), report_content=content, project_identifier="PR-1",
        )
    assert result["success"] is False
    assert result["code"] == "invalid_html_report"
    upload.assert_not_called()
    session.commit.assert_not_awaited()
    assert session.run.report_path == pointer
    session.add.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("module_name", MODULES)
async def test_html_archive_preserves_local_report_pointer_and_project(module_name, tmp_path):
    artifacts = _module(module_name)
    project = SimpleNamespace(id=uuid4(), identifier="PR-1")
    session = _Session(project)
    session.execute = AsyncMock(side_effect=[
        Mock(scalar_one_or_none=Mock(return_value=session.run)),
        Mock(scalar_one_or_none=Mock(return_value=None)),
    ])
    report = tmp_path / "index.html"
    report.write_bytes("<!doctype html><html><body>real report</body></html>".encode())
    pointer = session.run.report_path
    with patch.object(artifacts, "async_session_factory", return_value=session), patch.object(
        artifacts.MinIOClient, "upload_bytes"
    ) as upload:
        result = await artifacts.save_web_test_report.coroutine(
            str(uuid4()), report_path=str(report), project_identifier="PR-1",
        )
    assert result["success"] is True
    assert upload.call_args.kwargs["data"] == report.read_bytes()
    assert session.run.report_path == pointer
    assert result["report_path"].startswith("web-tests/PR-1/runs/")
    assert result["report_path"].endswith("/report-allure.html")
    assert result["report_path"] != session.run.report_path
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("module_name", MODULES)
async def test_html_archive_rejects_another_project_before_upload(module_name):
    artifacts = _module(module_name)
    session = _Session(SimpleNamespace(id=uuid4(), identifier="PR-other"))
    session.get = AsyncMock(return_value=session.project)
    with patch.object(artifacts, "async_session_factory", return_value=session), patch.object(
        artifacts.MinIOClient, "upload_bytes"
    ) as upload:
        result = await artifacts.save_web_test_report.coroutine(
            str(uuid4()), report_content="<html><body>report</body></html>", project_identifier="PR-1",
        )
    assert result["code"] == "report_project_mismatch"
    upload.assert_not_called()
    session.commit.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("module_name", MODULES)
@pytest.mark.parametrize("project_identifier", ["", "PR-other"])
async def test_html_archive_requires_matching_project(module_name, project_identifier):
    artifacts = _module(module_name)
    session = _Session(SimpleNamespace(id=uuid4(), identifier="PR-1"))
    with patch.object(artifacts, "async_session_factory", return_value=session), patch.object(
        artifacts.MinIOClient, "upload_bytes"
    ) as upload:
        result = await artifacts.save_web_test_report.coroutine(
            str(uuid4()), report_content="<html><body>report</body></html>",
            project_identifier=project_identifier,
        )
    assert result["code"] == "report_project_mismatch"
    upload.assert_not_called()
    session.commit.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("module_name", MODULES)
async def test_html_archive_storage_failure_does_not_commit(module_name):
    artifacts = _module(module_name)
    session = _Session(SimpleNamespace(id=uuid4(), identifier="PR-1"))
    with patch.object(artifacts, "async_session_factory", return_value=session), patch.object(
        artifacts.MinIOClient, "upload_bytes", side_effect=RuntimeError("storage unavailable"),
    ):
        result = await artifacts.save_web_test_report.coroutine(
            str(uuid4()), report_content="<html><body>report</body></html>", project_identifier="PR-1",
        )
    assert result["success"] is False and result["code"] == "report_storage_failed"
    session.commit.assert_not_awaited()
    session.rollback.assert_awaited_once()
    session.add.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("module_name", MODULES)
async def test_html_archive_accepts_allure_implicit_body(module_name):
    from deeptutor.testlab_backend.agents.web_mcp.tools.test_artifacts_tools import _html_report_bytes

    assert _html_report_bytes(
        b'<!doctype html><html><head><title>Allure Report</title></head><script>allureData = {};</script></html>'
    ) is not None
    assert _html_report_bytes(b'<div><html></html></div>') is None
    assert _html_report_bytes(b'<div><html><body></body></html></div>') is None


def test_attachment_filename_header_is_ascii_and_keeps_utf8_filename():
    header = attachments.attachment_disposition("test-cases-平台管理员.json")
    header.encode("ascii")
    assert "filename*=UTF-8''test-cases-%E5%B9%B3%E5%8F%B0%E7%AE%A1%E7%90%86%E5%91%98.json" in header
    assert 'filename="test-cases-_____.json"' in header


def test_attachment_filename_header_strips_controls_and_bounds_length():
    header = attachments.attachment_disposition('报告"\r\nInjected: yes\\' + "文" * 300 + ".json")
    header.encode("ascii")
    assert "Injected:" not in header and "\r" not in header and "\n" not in header
    assert header.count('"') == 2
    fallback = header.split('filename="', 1)[1].split('"', 1)[0]
    assert 0 < len(fallback) <= 240
    assert all(char.isalnum() or char in "._-" for char in fallback)
    encoded_name = header.split("filename*=UTF-8''", 1)[1]
    assert "%0D" not in encoded_name and "%0A" not in encoded_name
    assert len(encoded_name) < 1500


@pytest.mark.asyncio
async def test_unicode_service_attachment_download_over_asgi():
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(attachments.attachments_router, prefix="/api/v2")
    payload = b'{"case": "real bytes"}'
    service = SimpleNamespace(download_attachment=AsyncMock(
        return_value=(payload, "测试用例.json", "application/json"),
    ))
    app.dependency_overrides[attachments.get_attachment_service] = lambda: service
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(f"/api/v2/projects/PR-1/attachments/{uuid4()}/download")
    assert response.status_code == 200
    assert response.content == payload
    assert "filename*=UTF-8''" in response.headers["content-disposition"]
    response.headers["content-disposition"].encode("latin-1")


@pytest.mark.asyncio
async def test_unicode_legacy_attachment_download_over_asgi():
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(api_endpoints.router, prefix="/api/v2")
    payload = b'{"case": "real bytes"}'
    session = AsyncMock()
    session.execute.return_value = Mock(scalar_one_or_none=Mock(return_value=SimpleNamespace(
        object_name="projects/PR-1/cases.json", file_name="测试用例.json",
        content_type="application/json",
    )))

    async def override_session():
        yield session

    app.dependency_overrides[attachments.get_db] = override_session
    app.dependency_overrides[get_current_user_id] = lambda: uuid4()
    with patch("deeptutor.testlab_backend.config.minio_client.MinIOClient.download_file", return_value=payload):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(f"/api/v2/attachments/{uuid4()}/download")
    assert response.status_code == 200
    assert response.content == payload
    assert "filename*=UTF-8''" in response.headers["content-disposition"]
    response.headers["content-disposition"].encode("latin-1")
