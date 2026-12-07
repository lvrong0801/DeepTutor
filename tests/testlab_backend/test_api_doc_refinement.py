"""定向补充的离线验证；任何用例都不创建真实模型连接。"""

import json
import sys
import types

import pytest

from deeptutor.testlab_backend.services import api_doc_refinement as refinement


@pytest.fixture
def converter_module():
    before = dict(sys.modules)
    llms = types.ModuleType("deeptutor.testlab_backend.core.llms")
    llms.get_backup_text_model = lambda: None
    llms.build_document_text_model = lambda: None
    llms.is_model_timeout = lambda exc: isinstance(exc, TimeoutError)
    sys.modules[llms.__name__] = llms
    module = __import__("deeptutor.testlab_backend.services.api_doc_converter", fromlist=["*"])
    yield module
    sys.modules.clear()
    sys.modules.update(before)


class OfflineModel:
    def __init__(self, answer=None):
        self.answers = list(answer) if isinstance(answer, list) else [answer]
        self.calls = []
        self.bound_timeouts = []

    def bind(self, **kwargs):
        self.bound_timeouts.append(kwargs["timeout"])
        self.timeout = kwargs["timeout"]
        return self

    async def ainvoke(self, messages):
        self.calls.append(messages)
        answer = self.answers.pop(0) if self.answers else {"parameters": []}
        if isinstance(answer, Exception):
            raise answer
        from types import SimpleNamespace
        return SimpleNamespace(content=json.dumps(answer))


def spec_with(path, operation):
    return {"openapi": "3.0.0", "info": {"title": "offline", "version": "1"},
            "paths": {path: {"get": operation}}}


def operation(response=True):
    value = {"responses": {"200": {"description": "ok"}}}
    if response:
        value["responses"]["200"]["content"] = {
            "application/json": {"schema": {"type": "object", "properties": {"id": {"type": "integer"}}}}
        }
    return value


def test_legal_empty_get_is_information_not_defect(converter_module):
    row = converter_module.analyze_openapi_coverage(spec_with("/health", operation()))["rows"][0]
    assert row["severity"] == "info"
    assert row["issues"][0]["code"] == "missing_parameters"
    assert row["issues"][0]["severity"] == "info"


def test_required_path_parameter_is_a_review_issue(converter_module):
    row = converter_module.analyze_openapi_coverage(spec_with("/users/{id}", operation()))["rows"][0]
    code = next(item for item in row["issues"] if item["code"] == "required_path_parameter")
    assert row["severity"] == "review"
    assert code["field"] == "parameters"


def test_missing_types_do_not_become_string(converter_module):
    value = operation()
    value["requestBody"] = {"content": {"application/json": {"schema": {
        "type": "object", "properties": {"note": {"description": "只有说明，无类型"}}
    }}}}
    row = converter_module.analyze_openapi_coverage(spec_with("/notes", value))["rows"][0]
    assert row["severity"] == "info"
    assert any(item["code"] == "missing_field_types" for item in row["issues"])
    assert "string" not in json.dumps(value, ensure_ascii=False)


def test_exact_path_match_does_not_borrow_descendant_documents():
    sources = refinement.find_operation_sources(
        "GET /api/token/employee\nGET /api/token/\nGET /api/token/search",
        "/api/token/", "get",
    )
    assert len(sources) == 1 and sources[0]["locator"] == "matched_api_path"


def test_explicit_shared_section_is_the_only_general_evidence():
    doc = "# 普通接口\nGET /health\n\n# 统一认证\nAuthorization 必须携带\n\n# 目标接口\nGET /users/{id}\nid 必填 integer"
    sources = refinement.find_operation_sources(doc, "/users/{id}", "get")
    assert [source["locator"] for source in sources] == ["matched_api_path", "explicit_shared_section"]
    assert all("excerpt" not in source and len(source["excerpt_hash"]) == 16 for source in sources)
    assert sources[0]["line_end"] > sources[0]["line_start"]



@pytest.mark.asyncio
async def test_missing_path_source_keeps_original_without_calling_model(converter_module):
    model = OfflineModel()
    result = await refinement.refine_openapi_information(
        spec_with("/users/{id}", operation(response=False)), "# others GET /health", model,
    )
    assert model.calls == []
    meta = result["x-testlab-refinements"][0]
    assert meta["status"] == "no_source"
    assert "未定位" in meta["error"]
    assert "paths" in result and result["paths"]["/users/{id}"]["get"]["responses"]


