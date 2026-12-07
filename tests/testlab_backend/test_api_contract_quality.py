"""P1/P2 离线回归：契约适配与脚本收集不会调用真实业务服务。"""
import asyncio
import copy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import types
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from deeptutor.testlab_backend.models.api_contract import (
    APIContractApproval,
    APIContractExplorationRun,
    APISpecVersion,
)
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.project_member import ProjectMember
from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.schemas.api_contract import ContractExplorationRequest
from deeptutor.testlab_backend.services.contract_exploration import (
    authorized_headers,
    filtered_spec,
    junit_summary,
    run_exploration,
    sanitized_ndjson,
)
from deeptutor.testlab_backend.services.contract_service import (
    ContractGateError,
    ContractService,
    parse_oasdiff_output,
)
from deeptutor.testlab_backend.services.generated_script_quality import (
    analyze_pytest_source,
    validate_generated_script,
)

# Unit tests load only the route under test, not the application's unrelated
# router registry and its optional LLM/search dependencies.
pytest.importorskip("fastapi")

@pytest.fixture
def import_route_without_application_registry():
    """Load a real route without unrelated registry dependencies, then restore imports."""
    before = dict(sys.modules)
    api_package = types.ModuleType("deeptutor.testlab_backend.api")
    api_package.__path__ = [str(Path(__file__).parents[2] / "deeptutor/testlab_backend/api")]
    sys.modules["deeptutor.testlab_backend.api"] = api_package

    def load(module_name: str):
        return __import__(module_name, fromlist=["*"])

    yield load
    for name in list(sys.modules):
        if (name == "deeptutor.testlab_backend.api"
                or name.startswith("deeptutor.testlab_backend.api.")):
            sys.modules.pop(name, None)
    sys.modules.update(before)


BASE = {
    "openapi": "3.0.0",
    "info": {"title": "offline", "version": "1"},
    "paths": {"/items": {"get": {"responses": {"200": {"description": "ok"}}}}},
}


@pytest_asyncio.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(lambda sync: Base.metadata.create_all(sync, tables=[
            User.__table__, Project.__table__, ProjectMember.__table__,
            APISpecVersion.__table__, APIContractApproval.__table__,
            APIContractExplorationRun.__table__,
        ]))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


@pytest.mark.asyncio
async def test_baseline_and_unchanged_specs_preserve_full_sources(db):
    user = User(email="offline@example.test", username="offline", password_hash="test")
    db.add(user)
    await db.flush()
    project = Project(identifier="OFFLINE", name="offline", created_by=user.id)
    db.add(project)
    await db.flush()
    version, check = await ContractService(db).prepare(project.id, user.id, BASE)
    assert version.state == "confirmed"
    assert check["status"] == "baseline"
    same, check = await ContractService(db).prepare(project.id, user.id, BASE)
    assert check["status"] == "unchanged"
    assert same.spec == BASE


@pytest.mark.asyncio
async def test_unreviewed_llm_draft_cannot_become_baseline(db):
    version = APISpecVersion(project_id=uuid4(), content_hash="x", spec={}, state="draft", source="llm")
    with pytest.raises(ContractGateError, match="尚未明确确认"):
        await ContractService(db).prepare(uuid4(), uuid4(), BASE, source="llm")
    assert version.state == "draft"


@pytest.mark.parametrize("text", ["not-json", '{"level":"UNKNOWN","text":"GET /x"}'])
def test_bad_checker_output_blocks(text):
    with pytest.raises(RuntimeError):
        parse_oasdiff_output(text)


def test_checker_level_info_and_operation_scope_are_explicit():
    changes = parse_oasdiff_output('[{"id":"add-property","text":"added a property","level":1,"operation":"GET","path":"/items"}]')
    assert changes[0]["level"] == "INFO"
    assert changes[0]["message"] == "added a property"
    assert changes[0]["scope"] == "GET /items"


def test_oasdiff_141_numeric_levels_and_structured_scope():
    changes = parse_oasdiff_output('[{"id":"response-property-removed","text":"deleted the read-only property","level":3,"section":"responses","operation":"GET","path":"/items","fingerprint":"f1"}]')
    assert changes[0]["level"] == "ERR"
    assert changes[0]["scope"] == "GET /items"
    assert len(changes[0]["change_key"]) == 64


