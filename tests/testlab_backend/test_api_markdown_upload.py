"""Markdown 接口文档复用 AI 转换链路，不经过 OpenAPI JSON/YAML 机械解析。"""

import asyncio
import json
import logging
import sys
import types
from pathlib import Path

import pytest
from fastapi import HTTPException


@pytest.fixture
def converter_module():
    """Load the real converter with only its bound model factory substituted."""
    before = dict(sys.modules)
    llms = types.ModuleType("deeptutor.testlab_backend.core.llms")
    llms.get_backup_text_model = lambda: None
    llms.build_document_text_model = lambda: None
    llms.is_model_timeout = lambda exc: isinstance(exc, (asyncio.TimeoutError, TimeoutError))
    sys.modules[llms.__name__] = llms
    module = __import__("deeptutor.testlab_backend.services.api_doc_converter", fromlist=["*"])
    yield module
    sys.modules.clear()
    sys.modules.update(before)


@pytest.fixture
def api_endpoints(converter_module):
    """Import the real route without unrelated routers and optional LLM dependencies."""
    before = dict(sys.modules)
    package = types.ModuleType("deeptutor.testlab_backend.api")
    package.__path__ = [str(Path(__file__).parents[2] / "deeptutor/testlab_backend/api")]
    sys.modules["deeptutor.testlab_backend.api"] = package
    module = __import__("deeptutor.testlab_backend.api.v2.api_endpoints", fromlist=["*"])
    yield module
    sys.modules.clear()
    sys.modules.update(before)


@pytest.fixture
def local_text_only(monkeypatch, api_endpoints):
    async def extract(filename, raw, **kwargs):
        assert kwargs["pdf_mode"] == "text"
        return {"text": raw.decode("utf-8").strip(), "truncated": False}

    # Synthetic Markdown regression only; PDF/Word real parsers are out of scope.
    module = __import__("deeptutor.testlab_backend.utils.file_parser", fromlist=["*"])
    monkeypatch.setattr(module, "extract_text_from_upload", extract)


@pytest.mark.asyncio
async def test_markdown_text_is_passed_to_ai_converter(api_endpoints, monkeypatch):
    seen = {}

    async def fake_convert(text, filename):
        seen["text"] = text
        seen["filename"] = filename
        return {
            "openapi": "3.0.1",
            "info": {"title": "Markdown API", "version": "1.0.0"},
            "paths": {"/api/notices": {"post": {"summary": "创建公告", "responses": {"200": {"description": "ok"}}}}},
        }

    monkeypatch.setattr(
        "deeptutor.testlab_backend.services.api_doc_converter.convert_doc_text_to_openapi",
        fake_convert,
    )
    markdown = (
        "# 公告接口\n\n"
        "## 创建公告\n\n"
        "- 请求方法：POST\n"
        "- 请求路径：/api/notices\n\n"
        "| 参数 | 类型 | 必填 |\n| --- | --- | --- |\n| title | string | 是 |\n"
    ).encode("utf-8")

    spec = await api_endpoints._resolve_openapi_spec("notice-api.md", markdown)

    assert seen == {"text": markdown.decode("utf-8").strip(), "filename": "notice-api.md"}
    assert spec["paths"]["/api/notices"]["post"]["summary"] == "创建公告"


@pytest.mark.asyncio
async def test_markdown_converter_empty_paths_is_rejected(api_endpoints, monkeypatch):
    async def fake_convert(text, filename):
        return {"openapi": "3.0.1", "info": {"title": "empty", "version": "1"}}

    monkeypatch.setattr(
        "deeptutor.testlab_backend.services.api_doc_converter.convert_doc_text_to_openapi",
        fake_convert,
    )
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as caught:
        await api_endpoints._resolve_openapi_spec("empty.md", b"# no endpoints")
    assert caught.value.status_code == 400
    assert "paths" in caught.value.detail


