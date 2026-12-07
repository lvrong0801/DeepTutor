"""Real FastAPI lifecycle on disposable SQLite; only a recording CLI is executed."""
from __future__ import annotations

from dataclasses import dataclass
from unittest.mock import patch
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import UUID, uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
import httpx
import pytest
import pytest_asyncio
from sqlalchemy import JSON, Uuid as GenericUuid, event, select
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import StaticPool
from sqlalchemy.dialects import sqlite

import yaml
from deeptutor.testlab_backend.api import deps
from deeptutor.testlab_backend.api.v2 import pentest_shannon
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.pentest import Pentest, PentestReport, PentestVulnerability
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.project_member import ProjectMember
from deeptutor.testlab_backend.models.folder import Folder  # noqa: F401
from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.services.shannon_delivery import ShannonEngine
from deeptutor.testlab_backend.services.shannon_runtime import ShannonRuntime
from deeptutor.engines.shannon.runner import read_exported_snapshot

# Import all production mappings before copying only their schema to a test base.
import deeptutor.testlab_backend.models  # noqa: F401


# SQLAlchemy 2.1's native-for-emulated PostgreSQL types bypass the old
# subclass-specific dispatch. Adapt them at the disposable SQLite dialect only;
# neither production mappings nor its PostgreSQL dialect are mutated.


def _sqlite_type(column):
    if isinstance(column.type, JSONB):
        return JSON()
    if isinstance(column.type, UUID):
        return GenericUuid(as_uuid=True)
    return column.type


class TestBase(DeclarativeBase):
    pass



_TEST_TABLES = ("users", "projects", "project_members", "folders", "pentests",
                "pentest_reports", "pentest_vulnerabilities")
for _name in _TEST_TABLES:
    # Copy production columns first, then adapt just the disposable copy. The
    # production metadata and ORM columns always remain PostgreSQL JSONB/UUID.
    copied = Base.metadata.tables[_name].tometadata(TestBase.metadata, name=_name)
    for column in copied.columns:
        column.type = _sqlite_type(column)


@dataclass
class Lifecycle:
    app: FastAPI
    client: httpx.AsyncClient
    db: AsyncSession
    owner: User
    outsider: User
    project: Project
    repository: Path
    root: Path
    active: dict
    project_identifier: str


_STUB = r'''
import json, os, pathlib, sys, yaml
args = sys.argv[1:]
log = None
if args[:1] == ["--request-log"]:
    log = args[1]
    args = args[2:]
control_path = pathlib.Path(log).with_suffix(".control.json")
control = json.loads(control_path.read_text()) if control_path.exists() else {}
record = open(log if log else os.devnull, "a" if log else "w", encoding="utf-8")
with record as handle:
    handle.write(json.dumps({"args": args, "env": {name: os.environ.get(name) for name in (
        "SHANNON_AI_API_KEY", "SHANNON_AI_MODEL", "TESTLAB_DB_URL", "HTTP_PROXY")}}, ensure_ascii=True) + "\n")
if args[0] == "start":
    workspace = args[args.index("-w") + 1]
    config = pathlib.Path(args[args.index("-c") + 1])
    root = pathlib.Path.cwd() / "workspaces" / workspace
    (root / ".shannon" / "deliverables").mkdir(parents=True)
    document = yaml.safe_load(config.read_text(encoding="utf-8"))
    (root / "observed-config.json").write_text(json.dumps(document), encoding="utf-8")
    if control.get("report", True):
        (root / "Security-Assessment-Report.md").write_text("# Offline fixture\n", encoding="utf-8")
        (root / "report.sarif").write_text(json.dumps({"version": "2.1.0", "runs": [{
            "tool": {"driver": {"name": "Shannon"}},
            "results": [{"ruleId": "shannon/injection", "level": "error",
                "message": {"text": "Offline source-located SQL injection"},
                "locations": [{"physicalLocation": {"artifactLocation": {"uri": "app.py"},
                    "region": {"startLine": 1}}}],
                "properties": {"severity": "Critical", "endpoint": "http://localhost/?q=1"}}],
        }]}), encoding="utf-8")
    (root / ".shannon" / "session.json").write_text(json.dumps({"fixture": True}), encoding="utf-8")
elif args[0] == "status":
    status = {"workspace": args[1], "workflowId": "offline-workflow",
        "status": control.get("status", "completed"),
        "temporalStatus": "COMPLETED",     "elapsedMs": 1, "startedAt": "2026-12-04T00:00:00Z",
        "endedAt": "2026-12-04T00:00:01Z", "failureMessage": control.get("failure"),
        "partialReasons": [], "phases": []}
    print(json.dumps(status))
elif args[0] == "stop":
    pass
else:
    raise SystemExit(2)
'''