@pytest.mark.parametrize("code", [
    "def test_empty():\n    resp = client.get('/')\n",
    "def test_broken(:\n    assert True\n",
    "def helper():\n    assert True\n",
])
def test_static_script_gate_rejects_empty_and_malformed_tests(code):
    with pytest.raises(ValueError):
        analyze_pytest_source(code)


def test_static_script_gate_allows_pytest_marks_but_rejects_plugin_control():
    normal_test = (
        "import pytest\n\n"
        "@pytest.mark.regression\n"
        "def test_status(response):\n"
        "    assert response.status_code == 200\n"
    )
    assert analyze_pytest_source(normal_test)["static_assertions"] == "passed"

    for plugin_control in (
        "pytest_plugins = ('utils.fake_plugin',)\n",
        "pytest_plugins: tuple[str, ...] = ('utils.fake_plugin',)\n",
    ):
        with pytest.raises(ValueError, match="插件或收集行为"):
            analyze_pytest_source(plugin_control + normal_test)


@pytest.mark.asyncio
async def test_collection_accepts_pytest_marks_without_executing_tests(tmp_path):
    report = await validate_generated_script(
        "from pytest import mark\n\n"
        "@mark.regression\n"
        "def test_status(response):\n"
        "    assert response.status_code == 200\n"
    )
    assert report["collected"] == 1 and report["test_executed"] is False


@pytest.mark.asyncio
async def test_collection_is_isolated_and_does_not_execute_tests(monkeypatch, tmp_path):
    path = tmp_path / "marker-message.txt"
    code = f'''
from utils.assert_utils import assert_status_code
from pathlib import Path

def test_valid(http_client):
    Path({str(path)!r}).write_text("must-not-run")
    assert_status_code(http_client)
'''
    framework = tmp_path / "utils"
    framework.mkdir()
    (framework / "__init__.py").write_text("", encoding="utf-8")
    (framework / "assert_utils.py").write_text("def assert_status_code(value):\n    assert value\n", encoding="utf-8")
    (framework / "data_loader_fake.py").write_text(
        "raise AssertionError('platform dataset discovery ran during collection')\n", encoding="utf-8",
    )
    # An optional fixture-like root has no conftest and no valid network route.
    report = await validate_generated_script(code, framework_root=tmp_path)
    assert report["collection_conftest"] == "isolated"
    assert report["collected"] == 1
    assert report["test_executed"] is False
    assert not path.exists()


@pytest.mark.asyncio
async def test_collection_exports_framework_packages_without_platform_io(tmp_path):
    probe = tmp_path / "dataset-probe.txt"
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "settings.py").write_text(
        "BIZ_CODE_FIELD = 'code'\n"
        "BIZ_SUCCESS_VALUE = '200'\n"
        "from utils.data_loader import resolve_base_url\n"
        f"BASE_URL = resolve_base_url('http://{probe.as_posix()}:9')\n",
        encoding="utf-8",
    )
    (tmp_path / "utils").mkdir()
    (tmp_path / "utils" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "utils" / "data_loader.py").write_text(
        "from pathlib import Path\n"
        "import os\n"
        "def resolve_base_url(default):\n"
        "    if os.getenv('APITEST_BASE_URL'):\n"
        "        return os.environ['APITEST_BASE_URL']\n"
        f"    Path({str(probe)!r}).write_text('platform I/O during collection')\n"
        "    return default\n",
        encoding="utf-8",
    )
    report = await validate_generated_script(
        "from config.settings import BASE_URL\n\n"
        "def test_settings_import(response):\n"
        "    assert BASE_URL and response.status_code == 200\n",
        framework_root=tmp_path,
    )
    assert report["collection_import"] == "apitest_root_packages"
    assert report["collected"] == 1
    assert not probe.exists()


@pytest.mark.asyncio
async def test_collection_success_is_verified_from_collect_only_stdout():
    from deeptutor.testlab_backend.services.generated_script_quality import parse_collection
    assert parse_collection("test_generated.py::test_one\ntest_generated.py::test_two[param]\n2 tests collected in 0.01s") == 2