@pytest.mark.asyncio
async def test_conversion_failure_logs_stage_not_document(api_endpoints, caplog, monkeypatch):
    from deeptutor.testlab_backend.services.api_doc_converter import DocumentConversionError

    async def fake_convert(text, filename):
        raise DocumentConversionError("mock model unavailable")

    monkeypatch.setattr(
        "deeptutor.testlab_backend.services.api_doc_converter.convert_doc_text_to_openapi",
        fake_convert,
    )
    private_text = "此段私有文档内容不允许进入诊断日志"
    with caplog.at_level(logging.INFO), pytest.raises(Exception) as caught:
        await api_endpoints._resolve_openapi_spec("private-api.md", private_text.encode("utf-8"))
    assert caught.value.status_code == 502
    records = [record for record in caplog.records if record.name == api_endpoints.__name__]
    assert [record.getMessage() for record in records] == [
        f"接口文档解析开始: ext=.md bytes={len(private_text.encode('utf-8'))}",
        f"接口文档文本抽取完成: ext=.md bytes={len(private_text.encode('utf-8'))} text_chars={len(private_text)} truncated=False",
        f"接口文档 AI 转换失败: ext=.md bytes={len(private_text.encode('utf-8'))} error_type=DocumentConversionError",
    ]
    assert records[0].exc_info is None
    assert records[1].exc_info is None
    assert records[2].exc_info is None
    assert private_text not in caplog.text
    assert "private-api.md" not in caplog.text


from langchain_core.runnables import Runnable


class OfflineModel(Runnable):
    """模型端点替身；bind/with_fallbacks 保留实际 LangChain 行为。"""

    def __init__(self, *answers):
        super().__init__()
        self.answers = list(answers)
        self.calls = []
        self.kwargs = None

    def bind(self, **kwargs):
        self.kwargs = kwargs
        return types.SimpleNamespace(ainvoke=self.ainvoke)

    def invoke(self, input, config=None, **kwargs):
        raise AssertionError("offline converter is asynchronous")

    async def ainvoke(self, messages, config=None, **kwargs):
        self.calls.append(messages)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return types.SimpleNamespace(content=answer)


def valid_spec_json():
    return json.dumps({"openapi": "3.0.0", "info": {"title": "offline", "version": "1"},
                       "paths": {"/health": {"get": {"responses": {"200": {"description": "ok"}}}}}})


@pytest.mark.asyncio
async def test_document_model_constructs_bounded_client_and_keeps_shared_defaults(monkeypatch):
    pytest.importorskip("langchain_openai")
    openapi = types.ModuleType("deeptutor.services.llm.openai_http_client")
    openapi.sanitize_invalid_proxy_env = lambda: None
    monkeypatch.setitem(sys.modules, openapi.__name__, openapi)
    settings = types.ModuleType("deeptutor.testlab_backend.config.settings")
    settings.settings = types.SimpleNamespace(
        llm_api_base="http://offline.invalid/v1",
        llm_api_key="offline-not-a-credential", llm_model="offline-model",
        image_parser_api_base="http://offline.invalid/v1",
        image_parser_api_key="offline-not-a-credential", image_parser_model="offline-vision",
    )
    monkeypatch.setitem(sys.modules, settings.__name__, settings)
    from deeptutor.testlab_backend.core.llms import (
        build_document_text_model, build_text_model, get_document_image_model,
    )
    primary = build_document_text_model()
    vision = get_document_image_model()
    generic = build_text_model(
        api_base=settings.settings.llm_api_base, api_key=settings.settings.llm_api_key,
        model_name=settings.settings.llm_model,
    )
    assert (primary.request_timeout, primary.max_retries, primary.root_async_client.max_retries) == (300, 1, 1)
    assert (vision.request_timeout, vision.max_retries, vision.root_async_client.max_retries) == (180, 1, 1)
    assert (generic.request_timeout, generic.max_retries, generic.root_async_client.max_retries) == (120, 6, 6)
    assert primary is not generic

    captured = {}
    import httpx

    class Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            captured.update(json.loads(request.content))
            captured["transport_timeout"] = request.extensions["timeout"]
            return httpx.Response(200, json={
                "id": "offline", "object": "chat.completion", "created": 0,
                "model": "offline-model",
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": valid_spec_json()}}],
            }, request=request)

    primary.root_async_client._client._transport = Transport()
    result = await primary.ainvoke("hello", timeout=7)
    assert "timeout" not in captured and "max_retries" not in captured
    assert set(captured["transport_timeout"].values()) == {7.0}
    assert result.content == valid_spec_json()