@pytest_asyncio.fixture
async def lifecycle(tmp_path, monkeypatch):
    # PostgreSQL JSONB is already adapted natively by this SQLAlchemy version.
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    # Adapt native PG values for this one real ORM engine. Adapter construction
    # later has already bound aiosqlite's dialect subclass, so change its class.
    dialect_class = engine.dialect.__class__
    original_type_descriptor = dialect_class.type_descriptor
    def sqlite_type_descriptor(self, typeobj):
        if isinstance(typeobj, PGUUID):
            return GenericUuid(as_uuid=typeobj.as_uuid)
        return original_type_descriptor(self, typeobj)
    monkeypatch.setattr(dialect_class, "type_descriptor", sqlite_type_descriptor)
    active = {"user_id": None}
    @event.listens_for(engine.sync_engine, "connect")
    def allow_concurrent_sqlite_connections(connection, _):
        connection.execute("PRAGMA busy_timeout=5000")
        # Identifier generation is explicitly adapted below; no unsupported PG
        # advisory-lock or regexp syntax is accepted as incidental evidence.
    from deeptutor.testlab_backend.repositories.base import BaseRepository
    async def sqlite_lock(repository, key):
        # This isolated test intentionally does not emulate PG advisory-lock
        # concurrency. Production locking is neither replaced nor exercised here.
        assert repository.session.bind.dialect.name == "sqlite", key
    monkeypatch.setattr(BaseRepository, "_acquire_xact_lock", sqlite_lock)
    from deeptutor.testlab_backend.repositories.pentest_repo import PentestRepository, PentestReportRepository
    async def pentest_identifier(repository, project_id):
        rows = (await repository.session.execute(select(Pentest.identifier).where(
            Pentest.project_id == project_id))).scalars().all()
        numbers = [int(value[3:]) for value in rows if value.startswith("PT-") and value[3:].isdigit()]
        return f"PT-{max(numbers, default=1000) + 1}"
    async def report_identifier(repository, project_id):
        rows = (await repository.session.execute(select(PentestReport.identifier).where(
            PentestReport.project_id == project_id))).scalars().all()
        numbers = [int(value[3:]) for value in rows if value.startswith("PR-") and value[3:].isdigit()]
        return f"PR-{max(numbers, default=1000) + 1}"
    monkeypatch.setattr(PentestRepository, "get_next_identifier", pentest_identifier)
    monkeypatch.setattr(PentestReportRepository, "get_next_identifier", report_identifier)

    async with engine.begin() as connection:
        await connection.run_sync(TestBase.metadata.create_all)
    sessions = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    repository = tmp_path / "registered" / "target-source"
    repository.mkdir(parents=True)
    (repository / "app.py").write_text("query(database, user_input)\n", encoding="utf-8")
    git_env = {**os.environ, "GIT_AUTHOR_NAME": "offline", "GIT_AUTHOR_EMAIL": "offline@localhost",
               "GIT_COMMITTER_NAME": "offline", "GIT_COMMITTER_EMAIL": "offline@localhost"}
    subprocess.run(["git", "init", "--quiet"], cwd=repository, check=True)
    subprocess.run(["git", "add", "app.py"], cwd=repository, check=True, env=git_env)
    subprocess.run(["git", "commit", "--quiet", "-m", "fixture"], cwd=repository, check=True, env=git_env)
    stub = tmp_path / "recording_cli.py"
    stub.write_text(_STUB, encoding="utf-8")
    monkeypatch.setenv("TESTLAB_SHANNON_SOURCE_ROOTS", json.dumps([str(repository)]))
    monkeypatch.setenv("TESTLAB_SHANNON_CLI_COMMAND", json.dumps([
        sys.executable, str(stub), "--request-log", str(tmp_path / "cli-requests.jsonl")]))
    # Recording CLI's explicit local control file selects negative fixtures;
    # production start/status allowlists remain unchanged.
    monkeypatch.setenv("TESTLAB_DB_URL", "postgresql://must-not-leak")
    monkeypatch.setenv("HTTP_PROXY", "http://must-not-leak")

    async with sessions() as db:
        owner = User(id=uuid4(), email="owner@local.test", username="owner",
                     password_hash="fixture", role="user")
        outsider = User(id=uuid4(), email="other@local.test", username="other",
                        password_hash="fixture", role="user")
        project = Project(id=uuid4(), identifier="PR-SHANNON-OFFLINE", name="Offline",
                          created_by=owner.id, owner_id=owner.id)
        db.add_all([owner, outsider, project,
                    ProjectMember(project_id=project.id, user_id=owner.id, role="owner")])
        await db.commit()
        active["user_id"] = owner.id
        active["outsider_id"] = outsider.id
        # shannon_secrets resolves owner_secrets_dir through its imported function.
        import deeptutor.testlab_backend.services.shannon_secrets as secrets
        monkeypatch.setattr(secrets, "owner_secrets_dir",
            lambda owner_id: tmp_path / "secrets" / owner_id)
        app = FastAPI()
        app.include_router(pentest_shannon.router)
        async def scoped_engine(request: Request):
            request.state.shannon_engine = await test_engine()
            return request.state.shannon_engine
        app.dependency_overrides[pentest_shannon._engine] = scoped_engine

        @app.middleware("http")
        async def request_id_header(request: Request, call_next):
            response = await call_next(request)
            response.headers["X-Request-ID"] = "offline-shannon-request"
            return response
        async def test_db():
            # Same top-level transaction semantics as the real API dependency.
            # Only its session factory and database are replaced.
            try:
                yield db
                await db.commit()
            except Exception:
                await db.rollback()
                raise
        async def test_user():
            # Resolve the current principal through the disposable DB, including
            # reconciliation tests that explicitly expire all ORM attributes.
            return await db.get(User, active["user_id"])
        async def test_engine():
            return ShannonEngine(db, workspace_root=tmp_path / "workspaces",
                                 import_root=tmp_path / "imports")
        app.dependency_overrides[deps.get_db] = test_db
        app.dependency_overrides[deps.get_current_user] = test_user
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://offline") as client:
            yield Lifecycle(app, client, db, owner, outsider, project, repository, tmp_path, active,
                            "PR-SHANNON-OFFLINE")
    await engine.dispose()