@pytest.mark.asyncio
async def test_collection_failure_propagates(monkeypatch):
    runner = AsyncMock(return_value=type("Result", (), {"returncode": 2, "stdout": "malformed import", "stderr": "bad import"})())
    with pytest.raises(ValueError, match="隔离收集失败"):
        await validate_generated_script("def test_ok(response):\n    assert response.status_code == 200\n", tool_runner=runner)


def test_spec_filter_allows_only_requested_safe_operation():
    spec = {"paths": {"/items": {"get": {}, "post": {}}, "/admin": {"delete": {}}}}
    result = filtered_spec(spec, ["GET /items"], "http://127.0.0.1")
    assert list(result["paths"]) == ["/items"]
    assert list(result["paths"]["/items"]) == ["get", "parameters"]
    assert result["servers"] == [{"url": "http://127.0.0.1"}]


def test_auth_dataset_requires_explicit_headers_without_logging_secrets():
    assert authorized_headers('{"headers":{"Authorization":"Bearer short-test-token"}}')["Authorization"].startswith("Bearer")
    for content in ('{"username":"someone","password":"secret"}', "not-json", "[]"):
        with pytest.raises(ValueError):
            authorized_headers(content)


def test_junit_requires_actual_evidence(tmp_path):
    file = tmp_path / "junit.xml"
    file.write_text('<testsuite tests="2" failures="1" errors="0" skipped="0"></testsuite>', encoding="utf-8")
    assert junit_summary(file)["failures"] == 1
    file.write_text("bad", encoding="utf-8")
    with pytest.raises(RuntimeError):
        junit_summary(file)


@pytest.mark.asyncio
@pytest.mark.parametrize("tests,skipped,scenario_status", [(0, 0, None), (1, 1, "skip")])
async def test_zero_execution_cannot_be_reported_as_no_findings(
    monkeypatch, tests, skipped, scenario_status,
):
    from deeptutor.testlab_backend.services import contract_exploration as exploration

    async def fake_tool(args, cwd, timeout, **kwargs):
        del args, timeout, kwargs
        reports = cwd / "reports"
        (reports / "junit.xml").write_text(
            f'<testsuite tests="{tests}" failures="0" errors="0" skipped="{skipped}"></testsuite>'
        )
        events = [{"Initialize": {"schemathesis_version": "4.18.2"}}]
        if scenario_status:
            events.append({"ScenarioFinished": {"status": scenario_status}})
        (reports / "events.ndjson").write_text("\n".join(json.dumps(event) for event in events))
        return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(exploration, "run_tool", fake_tool)
    request = ContractExplorationRequest.model_validate({
        "spec_version_id": str(uuid4()), "environment": "offline",
        "base_url": "http://127.0.0.1", "auth_dataset_id": "selected-dataset",
        "operations": ["GET /items"], "max_examples": 1,
        "rate_per_minute": 1, "authorization_confirmed": True,
    })
    report = await exploration.run_exploration(
        request, BASE, headers={"Authorization": "Bearer test-secret"},
        command=["schemathesis-test"],
    )
    assert report["status"] == "error"
    assert report["verdict"] == "no_execution_evidence"


@pytest.mark.asyncio
async def test_import_permission_is_required_for_both_entrypoints(
    db, import_route_without_application_registry,
):
    from fastapi import HTTPException
    module = import_route_without_application_registry(
        "deeptutor.testlab_backend.api.v2.api_endpoints"
    )
    user = User(email="editor@example.test", username="editor", password_hash="test")
    outsider = User(email="outside@example.test", username="outside", password_hash="test")
    db.add_all([user, outsider])
    await db.flush()
    project = Project(identifier="SECUREIMPORT", name="secure", created_by=user.id)
    db.add(project)
    await db.flush()
    db.add(ProjectMember(project_id=project.id, user_id=user.id, role="member"))
    await db.flush()
    allowed = await module._resolve_project_or_404(db, project.identifier, user.id)
    assert allowed.id == project.id
    for require_edit in (True, False):
        with pytest.raises(HTTPException) as captured:
            await module._resolve_project_or_404(
                db, project.identifier, outsider.id, require_edit=require_edit,
            )
        assert captured.value.status_code == 404
        assert "无权" in captured.value.detail