@pytest.mark.asyncio
async def test_converter_times_out_without_backup_and_propagates_bounded_client(converter_module, monkeypatch):
    model = OfflineModel(asyncio.TimeoutError())
    monkeypatch.setattr(converter_module, "build_document_text_model", lambda: model)
    with pytest.raises(converter_module.DocumentModelTimeoutError) as caught:
        await converter_module.convert_doc_text_to_openapi("private document", "private.md")
    assert model.kwargs == {"timeout": 300}
    assert len(model.calls) == 1  # The SDK client owns its initial request + one retry.
    assert "private" not in str(caught.value)
    assert "TimeoutError" not in str(caught.value)


@pytest.mark.asyncio
async def test_converter_tries_backup_and_never_pins_fallback_permanently(converter_module, monkeypatch):
    primary, backup = OfflineModel(TimeoutError()), OfflineModel(valid_spec_json())
    monkeypatch.setattr(converter_module, "build_document_text_model", lambda: primary)
    monkeypatch.setattr(converter_module, "get_backup_text_model", lambda: backup)
    spec = await converter_module.convert_doc_text_to_openapi("doc", "doc.md")
    assert spec["paths"]
    assert len(primary.calls) == 1 and len(backup.calls) == 1
    backup.answers.append(valid_spec_json())
    second_model = converter_module._get_model()
    second = await second_model.bind(timeout=300).ainvoke([])
    assert second.content == valid_spec_json()
    assert len(primary.calls) == 2


@pytest.mark.asyncio
async def test_converter_success_uses_document_budget(converter_module, monkeypatch):
    model = OfflineModel(valid_spec_json())
    monkeypatch.setattr(converter_module, "build_document_text_model", lambda: model)
    spec = await converter_module.convert_doc_text_to_openapi("doc", "doc.md")
    assert spec["paths"]
    assert model.kwargs == {"timeout": 300}


@pytest.mark.asyncio
async def test_converter_transport_failure_does_not_echo_model_exception(converter_module, monkeypatch):
    model = OfflineModel(RuntimeError("private request body / credential"))
    monkeypatch.setattr(converter_module, "build_document_text_model", lambda: model)
    with pytest.raises(converter_module.DocumentConversionError) as caught:
        await converter_module.convert_doc_text_to_openapi("doc", "doc.md")
    assert "private" not in str(caught.value)


@pytest.mark.asyncio
async def test_timeout_is_504_and_pdf_vision_has_distinct_actionable_stage(api_endpoints, monkeypatch):
    converter = sys.modules["deeptutor.testlab_backend.services.api_doc_converter"]

    async def convert(text, filename):
        raise converter.DocumentModelTimeoutError()

    monkeypatch.setattr(converter, "convert_doc_text_to_openapi", convert)
    with pytest.raises(HTTPException) as caught:
        await api_endpoints._resolve_openapi_spec("document.md", b"# doc")
    assert caught.value.status_code == 504
    assert "300" in caught.value.detail
    assert "Request timed out" not in caught.value.detail

    parser = __import__("deeptutor.testlab_backend.utils.file_parser", fromlist=["*"])

    async def vision_timeout(*args, **kwargs):
        raise parser.DocumentVisionTimeoutError()

    monkeypatch.setattr(parser, "extract_text_from_upload", vision_timeout)
    with pytest.raises(HTTPException) as pdf:
        await api_endpoints._resolve_openapi_spec("document.pdf", b"pdf")
    assert pdf.value.status_code == 504
    assert "视觉识别" in pdf.value.detail