def _payload(life: Lifecycle):
    return {"target_url": "http://localhost/", "source_ref": str(life.repository),
        "git_ref": "HEAD", "name": "Offline Shannon", "description": "No target is contacted",
        "auth": {"username": "offline-user", "login_url": "http://localhost/",
            "login_flow": ["Type $username", "Type $password", "Type $totp"],
            "success_path": "/dashboard", "explicit": True},
        "authorization_confirmed": True, "explicit_local_authorization": True,
        "agentic_sast": True, "environment_label": "disposable-local"}


def _url(life: Lifecycle, task_id: str = "", suffix: str = ""):
    return f"/projects/{life.project_identifier}/shannon{('/' + task_id) if task_id else ''}{suffix}"


@pytest.mark.asyncio
async def test_route_error_boundary_preserves_auth_and_domain_responses(lifecycle, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from deeptutor.testlab_backend.services.shannon_contract import ShannonError

    engine = SimpleNamespace(
        project=AsyncMock(return_value=lifecycle.project),
        authorize=AsyncMock(side_effect=[
            PermissionError("fixture denied"),
            ShannonError("fixture invalid input"),
        ]),
    )
    lifecycle.app.dependency_overrides[pentest_shannon._engine] = lambda: engine
    denied = await lifecycle.client.get(_url(lifecycle))
    assert denied.status_code == 403, denied.text
    invalid = await lifecycle.client.get(_url(lifecycle))
    assert invalid.status_code == 422, invalid.text
    assert invalid.json()["detail"] == {
        "code": "shannon_invalid_input", "message": "fixture invalid input",
    }


def _generation(response):
    data = response.json()["data"]
    return {"X-DT-Generation": str(data["input_revision"] if "input_revision" in data else data["task"]["input_revision"])}


async def _prepare(life: Lifecycle):
    response = await life.client.post(_url(life), json=_payload(life))
    assert response.status_code == 201, response.text
    task = response.json()["data"]
    secret_values = {"$password": "fixture-form-password-not-production", "$totp": "fixture-totp"}
    bound = await life.client.post(_url(life, task["id"], "/credentials"), json={"fields": secret_values},
                                   headers=_generation(response))
    assert bound.status_code == 200, bound.text
    secret_values["api_key"] = "fixture-provider-key-not-production"
    model = {"provider": {"provider_id": "offline-provider", "base_url": "http://model.invalid/v1",
        "model_id": "offline-model", "context_window": 8192, "max_tokens": 1024},
        "api_key": secret_values["api_key"]}
    bound = await life.client.post(_url(life, task["id"], "/model"), json=model,
                                   headers=_generation(bound))
    assert bound.status_code == 200, bound.text
    prepared = await life.client.post(_url(life, task["id"], "/prepare"),
        headers={**_generation(bound), "X-DT-Operator-Request": "confirmed"})
    assert prepared.status_code == 200, prepared.text
    return task, prepared


@pytest.mark.asyncio
async def test_http_lifecycle_executes_cli_recovers_and_preserves_existing_sql(lifecycle, monkeypatch):
    monkeypatch.setenv("TESTLAB_SHANNON_SIDECAR_ENABLED", "true")
    task, prepared = await _prepare(lifecycle)
    task_id = task["id"]
    assert prepared.json()["data"]["phase"] == "ready"
    assert "path" not in prepared.json()["data"]["source"]
    private = lifecycle.root / "workspaces" / task_id.replace("-", "") / "private"
    document = yaml.safe_load((private / "config.yaml").read_text())
    assert document["authentication"]["login_flow"][0] == "Type offline-user"
    assert document["exploit"] == "true"
    unrelated = PentestVulnerability(project_id=lifecycle.project.id, pentest_id=UUID(task_id),
        vuln_id="SH-LEGACY-MANUAL", title="Manual finding", severity="Low", status="open")
    assert unrelated.id is None
    lifecycle.db.add(unrelated)
    await lifecycle.db.commit()
    unrelated_id = unrelated.id

    no_confirmation = await lifecycle.client.post(_url(lifecycle, task_id, "/run"), headers=_generation(prepared))
    assert no_confirmation.status_code == 428
    assert not (lifecycle.root / "cli-requests.jsonl").exists()
    response = await lifecycle.client.post(_url(lifecycle, task_id, "/run"),
        headers={**_generation(prepared), "X-DT-Operator-Request": "confirmed"})
    assert response.status_code == 200, response.text
    result = response.json()["data"]
    assert result["status"] == "completed", result.get("failure")
    assert result["phase"] == "ready-for-review"
    assert result["total_vulnerabilities"] == 1
    assert result["review"]["independent_poc_replay"] == "not_performed"
    assert not list(private.glob("config.yaml")) and not list(private.glob("models.json"))
    calls = [json.loads(line) for line in (lifecycle.root / "cli-requests.jsonl").read_text().splitlines()]
    assert [call["args"][0] for call in calls] == ["start", "status"]
    assert all(call["env"]["TESTLAB_DB_URL"] is None and call["env"]["HTTP_PROXY"] is None for call in calls)
    assert calls[1]["env"]["SHANNON_AI_API_KEY"] is None
    assert calls[0]["env"]["SHANNON_AI_API_KEY"] == "fixture-provider-key-not-production"
    assert (lifecycle.root / "workspaces" / task_id.replace("-", "") / "run" / "workspaces" /
            task_id.replace("-", "") / "Security-Assessment-Report.md").is_file()

    # A fresh session and engine observe committed state, not the old ORM instance.
    lifecycle.db.expire_all()
    await lifecycle.db.rollback()
    recovered = await lifecycle.client.get(_url(lifecycle, task_id))
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["data"]["status"] == "completed"
    report = (await lifecycle.db.execute(select(PentestReport).where(
        PentestReport.pentest_id == UUID(task_id)))).scalar_one()
    assert report.identifier.startswith("PR-") and report.generated_by_agent == "shannon"
    assert (await lifecycle.db.get(PentestVulnerability, unrelated_id)) is not None
    assert len((await lifecycle.db.execute(select(PentestVulnerability).where(
        PentestVulnerability.pentest_id == UUID(task_id)))).scalars().all()) == 2

    artifacts = await lifecycle.client.get(_url(lifecycle, task_id, "/artifacts"))
    assert artifacts.status_code == 200, artifacts.text
    assert {item["kind"] for item in artifacts.json()["data"]["items"]} >= {"markdown", "sarif", "status"}
    download = await lifecycle.client.get(_url(lifecycle, task_id, "/artifacts/sarif"))
    assert download.status_code == 200
    assert download.headers["x-content-type-options"] == "nosniff"
    assert download.json()["version"] == "2.1.0"
    finding = (await lifecycle.db.execute(select(PentestVulnerability).where(
        PentestVulnerability.pentest_id == UUID(task_id),
        PentestVulnerability.vuln_id != "SH-LEGACY-MANUAL"))).scalar_one()
    detail = await lifecycle.client.get(_url(lifecycle, task_id, f"/vulnerabilities/{finding.vuln_id}"))
    assert detail.status_code == 200
    assert detail.json()["data"]["review"]["required"] is True
    lifecycle.active["user_id"] = lifecycle.active["outsider_id"]
    denied = await lifecycle.client.get(_url(lifecycle, task_id))
    assert denied.status_code == 403, denied.text


@pytest.mark.asyncio
async def test_generation_operator_confirmation_and_default_runtime_deny(lifecycle):
    task, prepared = await _prepare(lifecycle)
    task_id = task["id"]
    stale = await lifecycle.client.post(_url(lifecycle, task_id, "/prepare"), headers={
        "X-DT-Generation": "0", "X-DT-Operator-Request": "confirmed"})
    assert stale.status_code == 422, stale.text
    missing_confirmation = await lifecycle.client.post(_url(lifecycle, task_id, "/prepare"),
                                                        headers=_generation(prepared))
    assert missing_confirmation.status_code == 428, missing_confirmation.text
    # No real command is run while the runtime gate is unset.
    assert "TESTLAB_SHANNON_SIDECAR_ENABLED" not in os.environ
    denied = await lifecycle.client.post(_url(lifecycle, task_id, "/run"),
        headers={**_generation(prepared), "X-DT-Operator-Request": "confirmed"})
    assert denied.status_code == 200, denied.text
    assert denied.json()["data"]["phase"] == "execution-failed"
    assert denied.json()["data"]["failure"]["code"] == "execution_error"
    assert not (lifecycle.root / "cli-requests.jsonl").exists()
    lifecycle.active["user_id"] = lifecycle.active["outsider_id"]
    outside = await lifecycle.client.post(_url(lifecycle, task_id, "/credentials"), json={
        "fields": {"$password": "must-not-be-written"}}, headers=_generation(prepared))
    assert outside.status_code == 403, outside.text


@pytest.mark.asyncio
async def test_interrupted_execution_is_persisted_and_reconciled_from_manifest(lifecycle, monkeypatch):
    monkeypatch.setenv("TESTLAB_SHANNON_SIDECAR_ENABLED", "true")
    task, prepared = await _prepare(lifecycle)
    # Simulate an executor/controller dying after its committed terminal evidence,
    # not a concurrent request that is still importing inside the same transaction.
    original = ShannonRuntime.execute
    async def interruption(self, *args, **kwargs):
        async for event in original(self, *args, **kwargs):
            yield event
        raise RuntimeError("simulated controller loss")
    runtime_path = "deeptutor.testlab_backend.services.shannon_delivery.ShannonRuntime.execute"
    with patch(runtime_path, interruption):
        failed = await lifecycle.client.post(_url(lifecycle, task["id"], "/run"),
            headers={**_generation(prepared), "X-DT-Operator-Request": "confirmed"})
    assert failed.status_code == 200, failed.text
    assert failed.json()["data"]["phase"] == "execution-failed"
    lifecycle.db.expire_all()
    await lifecycle.db.rollback()
    recovered = await lifecycle.client.post(_url(lifecycle, task["id"], "/reconcile"))
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["data"]["status"] == "completed"
    assert recovered.json()["data"]["phase"] == "ready-for-review"
    assert recovered.json()["data"]["total_vulnerabilities"] == 1


async def _interrupted_task(life: Lifecycle) -> str:
    task, prepared = await _prepare(life)
    original_execute = ShannonRuntime.execute
    async def lost_after_terminal(self, *args, **kwargs):
        async for event in original_execute(self, *args, **kwargs):
            yield event
        raise RuntimeError("offline runtime lost")
    with patch.object(ShannonRuntime, "execute", lost_after_terminal):
        response = await life.client.post(_url(life, task["id"], "/run"),
            headers={**_generation(prepared), "X-DT-Operator-Request": "confirmed"})
    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "failed"
    assert response.json()["data"]["phase"] == "execution-failed"
    return task["id"]


def _delivery(life: Lifecycle, task_id: str) -> Path:
    identifier = task_id.replace("-", "")
    return life.root / "workspaces" / identifier / "run" / "workspaces" / identifier


def _offline_sarif() -> dict:
    return {"version": "2.1.0", "runs": [{
        "tool": {"driver": {"name": "Shannon"}},
        "results": [{"ruleId": "shannon/injection", "level": "error",
            "message": {"text": "Offline injection"}, "locations": [{"physicalLocation": {
                "artifactLocation": {"uri": "app.py"}, "region": {"startLine": 1}}}]}],
    }]}


def _manifest(life: Lifecycle, task_id: str,
              statuses: tuple[str, str] = ("completed", "COMPLETED")) -> Path:
    controller = life.root / "workspaces" / task_id.replace("-", "") / "run"
    snapshot = read_exported_snapshot(controller) or {}
    snapshot.update({"workspace": task_id.replace("-", ""), "workflowId": "offline-workflow",
        "status": statuses[0], "temporalStatus": statuses[1], "elapsedMs": 1,
        "startedAt": "2026-12-04T00:00:00Z", "endedAt": "2026-12-04T00:00:01Z",
        "failureMessage": None, "partialReasons": [], "phases": []})
    path = controller / ".shannon" / "deliverables" / "shannon-status.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(snapshot), encoding="utf-8")
    return path


@pytest.mark.asyncio
async def test_completed_without_report_cannot_claim_zero_vulnerability_success(lifecycle, monkeypatch):
    monkeypatch.setenv("TESTLAB_SHANNON_SIDECAR_ENABLED", "true")
    task_id = await _interrupted_task(lifecycle)
    deliverable = _delivery(lifecycle, task_id)
    (deliverable / "Security-Assessment-Report.md").unlink()
    assert not (deliverable / "Security-Assessment-Report.md").exists()
    (deliverable / "report.sarif").write_text(json.dumps(_offline_sarif()), encoding="utf-8")
    _manifest(lifecycle, task_id)
    response = await lifecycle.client.post(_url(lifecycle, task_id, "/reconcile"))
    assert response.status_code == 422, response.text
    assert "Markdown" in response.json()["detail"]["message"]
    assert (await lifecycle.db.get(Pentest, UUID(task_id))).status == "failed"


@pytest.mark.asyncio
async def test_running_snapshot_and_wrong_execution_identity_cannot_import(lifecycle, monkeypatch):
    monkeypatch.setenv("TESTLAB_SHANNON_SIDECAR_ENABLED", "true")
    task_id = await _interrupted_task(lifecycle)
    deliverable = _delivery(lifecycle, task_id)
    (deliverable / "Security-Assessment-Report.md").write_text("# offline\n", encoding="utf-8")
    (deliverable / "report.sarif").write_text(json.dumps(_offline_sarif()), encoding="utf-8")
    status_path = _manifest(lifecycle, task_id, statuses=("running", "RUNNING"))
    response = await lifecycle.client.post(_url(lifecycle, task_id, "/reconcile"))
    assert response.status_code == 422, response.text
    assert "终态不一致" in response.text
    persisted = await lifecycle.db.get(Pentest, UUID(task_id))
    assert persisted.status == "failed" and persisted.scan_config["phase"] == "evidence-error"
    lifecycle.db.expire_all()
    _manifest(lifecycle, task_id)
    manifest_path = deliverable / ".shannon" / "deliverables" / "task-adapter.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["execution_id"] = "f" * 32
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    response = await lifecycle.client.post(_url(lifecycle, task_id, "/reconcile"))
    assert response.status_code == 422, response.text
    assert "执行代次" in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize(("uri", "line"), [("outside.py", 1), ("app.py", 99)])
async def test_terminal_report_rejects_unbound_source_and_impossible_line(lifecycle, monkeypatch, uri, line):
    monkeypatch.setenv("TESTLAB_SHANNON_SIDECAR_ENABLED", "true")
    task_id = await _interrupted_task(lifecycle)
    deliverable = _delivery(lifecycle, task_id)
    (deliverable / "Security-Assessment-Report.md").write_text("# offline\n", encoding="utf-8")
    document = _offline_sarif()
    result = document["runs"][0]["results"][0]
    result["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] = uri
    result["locations"][0]["physicalLocation"]["region"]["startLine"] = line
    (deliverable / "report.sarif").write_text(json.dumps(document), encoding="utf-8")
    _manifest(lifecycle, task_id)
    response = await lifecycle.client.post(_url(lifecycle, task_id, "/reconcile"))
    assert response.status_code == 422, response.text
    assert (await lifecycle.db.get(Pentest, UUID(task_id))).status == "failed"
    assert not (await lifecycle.db.execute(select(PentestVulnerability).where(
        PentestVulnerability.pentest_id == UUID(task_id)))).scalars().all()


@pytest.mark.asyncio
@pytest.mark.parametrize(("native_status", "expected_status", "message"), [
    ("failed", "failed", "offline executor failed"),
    ("stopped", "stopped", "offline operator stopped"),
    ("cancelled", "stopped", "offline cancellation"),
    ("timed_out", "failed", "offline deadline"),
])
async def test_supported_terminal_states_import_bounded_failure_report(lifecycle, monkeypatch,
        native_status, expected_status, message):
    monkeypatch.setenv("TESTLAB_SHANNON_SIDECAR_ENABLED", "true")
    (lifecycle.root / "cli-requests.control.json").write_text(json.dumps({
        "report": False, "status": native_status, "failure": message}), encoding="utf-8")
    task_id = await _interrupted_task(lifecycle)
    assert not (_delivery(lifecycle, task_id) / "Security-Assessment-Report.md").exists()
    path = _delivery(lifecycle, task_id).parent.parent / ".shannon" / "deliverables" / "shannon-status.json"
    snapshot = json.loads(path.read_text())
    assert snapshot["status"] == expected_status and snapshot["failureMessage"] == message
    manifest_path = _delivery(lifecycle, task_id) / ".shannon" / "deliverables" / "task-adapter.json"
    assert json.loads(manifest_path.read_text())["status"] == expected_status
    response = await lifecycle.client.post(_url(lifecycle, task_id, "/reconcile"))
    assert response.status_code == 200, response.text
    result = response.json()["data"]
    assert result["status"] == expected_status
    assert result["phase"] == "failed"
    assert result["failure"]["code"] == "terminal_without_report"
    assert result["failure"]["message"] == message
    artifacts = await lifecycle.client.get(_url(lifecycle, task_id, "/artifacts"))
    assert artifacts.status_code == 200, artifacts.text
    assert [item["kind"] for item in artifacts.json()["data"]["items"]] == ["status"]