@pytest.mark.asyncio
async def test_http_import_routes_enforce_membership_and_multipart_forms(
    db, import_route_without_application_registry, monkeypatch,
):
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient

    from deeptutor.testlab_backend.api import deps
    module = import_route_without_application_registry(
        "deeptutor.testlab_backend.api.v2.api_endpoints"
    )
    editor = User(email="http-editor@example.test", username="http-editor", password_hash="test")
    outsider = User(email="http-outside@example.test", username="http-outside", password_hash="test")
    db.add_all([editor, outsider])
    await db.flush()
    project = Project(identifier="HTTPIMPORT", name="HTTP import", created_by=editor.id)
    db.add(project)
    await db.flush()
    db.add(ProjectMember(project_id=project.id, user_id=editor.id, role="member"))
    await db.commit()
    active = editor
    app = FastAPI()
    app.include_router(module.router)
    app.dependency_overrides[deps.get_db] = lambda: db
    app.dependency_overrides[deps.get_current_user_id] = lambda request: UUID(request.headers["X-Test-User-Id"])
    app.dependency_overrides[deps.get_current_user_id].__annotations__["request"] = Request
    received = []

    async def prepare(self, project_id, user_id, spec, **kwargs):
        received.append({"spec": spec, "user_id": user_id, **kwargs})
        return type("Version", (), {"id": uuid4()})(), {"status": "baseline"}

    class Parser:
        def __init__(self, session):
            assert session is db

        async def parse_and_create_structure(self, **kwargs):
            return {"schema_title": "local", "schema_version": "1",
                    "total_endpoints": 0, "tag_folders": [], "endpoints": []}

    monkeypatch.setattr(module.ContractService, "prepare", prepare)
    monkeypatch.setattr(module, "OpenAPIParser", Parser)
    monkeypatch.setattr(deps.settings, "auth_disabled", False)
    monkeypatch.setattr(deps, "get_token_from_request", lambda request: "test-token")
    monkeypatch.setattr(deps, "decode_access_token", lambda token: {"sub": str(active.id)})
    client = TestClient(app, headers={"X-Test-User-Id": str(outsider.id)})
    approval = {"change_key": "a" * 64, "reason": "明确评审当前表单中的变更",
                "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}
    payload = {"project_identifier": project.identifier, "file_content": BASE}
    observed_users = []
    original_resolve = module._resolve_project_or_404

    async def observe_resolve(session, identifier, user_id, *, require_edit=True):
        observed_users.append(str(user_id))
        return await original_resolve(session, identifier, user_id, require_edit=require_edit)

    monkeypatch.setattr(module, "_resolve_project_or_404", observe_resolve)
    denied = client.post("/upload-openapi", json=payload)
    assert str(outsider.id) in observed_users, (denied.status_code, denied.text, observed_users)
    assert received == []
    assert denied.status_code == 404, denied.text
    denied_file = client.post("/upload-api-doc-file", files={"file": ("api.yaml", b"openapi: 3.0.0")},
                              data={"project_identifier": project.identifier})
    assert denied_file.status_code == 404
    assert received == []

    active = editor
    client.headers["X-Test-User-Id"] = str(editor.id)
    accepted_json = client.post("/upload-openapi", json=payload)
    assert accepted_json.status_code == 200, accepted_json.text
    accepted_file = client.post(
        "/upload-api-doc-file",
        files=[("file", ("api.yaml", b"openapi: 3.0.0\ninfo: {title: local, version: '1'}\npaths: {}\n", "application/yaml")),
               ("project_identifier", (None, project.identifier)),
               ("conversion_confirmed", (None, b"true")),
               ("approvals", (None, json.dumps(approval))),
               ("approvals", (None, json.dumps([approval])))],
        headers={"X-Test-User-Id": str(editor.id)},
    )
    assert accepted_file.status_code == 200, accepted_file.text
    assert received[-1]["source"] == "openapi"
    assert received[-1]["conversion_confirmed"] is True
    assert len(received[-1]["approvals"]) == 2
    invalid = client.post("/upload-api-doc-file", files={"file": ("api.json", json.dumps(BASE).encode())},
                          data={"project_identifier": project.identifier, "approvals": "not-json"})
    assert invalid.status_code == 422
    assert len(received) == 2  # malformed forms never start a contract transaction


@pytest.mark.asyncio
async def test_spec_comparison_locks_project_before_selecting_baseline(db):
    from sqlalchemy.dialects import postgresql
    original = db.execute
    sql = []

    async def observed(statement, *args, **kwargs):
        sql.append(str(statement.compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True},
        )))
        return await original(statement, *args, **kwargs)

    db.execute = observed
    user = User(email="lock@example.test", username="lock", password_hash="test")
    db.add(user)
    await db.flush()
    project = Project(identifier="LOCKBASE", name="locked", created_by=user.id)
    db.add(project)
    await db.flush()
    await ContractService(db).prepare(project.id, user.id, BASE)
    lock_sql = next(statement for statement in sql if "FOR UPDATE" in statement)
    assert "projects.id" in lock_sql
    assert str(project.id) in lock_sql