@pytest.mark.asyncio
async def test_preview_requires_editor_before_reading_or_converting(api_endpoints, monkeypatch):
    calls = []

    async def authorize(db, identifier, user_id, *, require_edit=True):
        calls.append(require_edit)
        raise HTTPException(status_code=404, detail="project unavailable")

    class NoReadFile:
        filename = "not-read.pdf"

        async def read(self):
            raise AssertionError("unauthorized request must not read the document")

    monkeypatch.setattr(api_endpoints, "_resolve_project_or_404", authorize)
    with pytest.raises(HTTPException):
        await api_endpoints.preview_api_doc_file("user", object(), "project", NoReadFile())
    assert calls == [True]


@pytest.mark.asyncio
async def test_pdf_page_timeout_uses_dedicated_model_and_does_not_fall_back_to_text(caplog, monkeypatch):
    parser = __import__("deeptutor.testlab_backend.utils.file_parser", fromlist=["*"])
    llms = types.ModuleType("deeptutor.testlab_backend.core.llms")
    llms.is_model_timeout = lambda exc: isinstance(exc, (asyncio.TimeoutError, TimeoutError))

    class Vision:
        def __init__(self):
            self.kwargs = None

        async def ainvoke(self, messages, **kwargs):
            self.kwargs = kwargs
            raise TimeoutError("private page content")

    vision = Vision()
    llms.get_document_image_model = lambda: vision
    monkeypatch.setitem(sys.modules, llms.__name__, llms)
    fitz = types.ModuleType("fitz")
    pix = types.SimpleNamespace(tobytes=lambda name: b"png")
    doc = types.SimpleNamespace(
        page_count=1, load_page=lambda index: types.SimpleNamespace(get_pixmap=lambda **kwargs: pix),
    )
    fitz.Matrix = lambda *args: None

    class Context:
        def __enter__(self):
            return doc

        def __exit__(self, *args):
            return None

    fitz.open = lambda **kwargs: Context()
    monkeypatch.setitem(sys.modules, "fitz", fitz)
    messages = types.ModuleType("langchain_core.messages")
    messages.HumanMessage = lambda **kwargs: kwargs
    monkeypatch.setitem(sys.modules, "langchain_core.messages", messages)
    private = "private page bytes must not be logged"
    with pytest.raises(parser.DocumentVisionTimeoutError), caplog.at_level(logging.ERROR):
        await parser.extract_text_from_upload("private.pdf", private.encode(), pdf_mode="vision")
    assert vision.kwargs == {"timeout": 180}
    assert private not in caplog.text
    assert "private.pdf" not in caplog.text


@pytest.mark.asyncio
async def test_import_rejects_unresolved_required_path_parameter(api_endpoints):
    spec = json.dumps({
        "openapi": "3.0.0", "info": {"title": "test", "version": "1"},
        "paths": {"/users/{id}": {"get": {"responses": {"200": {"description": "ok"}}}}},
    }).encode("utf-8")
    with pytest.raises(HTTPException) as caught:
        await api_endpoints._resolve_openapi_spec("users.json", spec, for_import=True)
    assert caught.value.status_code == 422
    assert "必填 path 参数" in caught.value.detail


@pytest.mark.asyncio
async def test_preview_retains_unresolved_path_parameter(api_endpoints):
    spec = json.dumps({
        "openapi": "3.0.0", "info": {"title": "test", "version": "1"},
        "paths": {"/users/{id}": {"get": {"responses": {"200": {"description": "ok"}}}}},
    }).encode("utf-8")
    result = await api_endpoints._resolve_openapi_spec("users.json", spec)
    assert "/users/{id}" in result["paths"]