@pytest.mark.asyncio
async def test_supplement_only_targets_missing_operation_and_preserves_identity(converter_module, monkeypatch):
    model = OfflineModel({"parameters": [
        {"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}},
    ]})
    document = "GET /users/{id}\n参数表 id integer 必填，返回已有结构"
    original = spec_with("/users/{id}", operation())

    async def no_asyncio_wait_for(coro, timeout):
        return await coro

    monkeypatch.setattr(refinement.asyncio, "wait_for", no_asyncio_wait_for)
    result = await refinement.refine_openapi_information(original, document, model)
    assert len(model.calls) == 1
    assert model.timeout == 180
    assert result["paths"]["/users/{id}"]["get"]["parameters"][0] == {
        "name": "id", "in": "path", "required": True, "schema": {"type": "integer"},
    }
    assert result["paths"]["/users/{id}"]["get"]["responses"] == original["paths"]["/users/{id}"]["get"]["responses"]
    assert list(result["paths"]) == list(original["paths"])


def test_merge_adds_missing_but_preserves_existing_values():
    existing = {
        "summary": "不可覆盖",
        "parameters": [{"name": "id", "in": "path", "required": False, "schema": {"type": "string"}}],
        "requestBody": {"description": "已有", "content": {"application/json": {"schema": {
            "type": "object", "properties": {"id": {"type": "string"}},
        }}}},
    }
    patch = {
        "parameters": [
            {"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}},
            {"name": "limit", "in": "query", "required": False, "schema": {"type": "integer"}},
        ],
        "requestBody": {"content": {"application/json": {"schema": {
            "properties": {"id": {"type": "integer", "description": "原文说明"}},
        }}}},
    }
    result, changes = refinement.merge_missing_operation_parts(
        existing, patch, {"parameters", "requestBody"},
    )
    assert result["summary"] == "不可覆盖"
    assert len(result["parameters"]) == 2
    assert result["parameters"][0]["required"] is True
    assert result["parameters"][0]["schema"]["type"] == "string"
    assert result["requestBody"]["content"]["application/json"]["schema"]["properties"]["id"]["type"] == "string"
    assert result["requestBody"]["content"]["application/json"]["schema"]["properties"]["id"]["description"] == "原文说明"
    assert set(changes) == {"parameters", "requestBody"}


def test_identity_and_unknown_top_level_patch_are_rejected():
    with pytest.raises(ValueError):
        refinement.merge_missing_operation_parts(
            {"parameters": []}, {"parameters": [], "security": []}, {"parameters"},
        )


@pytest.mark.asyncio
async def test_bad_model_and_invalid_json_keep_original_and_expose_safe_failure(converter_module):
    model = OfflineModel(TimeoutError("private data must not be returned"))
    result = await refinement.refine_openapi_information(
        spec_with("/users/{id}", operation(response=False)),
        "GET /users/{id}\nprivate-data", model,
    )
    entry = result["x-testlab-refinements"][0]
    assert entry["status"] == "failed"
    assert entry["error"] == "TimeoutError"
    assert "private-data" not in entry["error"]
    assert "private data" not in json.dumps(entry)


@pytest.mark.asyncio
async def test_empty_patch_is_not_reported_as_completion(converter_module):
    model = OfflineModel({"parameters": []})
    result = await refinement.refine_openapi_information(
        spec_with("/users/{id}", operation()), "GET /users/{id}", model,
    )
    assert result["x-testlab-refinements"][0]["status"] == "no_change"


def test_import_guard_rejects_only_unresolved_required_path_parameters():
    value = spec_with("/users/{id}/{team}", {"parameters": [
        {"name": "id", "in": "path", "required": True}
    ]})
    assert refinement.required_path_parameters_missing(value) == ["GET /users/{id}/{team}: team"]


@pytest.mark.asyncio
async def test_actual_converter_connects_initial_conversion_to_bounded_supplement(converter_module, monkeypatch):
    first = spec_with("/users/{id}", operation())
    model = OfflineModel([first, {
        "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
    }])
    monkeypatch.setattr(converter_module, "_get_model", lambda: model)
    original = json.dumps(first, ensure_ascii=False)

    result = await converter_module.convert_doc_text_to_openapi(
        "GET /users/{id}\nid 全文必填 integer", "input.md",
    )
    assert len(model.calls) == 2
    assert model.bound_timeouts == [300, 180]
    assert refinement.required_path_parameters_missing(result) == []
    assert result["paths"]["/users/{id}"]["get"]["responses"] == first["paths"]["/users/{id}"]["get"]["responses"]
    assert result["x-testlab-refinements"][0]["status"] == "completed"
    assert list(result["paths"]) == list(first["paths"])


def test_json_schema_required_array_is_distinct_from_parameter_required():
    result, _ = refinement.merge_missing_operation_parts({}, {"requestBody": {
        "content": {"application/json": {"schema": {"type": "object", "required": ["id"]}}},
    }}, {"requestBody"})
    assert result["requestBody"]["content"]["application/json"]["schema"]["required"] == ["id"]


def test_change_projection_omits_examples_and_descriptions():
    result = refinement._structural_projection({
        "type": "object", "description": "私有说明",
        "example": {"credential": "private-example-value"},
        "properties": {"token": {"type": "string"}},
    })
    assert result == {"type": "object", "properties": {"token": {"type": "string"}}}
    assert "private-example-value" not in json.dumps(result)