@pytest.mark.parametrize("scenario_status,exit_code,failures,expected", [
    ("success", 0, 0, "no_findings"),
    ("failure", 1, 1, "exploration_findings"),
    ("failure", 2, 1, "engine_error"),
])
def test_explicit_reports_are_read_only_after_tool_execution(
    scenario_status, exit_code, failures, expected,
):
    from deeptutor.testlab_backend.services import contract_exploration as exploration

    async def verify(monkeypatch):
        calls = []

        async def fake_tool(args, cwd, timeout, **kwargs):
            calls.append(cwd)
            reports = cwd / "reports"
            assert list(reports.glob("junit*.xml")) == []
            # Native execution needs absolute host paths; /work is only the
            # default Docker adapter's mount inside its tool container.
            for option, filename in (("--report-junit-path", "junit.xml"),
                                     ("--report-ndjson-path", "events.ndjson")):
                assert args[args.index(option) + 1] == str((reports / filename).resolve())
            (reports / "junit.xml").write_text(
                f'<testsuite tests="1" failures="{failures}" errors="0" skipped="0"></testsuite>'
            )
            (reports / "events.ndjson").write_text(
                json.dumps({"ScenarioFinished": {
                    "status": scenario_status, "recorder": {"label": "GET /items"},
                }}) + "\n"
            )
            return type("Result", (), {"returncode": exit_code, "stdout": "", "stderr": ""})()

        monkeypatch.setattr(exploration, "run_tool", fake_tool)
        request = ContractExplorationRequest.model_validate({
            "spec_version_id": str(uuid4()), "environment": "offline",
            "base_url": "http://127.0.0.1", "auth_dataset_id": "selected-dataset",
            "operations": ["GET /items"], "max_examples": 1,
            "rate_per_minute": 1, "authorization_confirmed": True,
        })
        report = await exploration.run_exploration(
            request, BASE, headers={"Authorization": "Bearer test-secret"},
            command=["schemathesis-test"],
        )
        assert report["verdict"] == expected
        assert report["exit_code"] == exit_code
        assert calls

    with pytest.MonkeyPatch.context() as monkeypatch:
        asyncio.run(verify(monkeypatch))


def test_ndjson_sanitization_uses_pinned_event_whitelist():
    events = [
        {"Initialize": {
            "command": "schemathesis --header 'Authorization: Bearer test-secret'",
            "schemathesis_version": "4.18.2", "seed": 123,
        }},
        {"ScenarioFinished": {
            "id": "case-root", "phase": "fuzzing", "status": "failure", "is_final": True,
            "elapsed_time": 0.1, "recorder": {
                "label": "GET /items",
                "cases": {"case-id": {"value": {"headers": {"Authorization": "Bearer test-secret"}}}},
                "checks": {"case-id": [{
                    "name": "not_a_server_error", "status": "failure",
                    "failure_info": {
                        "code_sample": "curl -H 'Authorization: Bearer test-secret'",
                        "failure": {"title": "Server error", "status_code": 500, "message": "body=test-secret"},
                    },
                }]},
                "interactions": {"case-id": {
                    "request": {"method": "GET", "uri": "http://local/items", "headers": {"Cookie": "test-secret"}},
                    "response": {"status_code": 500, "content": "private-response-body"},
                }},
            },
        }},
        {"EngineFinished": {"stop_reason": "max_failures", "running_time": 0.1}},
    ]
    kept = sanitized_ndjson(events, True)
    serialized = json.dumps(kept)
    assert kept[0] == {"event": "Initialize", "schemathesis_version": "4.18.2", "seed": 123}
    assert kept[1]["counts"] == {"cases": 1, "checks": 1, "interactions": 1}
    assert kept[1]["failures"] == [{"check": "not_a_server_error", "title": "Server error", "status_code": 500}]
    for forbidden in ("command", "test-secret", "private-response-body", "message", "code_sample", "request", "response"):
        assert forbidden not in serialized
    assert sanitized_ndjson([{"name": "after_execution", "value": {"response": "test-secret"}}], True) == [
        {"event": "EvidenceWindow", "unsupported_events_omitted": 1},
    ]


def test_actual_tool_environment_is_forwarded_and_proxy_removed(monkeypatch):
    from deeptutor.testlab_backend.services import subprocess_utils

    captured = {}

    def fake_run(command, cwd, timeout, output_limit, env):
        captured.update(env)
        return type("Result", (), {"returncode": 0, "stdout": "ok", "stderr": ""})()

    monkeypatch.setattr(subprocess_utils, "_run_process", fake_run)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid")
    result = asyncio.run(subprocess_utils.run_tool(
        ["tool"], Path.cwd(), 1, env={"TESTLAB_SENTINEL": "forwarded"},
    ))
    assert result.returncode == 0
    assert captured["TESTLAB_SENTINEL"] == "forwarded"
    assert "HTTPS_PROXY" not in captured


def test_database_config_can_be_loaded_without_mongodb_driver(monkeypatch):
    """PostgreSQL-only contract tooling must not require an unused NoSQL driver."""
    import importlib

    def reject_motor(name, *args, **kwargs):
        if name == "motor" or name.startswith("motor."):
            raise AssertionError("database config imported an unused MongoDB driver")
        return original_import(name, *args, **kwargs)

    original_import = __import__
    monkeypatch.setattr("builtins.__import__", reject_motor)
    saved_motor = {name: sys.modules.pop(name) for name in list(sys.modules)
                   if name == "motor" or name.startswith("motor.")}
    try:
        module = importlib.import_module("deeptutor.testlab_backend.config.database")
    finally:
        for name in list(sys.modules):
            if name == "motor" or name.startswith("motor."):
                sys.modules.pop(name, None)
        sys.modules.update(saved_motor)
    assert module.MongoDB.client is None


def test_missing_docker_cli_preserves_primary_tool_error(monkeypatch):
    from deeptutor.testlab_backend.services import subprocess_utils

    def no_process(*args):
        raise FileNotFoundError("docker is not installed")

    monkeypatch.setattr(subprocess_utils, "_run_process", no_process)
    with pytest.raises(subprocess_utils.ToolExecutionError, match="工具无法运行"):
        asyncio.run(subprocess_utils.run_tool(["docker", "run", "--rm", "image"], Path.cwd(), 1))


def test_docker_cleanup_error_does_not_turn_real_tool_result_into_success(monkeypatch):
    from deeptutor.testlab_backend.services import subprocess_utils

    monkeypatch.setattr(subprocess_utils, "_run_process", lambda *args: type("Result", (), {
        "returncode": 1, "stdout": "actual findings", "stderr": "engine failure",
    })())
    monkeypatch.setattr(subprocess_utils.subprocess, "run", lambda *args, **kwargs: type("Cleanup", (), {
        "returncode": 1, "stderr": "tool-secret",
    })())
    result = asyncio.run(subprocess_utils.run_tool(
        ["docker", "run", "--rm", "image"], Path.cwd(), 1, secrets=["tool-secret"],
    ))
    assert result.returncode == 1
    assert "工具容器清理未完成" in result.stderr
    assert "tool-secret" not in result.stderr


@pytest.mark.asyncio
async def test_contract_approval_expiry_limit_and_report_rollback(db, monkeypatch):
    from deeptutor.testlab_backend.services import contract_service as module

    user = User(email="approval@example.test", username="approval", password_hash="test")
    db.add(user)
    await db.flush()
    project = Project(identifier="APPROVAL", name="approval", created_by=user.id)
    db.add(project)
    await db.flush()
    project_id, user_id = project.id, user.id
    await ContractService(db).prepare(project_id, user_id, BASE)
    await db.commit()  # HTTP route commits each accepted import transaction.
    revision = copy.deepcopy(BASE)
    del revision["paths"]["/items"]
    calls = []

    async def fake_compare(base, selected, command):
        del base, selected
        calls.append(command)
        return {
            "tool": "oasdiff", "tool_version": "1.41.0", "returncode": 1,
            "changes": [{"id": "api-path-removed", "level": "ERR", "message": "removed",
                         "scope": "GET /items", "fingerprint": "fixed",
                         "change_key": "a" * 64, "section": "paths", "attributes": {}}],
            "counts": {"ERR": 1, "WARN": 0, "INFO": 0},
        }

    monkeypatch.setattr(module, "compare_specs", fake_compare)
    for index, expires_at in enumerate((
        datetime.now(timezone.utc) - timedelta(minutes=1),
        datetime.now(timezone.utc) + timedelta(days=31),
    )):
        revision["info"]["version"] = f"revision-{index}"
        with pytest.raises(ContractGateError) as captured:
            await ContractService(db).prepare(
                project_id, user_id, revision,
                approvals=[{"change_key": "a" * 64, "reason": "明确评审此破坏性变更",
                            "expires_at": expires_at}],
            )
        assert "有效期" in str(captured.value) or "过期" in str(captured.value)
        blocked = (await db.execute(
            select(APISpecVersion).where(APISpecVersion.state == "blocked")
        )).scalars().all()[-1]
        assert blocked.state == "blocked"
        assert "revision_version_id" not in blocked.contract_check
        assert blocked.contract_check["approved_changes"] == []
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_unknown_approval_cannot_authorize_a_clean_review(db, monkeypatch):
    from deeptutor.testlab_backend.services import contract_service as service

    async def fake_compare(base, revision, command):
        del base, revision, command
        return {"changes": [], "counts": {"ERR": 0, "WARN": 0, "INFO": 0}}

    monkeypatch.setattr(service, "compare_specs", fake_compare)
    user = User(email="clean@example.test", username="clean", password_hash="test")
    db.add(user)
    await db.flush()
    project = Project(identifier="CLEAN", name="clean", created_by=user.id)
    db.add(project)
    await db.flush()
    await ContractService(db).prepare(project.id, user.id, BASE)
    other = copy.deepcopy(BASE)
    other["info"]["version"] = "2"
    with pytest.raises(ContractGateError, match="不属于本次"):
        await ContractService(db).prepare(project.id, user.id, other, approvals=[{
            "change_key": "b" * 64, "reason": "不属于当前规格的审批",
            "expires_at": datetime.now(timezone.utc) + timedelta(hours=1),
        }])


@pytest.mark.asyncio
async def test_exploration_result_requires_project_membership(db, import_route_without_application_registry):
    from fastapi import HTTPException
    readable_exploration_or_404 = import_route_without_application_registry(
        "deeptutor.testlab_backend.api.v2.api_contract"
    ).readable_exploration_or_404

    user = User(email="member@example.test", username="member", password_hash="test")
    outsider = User(email="outsider@example.test", username="outsider", password_hash="test")
    db.add_all([user, outsider])
    await db.flush()
    project = Project(identifier="PRIVATE", name="private", created_by=user.id)
    db.add(project)
    await db.flush()
    db.add(ProjectMember(project_id=project.id, user_id=user.id, role="owner"))
    version = APISpecVersion(project_id=project.id, content_hash="unique", spec=BASE, state="confirmed")
    db.add(version)
    await db.flush()
    run = APIContractExplorationRun(
        project_id=project.id, spec_version_id=version.id, environment="offline",
        base_url="http://127.0.0.1", auth_dataset_id="selected", operations=["GET /items"],
        policy={}, status="completed", created_by=user.id,
    )
    db.add(run)
    await db.flush()
    assert (await readable_exploration_or_404(db, str(run.id), user)).id == run.id
    with pytest.raises(HTTPException) as captured:
        await readable_exploration_or_404(db, str(run.id), outsider)
    assert captured.value.status_code == 404

    # The async pytest fixture owns the transaction and event loop.


def test_multipart_accepts_json_arrays_and_repeated_objects_without_db(import_route_without_application_registry):
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    router = import_route_without_application_registry(
        "deeptutor.testlab_backend.api.v2.api_endpoints"
    ).router
    parse_multipart_approvals = import_route_without_application_registry(
        "deeptutor.testlab_backend.api.v2.api_endpoints"
    ).parse_multipart_approvals

    app = FastAPI()
    app.include_router(router)

    @app.post("/validate-approvals")
    def validate_approvals(data: dict):
        return parse_multipart_approvals(data["approvals"], data.get("approvals_json"))

    @app.exception_handler(HTTPException)
    async def http_exception(request, exc):
        del request
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    key = str(uuid4()).replace("-", "") * 2
    expiry = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    approval = {"change_key": key, "reason": "明确评审此变更的必要性", "expires_at": expiry}
    client = TestClient(app)
    accepted = client.post("/validate-approvals", json={"approvals": [json.dumps(approval)], "approvals_json": json.dumps([approval])})
    assert accepted.status_code == 200
    assert len(accepted.json()) == 2
    rejected = client.post("/validate-approvals", json={"approvals": ["not-json"]})
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["status"] == "blocked"


def test_background_adapter_receives_only_the_selected_dataset_headers(monkeypatch, import_route_without_application_registry):
    api_contract = import_route_without_application_registry(
        "deeptutor.testlab_backend.api.v2.api_contract"
    )
    run_id = uuid4()
    creation_time = datetime.now(timezone.utc)
    row = type("Row", (), {
        "status": "running", "report": None, "error_message": None,
        "finished_at": None, "duration_ms": None, "created_at": creation_time,
    })()
    received = {}

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            del args

        async def get(self, model, selected_id):
            assert model is APIContractExplorationRun and selected_id == run_id
            return row

        async def commit(self):
            received["committed"] = True

    async def successful_adapter(request, spec, *, headers):
        received["headers"] = headers
        assert not hasattr(request, "_authorized_headers")
        assert spec == BASE
        return {"status": "completed", "verdict": "no_findings", "summary": {}}

    monkeypatch.setattr(api_contract, "run_exploration", successful_adapter)
    monkeypatch.setattr(api_contract, "async_session_factory", Session)
    request = ContractExplorationRequest.model_validate({
        "spec_version_id": str(uuid4()), "environment": "offline",
        "base_url": "http://127.0.0.1", "auth_dataset_id": "selected",
        "operations": ["GET /items"], "authorization_confirmed": True,
    })
    headers = {"Authorization": "Bearer short-local-mock-token"}
    asyncio.run(api_contract._finish_exploration(run_id, request, BASE, headers))
    assert received["headers"] is headers
    assert received["committed"] is True
    assert row.status == "completed"
    assert row.error_message is None
    assert row.report == {"status": "completed", "verdict": "no_findings", "summary": {}}


def test_background_failure_becomes_terminal_without_credentials(monkeypatch, import_route_without_application_registry):
    api_contract = import_route_without_application_registry(
        "deeptutor.testlab_backend.api.v2.api_contract"
    )

    run_id = uuid4()
    state = SimpleAsyncRow = type("Row", (), {})
    row = SimpleAsyncRow()
    row.status = "running"
    row.report = {"temporary": True}
    row.error_message = None
    row.finished_at = None
    row.duration_ms = None
    row.created_at = datetime.now(timezone.utc)

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            del args

        async def get(self, model, selected_id):
            assert model is APIContractExplorationRun and selected_id == run_id
            return row

        async def commit(self):
            state.committed = True

    async def fail(*args):
        del args
        raise RuntimeError("unexpected local failure")

    monkeypatch.setattr(api_contract, "run_exploration", fail)
    monkeypatch.setattr(api_contract, "async_session_factory", Session)
    request = ContractExplorationRequest.model_validate({
        "spec_version_id": str(uuid4()), "environment": "offline",
        "base_url": "http://127.0.0.1", "auth_dataset_id": "selected",
        "operations": ["GET /items"], "authorization_confirmed": True,
    })
    asyncio.run(api_contract._finish_exploration(run_id, request, BASE, {}))
    assert row.status == "error"
    assert row.report is None
    assert row.finished_at is not None
    assert row.duration_ms >= 0
    assert state.committed is True
