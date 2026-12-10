"""Isolated real ORM/HTTP tests, intentionally not PostgreSQL verification."""

import asyncio
import hashlib
import json
import os
import socket
import subprocess
import threading
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
import pytest_asyncio
import re
from dataclasses import replace
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from deeptutor.testlab_backend.config.database import get_db
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.project_member import ProjectMember
from deeptutor.testlab_backend.models.test_case import Tag, TestCase, TestStep, TestCaseTag
from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.provider.config import ProviderSettings
from deeptutor.testlab_backend.provider.contracts import (
    BRIDGE_AUDIENCE, PROVIDER_AUDIENCE, CreateArguments, UpdateArguments, canonical_bytes,
)
from deeptutor.testlab_backend.provider.grants import (
    decode_registered_grant, issue_registered_grant, provision_run_grant, revoke_run_grant,
)
from deeptutor.testlab_backend.provider.http import create_provider_app
from deeptutor.testlab_backend.provider.models import DomainBridgeCursor, DomainOperationCall, DomainEventReceipt, DomainRunGrant
from deeptutor.testlab_backend.schemas.test_case import TestCaseInfo


SECRET = "isolated-test-provider-secret-0123456789abcdef"


def deterministic_operation_key(run_id, root_call_id, operation, arguments):
    # Calls the built published Node entry; does not fake the TS implementation.
    code = """
import { pathToFileURL } from 'node:url';
import { resolve } from 'node:path';
const { deterministicOperationKey } = await import(pathToFileURL(resolve(process.argv[1])).href);
const { runId, operation, rootCallId, args } = JSON.parse(process.argv[2]);
process.stdout.write(deterministicOperationKey(runId, rootCallId, operation, args));
"""
    result = subprocess.run(
        ["D:/Node.js/node.exe", "--input-type=module", "--eval", code, "lib/provider-client.js", json.dumps({"runId": run_id, "rootCallId": root_call_id, "operation": operation, "args": arguments})],
        cwd="deeptutor/testlab_backend/dsh_plugins/domains/testcase",
        check=True, capture_output=True, text=True, encoding="utf-8",
    )
    return result.stdout


class IsolatedProvider:
    def __init__(self, session, session_factory, app: FastAPI, binding, tokens):
        self.session = session
        self.session_factory = session_factory
        self.app = app
        self.binding = binding
        self.tokens = tokens
        self.run_id = binding["runId"]


@pytest_asyncio.fixture
async def isolated(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    session = session_factory()
    user_id = uuid4()
    user = User(id=user_id, email="isolated@example.test", username="isolated", password_hash="unused")
    project = Project(identifier="PR-ISO", name="Isolated", created_by=user_id, owner_id=user_id)
    session.add_all([user, project])
    await session.flush()
    session.add(ProjectMember(project_id=project.id, user_id=user.id, role="owner"))
    binding = {"protocol": "testlab.runtime.v1", "domain": "testcase", "runId": uuid4().hex, "sessionId": "isolated-session", "projectId": str(project.id), "userId": str(user.id)}
    from deeptutor.testlab_backend.provider.contracts import RuntimeBinding
    grant = await provision_run_grant(session, RuntimeBinding.model_validate(binding), secret_key=SECRET)
    await session.commit()
    tokens = {audience: issue_registered_grant(grant, audience=audience, secret_key=SECRET)[0] for audience in (PROVIDER_AUDIENCE, BRIDGE_AUDIENCE)}
    app = create_provider_app(ProviderSettings(enabled=True, host_enabled=True, signing_key=SecretStr(SECRET)))

    async def override_db():
        async with session_factory() as db:
            try:
                yield db
                await db.commit()
            except Exception:
                await db.rollback()
                raise
    app.dependency_overrides[get_db] = override_db
    try:
        yield IsolatedProvider(session, session_factory, app, binding, tokens)
    finally:
        await session.close()
        await engine.dispose()


def assert_business_denial(response, status=403):
    assert response.status_code == status
    assert response.json()["error"]["code"] == "permission_denied"


async def post(isolated, operation="testcase.case.lookup", args=None, **changes):
    binding = {key: value for key, value in isolated.binding.items() if key != "protocol"}
    body = {"protocol": "testlab.provider.v1", "requestId": str(uuid4()), "toolCallId": "call-isolated", "idempotencyKey": str(uuid4()), "binding": binding, "operation": operation, "arguments": args if args is not None else {"id": str(uuid4())}, **changes}
    async with AsyncClient(transport=ASGITransport(app=isolated.app), base_url="http://test") as client:
        return await client.post("/v1/domains/testcase/operations", content=canonical_bytes(body), headers={"Content-Type": "application/json", "Authorization": f"Bearer {isolated.tokens[PROVIDER_AUDIENCE]}"})


def test_default_off_and_fail_closed_settings():
    assert not ProviderSettings().enabled and not ProviderSettings().host_enabled
    with pytest.raises(ValidationError):
        ProviderSettings(enabled=True)
    with pytest.raises(ValidationError):
        ProviderSettings(host_enabled=True, signing_key=SecretStr("too-short"))
    with pytest.raises(ValidationError):
        ProviderSettings(signing_key=SecretStr("dev-secret-change-me-in-prod-1234567890"))
    def paths(target):
        return tuple(getattr(r, "path", "") for router in target.routes for r in getattr(router, "original_router", router).routes)
    assert not any(path.startswith("/v1/") for path in paths(create_provider_app(ProviderSettings())))
    host = create_provider_app(ProviderSettings(host_enabled=True, signing_key=SecretStr(SECRET)))
    assert "/v1/domain-events" in paths(host) and not any(p.endswith("/operations") for p in paths(host))
    provider = create_provider_app(ProviderSettings(enabled=True, signing_key=SecretStr(SECRET)))
    assert "/v1/domains/testcase/operations" in paths(provider) and "/v1/domain-events" not in paths(provider)


def test_host_readiness_probe_requires_authorized_private_routes(monkeypatch):
    from deeptutor.testlab_backend.provider.host_integration import assert_testcase_host_ready
    from deeptutor.testlab_backend.provider.host_integration import TestcaseHostSettings
    from urllib.error import HTTPError
    from io import BytesIO

    settings = TestcaseHostSettings(endpoint="http://127.0.0.1:18999")
    requested = []

    def authorized(request, timeout):
        requested.append((request.full_url, timeout, dict(request.header_items())))
        raise HTTPError(request.full_url, 403, "authorization required", {}, BytesIO())

    monkeypatch.setattr("urllib.request.urlopen", authorized)
    asyncio.run(assert_testcase_host_ready(settings))
    assert [item[0] for item in requested] == [
        "http://127.0.0.1:18999/v1/domains/testcase/operations",
        "http://127.0.0.1:18999/v1/domain-events",
    ]
    assert all(not item[2].get("Authorization") for item in requested)
    for status in (404, 500):
        monkeypatch.setattr("urllib.request.urlopen", lambda request, timeout: (_ for _ in ()).throw(
            HTTPError(request.full_url, status, "not ready", {}, BytesIO()),
        ))
        with pytest.raises(RuntimeError, match="Host surface"):
            asyncio.run(assert_testcase_host_ready(settings))


@pytest.mark.asyncio
async def test_composition_failure_revokes_committed_grant_and_original_token(isolated, tmp_path, monkeypatch):
    """Only the DSH process is replaced: real grant/RBAC/ORM and HTTP auth remain."""
    from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import DshAgentAssets
    from deeptutor.testlab_backend.provider.host_integration import (
        TestcaseHostSettings, prepare_testcase_host_run,
    )
    from deeptutor.testlab_backend.provider.agent_contracts import PreparedRuntime
    from yaml import safe_dump

    rows = [{"id": name, "config": {}} for name in (
        "system-prompt", "agent-default-model", "llm-pi-ai", "skill-filesystem",
    )]
    (tmp_path / "cordis.patch.yml").write_text(safe_dump(rows), encoding="utf-8")
    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import DshWebAgentExecutor

    attempted_environment = {}

    async def composition_fails(self, **kwargs):
        attempted_environment.update(kwargs["extra_env"])
        assert kwargs["session_id"].startswith("session-")
        assert set(kwargs["extra_env"]) == {
            "TESTLAB_DSH_TESTCASE_PROVIDER_TOKEN", "TESTLAB_DSH_TESTCASE_BRIDGE_TOKEN",
        }
        assert kwargs["inspect_domain"] == "testcase"
        raise RuntimeError("synthetic DSH composition failure")

    monkeypatch.setattr(DshWebAgentExecutor, "prepare_new_session", composition_fails)
    from deeptutor.testlab_backend.provider import host_integration
    from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_generic
    monkeypatch.setattr(host_integration, "assert_testcase_host_ready", lambda _: asyncio.sleep(0))
    monkeypatch.setattr(dsh_driver_generic, "_session_cwd", lambda slug, thread: tmp_path / "session")
    grant = (await isolated.session.execute(select(DomainRunGrant))).scalar_one()
    context = {
        "project_identifier": "PR-ISO", "project_id": str(grant.project_id),
        "user_id": str(grant.user_id),
    }
    with pytest.raises(RuntimeError, match="synthetic DSH composition failure"):
        await prepare_testcase_host_run(
            DshAgentAssets(agent_slug="testcase_generator_agent", prompt_base_file=None),
            PreparedRuntime([], {}, execution_id="isolated-compose", execution_root=tmp_path),
            True, context, tmp_path / "home",
            TestcaseHostSettings(enabled=True, provider=ProviderSettings(
                enabled=True, host_enabled=True, signing_key=SecretStr(SECRET),
            ), endpoint="http://127.0.0.1:18999"),
            thread_id="isolated-compose", session_factory=isolated.session_factory,
        )
    grants = (await isolated.session.execute(select(DomainRunGrant))).scalars().all()
    assert len(grants) == 2
    created = next(item for item in grants if item.run_id != isolated.run_id)
    assert created.revoked_at is not None
    original = next(item for item in grants if item.run_id == isolated.run_id)
    assert original.revoked_at is None
    original_fixture_binding = isolated.binding
    original_fixture_token = isolated.tokens[PROVIDER_AUDIENCE]
    isolated.tokens[PROVIDER_AUDIENCE] = attempted_environment[
        "TESTLAB_DSH_TESTCASE_PROVIDER_TOKEN"
    ]
    # The credential became invalid, but it was never valid for a different
    # run/Session. Keep that separate binding-mismatch contract intact.
    wrong_binding = await post(isolated)
    assert wrong_binding.status_code == 403
    assert wrong_binding.json()["error"]["code"] == "permission_denied"
    isolated.binding = {
        **original_fixture_binding,
        "runId": created.run_id, "sessionId": created.session_id,
    }
    assert (await post(isolated)).status_code == 401
    isolated.binding = original_fixture_binding
    isolated.tokens[PROVIDER_AUDIENCE] = original_fixture_token
    assert (await post(isolated)).status_code == 404


@pytest.mark.parametrize("web_combined", [False, True], ids=["testcase-only", "testcase-and-web"])
@pytest.mark.asyncio
async def test_real_dsh_create_only(
    isolated, tmp_path, monkeypatch, web_combined,
):
    """Real Host and DSH composition; SQLite remains an isolated test backend."""
    import uvicorn
    import yaml
    from deeptutor.testlab_backend.agents.web_mcp import dsh_assets
    from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_generic
    from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import DshRunControl
    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import DshWebAgentExecutor
    from deeptutor.testlab_backend.provider.host_integration import (
        TestcaseHostSettings, prepare_testcase_host_run, revoke_testcase_host_run,
    )

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    listener.close()
    operation_requests = []
    bridge_requests = []

    async def trace_requests(request, call_next):
        if request.url.path == "/v1/domains/testcase/operations":
            operation_requests.append((
                request.method, request.headers.get("authorization") is not None,
            ))
        if request.url.path == "/v1/domain-events":
            bridge_requests.append((
                request.method, request.headers.get("authorization") is not None,
            ))
        return await call_next(request)

    isolated.app.middleware("http")(trace_requests)
    server = uvicorn.Server(uvicorn.Config(
        isolated.app, host="127.0.0.1", port=port, log_level="error",
    ))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    host_run = None
    # Pin the model to an unroutable TEST-NET address; even an accidental task
    # cannot silently use a configured production gateway from this test.
    model_base = "http://192.0.2.1:1/v1"
    monkeypatch.setattr(dsh_assets, "RUNTIME_ROOT", tmp_path / "runtime")
    monkeypatch.setattr(dsh_driver_generic, "_runtime_dir", lambda _: tmp_path / "session-state")
    actual_process = subprocess.run
    process_arguments = []

    def record_process(arguments, **kwargs):
        process_arguments.append(arguments)
        if any(str(part).endswith("bin.js") for part in arguments):
            raise AssertionError("create-only must not start the headless task runner")
        # Keep the real Session factory below, not a stub.
        return actual_process(arguments, **kwargs)

    monkeypatch.setattr(DshWebAgentExecutor, "stream_chat", lambda *args, **kwargs: (
        (_ for _ in ()).throw(AssertionError("create-only must not execute a model task"))
    ))
    monkeypatch.setenv("KIMI_K3_API_KEY", "create-only-unused-credential")
    monkeypatch.setenv("TESTLAB_LLM_API_KEY", "create-only-unused-credential")
    # Only observation is instrumented; neither process creation nor plugin
    # assembly is replaced with a Python success fixture.
    monkeypatch.setattr(subprocess, "run", record_process)
    try:
        for _attempt in range(100):
            if server.started:
                break
            await asyncio.sleep(0.05)
        assert server.started and thread.is_alive()
        assets = dsh_driver_generic._build_assets_for("testcase_generator_agent")
        assets = replace(
            assets, prompt_loader=dsh_driver_generic._load_original_prompt(
                "testcase_generator_agent"
            ),
        )
        grant = (await isolated.session.execute(select(DomainRunGrant))).scalar_one()
        context = {
            "project_identifier": "PR-ISO", "project_id": str(grant.project_id),
            "user_id": str(grant.user_id),
        }
        control = DshRunControl(origin="evaluation", use_business_tools=False)
        if web_combined:
            assets = replace(assets, enable_tool_guards=True)
        prepared = await dsh_assets.prepare_runtime_config(
            assets, False, context, "dsh", run_control=control,
        )
        patch = await dsh_assets.render_patch_yml_for_assets(
            assets, "dsh", runtime_context=context,
            model_override={
                "llm_model": "isolated-create-only-model",
                "llm_api_base": model_base,
                "llm_api_key": "create-only-unused-credential",
            },
            prepared=prepared,
        )
        rendered = yaml.safe_load(patch.read_text(encoding="utf-8"))
        model_row = next(row for row in rendered if row.get("id") == "llm-pi-ai")
        assert model_row["config"]["providers"]["kimi-gw"]["baseURL"] == model_base
        assert patch == prepared.execution_root / "cordis.patch.yml"
        create_script = (  # Installed later by the real Host, before Session creation.
            prepared.execution_root / "testcase-create-auth.cjs"
        )
        host_run = await prepare_testcase_host_run(
            assets, prepared, True, context, tmp_path / "dsh-home",
            TestcaseHostSettings(enabled=True, provider=ProviderSettings(
                enabled=True, host_enabled=True, signing_key=SecretStr(SECRET),
            ), endpoint=f"http://127.0.0.1:{port}", node_bin="D:/Node.js/node.exe"),
            thread_id="dsh", session_factory=isolated.session_factory,
        )
        assert host_run is not None and host_run.domain_evidence is not None
        assert host_run.session_id.startswith("session-")
        assert host_run.domain_evidence.skill_provider == "testlab-domain-testcase"
        assert host_run.domain_evidence.has_persona is True
        preload = create_script.read_text(encoding="utf-8")
        assert preload.count("const testcasePeerURLs =") == 1
        assert "web-preload-ready" not in preload
        testcase_match = re.search(
            r"const testcasePeerURLs = new Map\((.*?)\);", preload, re.S,
        )
        assert testcase_match is not None
        testcase_peers = dict(json.loads(testcase_match[1]))
        assert len(testcase_peers) == 9
        web_match = re.search(
            r"const webPeerURLs = new Map\((.*?)\);", preload, re.S,
        )
        if web_combined:
            assert web_match is not None
            assert preload.count("const webPeerURLs =") == 1
            web_peers = dict(json.loads(web_match[1]))
            # The only shared peer must resolve to one module identity. The
            # remaining eight TestCase peers must not leak into the Web domain.
            assert set(web_peers) == {"@deepseek-ai/dsh-scope"}
            assert web_peers["@deepseek-ai/dsh-scope"] == testcase_peers["@deepseek-ai/dsh-scope"]
            assert set(testcase_peers) - set(web_peers)
        else:
            assert web_match is None
        assert host_run.domain_evidence.projection["counts"] == {"reads": 0, "saves": 0}
        assert any(
            len(arguments) >= 2 and arguments[0] == "D:/Node.js/node.exe"
            and arguments[1] == "--require" for arguments in process_arguments
        ), "The real DSH Session factory did not run"
        # The factory flushed the header explicitly, so the empty Session is
        # durable. The public observeSession() readback proves identity, cwd
        # and zero events; this independent log scan does not assume its layout.
        stored_files = list((tmp_path / "dsh-home").rglob("*.jsonl"))
        assert not any(
            '"type": "message"' in line
            for stored_file in stored_files
            for line in stored_file.read_text(encoding="utf-8").splitlines()
        )
        # These two unauthenticated probes merely establish route readiness.
        # No Provider operation was authorized or executed during composition.
        assert operation_requests == [("POST", False)]
        assert bridge_requests == [("POST", False)]
        assert not any(model_base in str(argument) for arguments in process_arguments for argument in arguments)
        # Return and revoke the genuine run-scoped credential after its writer closes.
        isolated.binding = {
            **isolated.binding, "sessionId": host_run.session_id,
            "runId": host_run.run_id,
        }
        isolated.tokens = {
            PROVIDER_AUDIENCE: host_run.environment["TESTLAB_DSH_TESTCASE_PROVIDER_TOKEN"],
            BRIDGE_AUDIENCE: host_run.environment["TESTLAB_DSH_TESTCASE_BRIDGE_TOKEN"],
        }
        created_grant = (
            await isolated.session.execute(select(DomainRunGrant).where(
                DomainRunGrant.run_id == host_run.run_id,
            ))
        ).scalar_one()
        assert not (await isolated.session.execute(select(DomainOperationCall).where(
            DomainOperationCall.grant_id == created_grant.id,
        ))).scalars().all()
        await revoke_testcase_host_run(host_run, session_factory=isolated.session_factory)
        host_run = None
        assert (await post(isolated)).status_code == 401
    finally:
        if host_run is not None:
            await revoke_testcase_host_run(host_run, session_factory=isolated.session_factory)
        server.should_exit = True
        thread.join(timeout=10)
    assert not thread.is_alive()


def test_peer_preload_resolution_boundaries_and_fail_closed_versions(tmp_path, monkeypatch, caplog):
    """Real Node preflight and registerHooks use one scoped peer mapping."""
    from deeptutor.testlab_backend.agents.web_mcp import dsh_executor
    from deeptutor.testlab_backend.provider.host_integration import (
        install_testcase_preload, install_web_guard_preload,
    )

    import os
    package = tmp_path / "plugin"
    cli = tmp_path / "cli" / "bin.js"
    cli.parent.mkdir()
    node = "D:/Node.js/node.exe"
    peer_version = "0.2.1-rc.3"
    from deeptutor.testlab_backend.provider.agent_contracts import _DOMAIN_PEER_CONTRACTS
    package_peers = set(_DOMAIN_PEER_CONTRACTS["@testlab/dsh-domain-testcase"]["peerDependencies"])
    peers = {
        name: "4.0.5" if name == "@deepseek-ai/cordis" else peer_version
        for name in package_peers
    }

    def write_package(root, name, version=peer_version, *, identity=None, **fields):
        root.mkdir(parents=True, exist_ok=True)
        data = {"name": name, "version": version, **fields}
        if identity is not None:
            data.update({
                "type": "module", "main": "./index.js",
                "exports": {".": "./index.js", "./package.json": "./package.json"},
            })
            (root / "index.js").write_text(
                f"export const identity = {json.dumps(identity)}", encoding="utf-8",
            )
        (root / "package.json").write_text(json.dumps(data), encoding="utf-8")
        return root / "package.json"

    # The real host layout has shared CLI peers and AgentLoop-only peers. Both
    # declared peers must resolve from the AgentLoop branch, not plugin-local
    # dependencies, an unrelated importer, or a CLI fallback.
    cli_manifest = cli.parent / "package.json"
    agent_host = write_package(
        cli.parent / "node_modules" / "@deepseek-ai" / "dsh-agent-loop",
        "@deepseek-ai/dsh-agent-loop", peerDependencies={
            name: version for name, version in peers.items() if name != "@deepseek-ai/cordis"
        },
    )
    write_package(
        cli.parent / "node_modules" / "@deepseek-ai" / "dsh-app-boot",
        "@deepseek-ai/dsh-app-boot",
        peerDependencies={"@deepseek-ai/cordis": "4.0.5"},
    )
    agent_root = agent_host.parent
    write_package(
        agent_root / "node_modules" / "@deepseek-ai" / "dsh-scope",
        "@deepseek-ai/dsh-scope", identity="agent-scope",
    )
    write_package(
        agent_root / "node_modules" / "@deepseek-ai" / "dsh-session-persistence",
        "@deepseek-ai/dsh-session-persistence", identity="agent-persistence",
    )
    for peer, identity in (
        ("dsh-scope", "outside-scope"),
        ("dsh-session-persistence", "outside-persistence"),
    ):
        write_package(tmp_path / "node_modules" / "@deepseek-ai" / peer, f"@deepseek-ai/{peer}", identity=identity)
    own = write_package(
        package / "node_modules" / "@deepseek-ai" / "dsh-scope",
        "@deepseek-ai/dsh-scope", identity="plugin-scope",
    )
    write_package(
        package / "node_modules" / "@deepseek-ai" / "dsh-session-persistence",
        "@deepseek-ai/dsh-session-persistence", identity="plugin-persistence",
    )
    peer_imports = []
    for name in package_peers:
        if name in ("@deepseek-ai/cordis", "@deepseek-ai/dsh-scope",
                    "@deepseek-ai/dsh-session-persistence"):
            continue
        short_name = name.removeprefix("@deepseek-ai/")
        identity = f"agent-{short_name}"
        write_package(agent_root / "node_modules" / "@deepseek-ai" / short_name, name, identity=identity)
        write_package(package / "node_modules" / "@deepseek-ai" / short_name, name, identity=f"plugin-{short_name}")
        importer = package / f"{short_name}.mjs"
        importer.write_text(f'export {{ identity }} from "{name}"', encoding="utf-8")
        peer_imports.append([str(importer), identity])
    write_package(
        cli.parent / "node_modules" / "@deepseek-ai" / "cordis",
        "@deepseek-ai/cordis", "4.0.5", identity="cli-cordis",
    )
    write_package(
        package / "node_modules" / "@deepseek-ai" / "cordis",
        "@deepseek-ai/cordis", "4.0.5", identity="plugin-cordis",
    )

    def manifest(cli_version=peer_version, own_version=peer_version, *, exposed=True):
        cli_manifest.write_text(json.dumps({
            "name": "@deepseek-ai/dsh", "version": cli_version,
            "dependencies": {
                "@deepseek-ai/dsh-agent-loop": peer_version,
                "@deepseek-ai/dsh-app-boot": peer_version,
                "@deepseek-ai/cordis": "4.0.5",
            },
        }), encoding="utf-8")
        if exposed:
            write_package(
                own.parent, "@deepseek-ai/dsh-scope", own_version, identity="plugin-scope",
            )
        else:
            own.unlink()
        (package / "package.json").write_text(json.dumps({
            "name": "@testlab/dsh-domain-testcase",
            "type": "module", "main": "./index.js",
            "exports": {".": "./index.js", "./package.json": "./package.json"},
            "engines": {"dsh": peer_version}, "peerDependencies": peers,
        }), encoding="utf-8")
        (package / "index.js").write_text("export {};\n", encoding="utf-8")

    manifest()
    monkeypatch.setattr(dsh_executor, "DSH_BIN_DEFAULT", cli)
    preload = tmp_path / "preload.cjs"
    preload.write_text("globalThis.preservedPreload = true;\n", encoding="utf-8")
    install_testcase_preload(preload, package, node_bin=node)
    assert "agent-persistence" not in preload.read_text(encoding="utf-8")
    with pytest.raises(RuntimeError, match="already installed"):
        install_testcase_preload(preload, package, node_bin=node)

    nested = package / "node_modules" / "unrelated-dependency"
    nested.mkdir()
    (nested / "index.js").write_text(
        'exports.identity = require("@deepseek-ai/dsh-scope").identity', encoding="utf-8",
    )
    direct = package / "direct.mjs"
    direct.write_text('export { identity } from "@deepseek-ai/dsh-scope"', encoding="utf-8")
    persistence_import = package / "persistence.mjs"
    persistence_import.write_text(
        'export { identity } from "@deepseek-ai/dsh-session-persistence"', encoding="utf-8",
    )
    cordis_import = package / "cordis.mjs"
    cordis_import.write_text('export { identity } from "@deepseek-ai/cordis"', encoding="utf-8")
    outside = tmp_path / "outside.cjs"
    outside.write_text('exports.identity = require("@deepseek-ai/dsh-scope").identity', encoding="utf-8")
    subpath = package / "subpath.mjs"
    subpath.write_text('await import("@deepseek-ai/dsh-scope/lib/index.js")', encoding="utf-8")
    probe = r"""
import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
// ESM evaluation is required: registerHooks() is ignored by require().
await import(pathToFileURL(process.argv[1]).href);
assert.equal(globalThis.preservedPreload, true);
assert.equal(typeof globalThis.__testlabTestcaseAuthorize, 'function');
assert.equal((await import(pathToFileURL(process.argv[2]).href)).identity, 'agent-scope');
assert.equal((await import(pathToFileURL(process.argv[3]).href)).identity, 'agent-persistence');
assert.equal(require(process.argv[4]).identity, 'outside-scope');
assert.equal(require(process.argv[5]).identity, 'plugin-scope');
await assert.rejects(import(pathToFileURL(process.argv[6]).href), /Package subpath|Cannot find module/);
assert.equal((await import(pathToFileURL(process.argv[7]).href)).identity, 'cli-cordis');
for (let index = 8; index < process.argv.length; index += 2) {
  assert.equal((await import(pathToFileURL(process.argv[index]).href)).identity, process.argv[index + 1]);
}
console.log('peer importer boundaries passed');
"""
    def execute_probe(source=probe):
        return subprocess.run([
            node, "--input-type=module", "--eval", source,
            str(preload), str(direct), str(persistence_import), str(outside),
            str(nested / "index.js"), str(subpath), str(cordis_import),
            *(item for pair in peer_imports for item in pair),
        ], check=False, capture_output=True, text=True, encoding="utf-8", env={
            **os.environ,
            "TESTLAB_DSH_TESTCASE_PROVIDER_TOKEN": "isolated-not-a-real-token",
            "TESTLAB_DSH_TESTCASE_BRIDGE_TOKEN": "isolated-not-a-real-token",
        })

    result = execute_probe()
    assert result.returncode == 0, result.stderr
    assert "peer importer boundaries passed" in result.stdout
    assert "isolated-not-a-real-token" not in result.stdout + result.stderr

    for args, message in [
        (("0.0.0", peer_version), "CLI versions differ"),
        ((peer_version, "0.0.0"), "peer versions differ"),
    ]:
        manifest(*args)
        bad = tmp_path / f"bad-{args[0]}-{args[1]}.cjs"
        with pytest.raises(RuntimeError, match=message) as error:
            install_testcase_preload(bad, package, node_bin=node)
        assert "TESTLAB_DSH_TESTCASE" not in str(error.value)
        assert not bad.exists()
    manifest()
    old_agent = agent_host.read_text(encoding="utf-8")
    persistence_manifest = (
        agent_root / "node_modules" / "@deepseek-ai" / "dsh-session-persistence" / "package.json"
    )
    saved_persistence = persistence_manifest.read_text(encoding="utf-8")

    def assert_missing(path, cause):
        caplog.clear()
        with caplog.at_level("ERROR", logger="deeptutor.testlab_backend.provider.host_integration"):
            with pytest.raises(
                RuntimeError, match="peer resolver child process failed",
            ):
                install_testcase_preload(path, package, node_bin=node)
        assert cause in caplog.text
        assert not path.exists(), "failed preflight must not leave trusted preload content"

    # The AgentLoop owns this peer even when a package with the same name is
    # hoisted near the CLI. Removing an unrelated declaration cannot delegate it.
    write_package(
        agent_root, "@deepseek-ai/dsh-agent-loop",
        peerDependencies={"@deepseek-ai/cordis": "4.0.5"},
    )
    assert_missing(tmp_path / "missing-host-declaration.cjs", "no declared Host owner")

    # Restore the declaration as well as the package before testing actual
    # absence. Each case starts from the complete fixture, not a prior deletion.
    agent_host.write_text(old_agent, encoding="utf-8")
    persistence_manifest.unlink()
    assert_missing(tmp_path / "missing-host-peer.cjs", "peer entry escaped its resolved package")
    persistence_manifest.write_text(saved_persistence, encoding="utf-8")

    host_scope = agent_root / "node_modules" / "@deepseek-ai" / "dsh-scope" / "package.json"
    saved_host_scope = host_scope.read_text(encoding="utf-8")
    manifest(exposed=False)
    assert_missing(tmp_path / "missing-plugin-peer.cjs", "absent from the plugin installation")
    manifest()
    host_scope.unlink()
    assert_missing(tmp_path / "missing-agent-scope.cjs", "peer entry escaped its resolved package")
    host_scope.write_text(saved_host_scope, encoding="utf-8")

    with pytest.raises(RuntimeError, match="configured Node interpreter"):
        install_testcase_preload(tmp_path / "missing-node.cjs", package, node_bin=str(tmp_path / "no-node.exe"))
    assert not (tmp_path / "missing-node.cjs").exists()

    # The helper embeds this child-process result into registerHooks(), so its
    # protocol is a trust boundary, not just diagnostic JSON.
    from types import SimpleNamespace

    def valid_record(name):
        return {
            "protocol": "testlab.peer-resolution.v1", "peer": name,
            "host": peers.get(name, "0.2.1-rc.3"),
            "own": peers.get(name, "0.2.1-rc.3"), "owner": "agent-loop",
            "entry": "file:///isolated/entry.js",
        }

    for document, message in [
        ("not json", "invalid protocol metadata"),
        (json.dumps({"unexpected": valid_record("unexpected")}), "unknown peer"),
        (json.dumps({name: {
            **valid_record(name), "owner": "untrusted-owner",
        } for name in peers}), "invalid record"),
        (json.dumps({name: {
            key: value for key, value in valid_record(name).items() if key != "entry"
        } for name in peers}), "invalid record"),
        (json.dumps({name: {
            **valid_record(name), "host": "0.0.0",
        } for name in peers}), "peer versions differ"),
    ]:
        monkeypatch.setattr(subprocess, "run", lambda *args, _document=document, **kwargs: SimpleNamespace(
            returncode=0, stdout=_document, stderr="",
        ))
        invalid = tmp_path / "invalid-protocol.cjs"
        with pytest.raises((ValueError, RuntimeError), match=message):
            install_testcase_preload(invalid, package, node_bin=node)
        assert not invalid.exists()

    # Preserve the first diagnostic lines: a long stack must not hide the
    # actual resolver cause. The bounded message carries no authorization data.
    long_process = SimpleNamespace(returncode=1, stdout="", stderr="root-cause\n" + "x" * 6000)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: long_process)
    caplog.clear()
    with caplog.at_level("ERROR", logger="deeptutor.testlab_backend.provider.host_integration"):
        with pytest.raises(RuntimeError, match="peer resolver child process failed"):
            install_testcase_preload(tmp_path / "bounded-error.cjs", package, node_bin=node)
    message = next(record.getMessage() for record in caplog.records if "root-cause" in record.getMessage())
    assert "root-cause" in message and "exit=1" in message and len(message) < 2400
    assert not (tmp_path / "bounded-error.cjs").exists()

    # The initial dsh_assets.py preload call omits node_bin. Keep it on the
    # configured DSH runtime rather than silently selecting the host's PATH.
    from deeptutor.testlab_backend.provider import agent_contracts
    monkeypatch.setenv("TESTLAB_DSH_NODE_BIN", node)
    monkeypatch.setattr(agent_contracts.shutil, "which", lambda _name: "C:/host/node.exe")
    invoked_interpreters = []
    invoked_timeouts = []

    def record_interpreter(command, **kwargs):
        invoked_interpreters.append(command[0])
        invoked_timeouts.append(kwargs.get("timeout"))
        return empty_process

    # A host/job failure can terminate Node without writing stderr. Keep its
    # exit status visible instead of emitting a misleading resolver-only clue.
    empty_process = SimpleNamespace(returncode=5, stdout="", stderr="")
    monkeypatch.setattr(subprocess, "run", record_interpreter)
    caplog.clear()
    with caplog.at_level("ERROR", logger="deeptutor.testlab_backend.provider.host_integration"):
        with pytest.raises(RuntimeError, match="peer resolver child process failed.*exit=5"):
            install_web_guard_preload(tmp_path / "empty-stderr.cjs")
    # The failure path runs the resolver once, then the diagnostic ladder
    # (cmd/path-node24 与 stdio 继承对比; none of them is a real retry).
    comspec = os.environ.get("ComSpec") or "C:\\WINDOWS\\system32\\cmd.exe"
    assert invoked_interpreters == [node, comspec, "C:/host/node.exe", node, node, node, node]
    assert invoked_timeouts == [30, 15, 15, 15, 15, 15, 15]
    assert any(
        "exit=5" in record.getMessage()
        and "<empty stderr>" in record.getMessage()
        and "<empty stdout>" in record.getMessage()
        for record in caplog.records
    )
    assert any(
        "resolver ladder" in record.getMessage() and record.getMessage().count("exit=5")
        for record in caplog.records
    ), "diagnostic ladder outcomes must stay visible next to the failure"
    assert not (tmp_path / "empty-stderr.cjs").exists()

    def expire_interpreter(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(cmd=node, timeout=30, stderr=b"resolver did not finish")

    monkeypatch.setattr(subprocess, "run", expire_interpreter)
    caplog.clear()
    with caplog.at_level("ERROR", logger="deeptutor.testlab_backend.provider.host_integration"):
        with pytest.raises(RuntimeError, match="timed out after 30 seconds"):
            install_web_guard_preload(tmp_path / "timeout.cjs", node_bin=node)
    assert "resolver did not finish" in caplog.text
    assert not (tmp_path / "timeout.cjs").exists()


@pytest.mark.asyncio
async def test_real_dsh_headless_executes_one_scoped_create_and_revokes_grant(
    isolated, tmp_path, monkeypatch,
):
    """Real CLI, plugin, tool and HTTP loop; only the model adapter is scripted."""
    import uvicorn
    import yaml
    from deeptutor.testlab_backend.provider.host_integration import (
        _AuthorizationDumper, _JsExpression,
    )
    from contextlib import asynccontextmanager
    from dataclasses import replace
    from langchain_core.messages import HumanMessage
    from deeptutor.testlab_backend.agents.web_mcp import dsh_assets, dsh_driver_generic
    from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import DshRunControl
    from deeptutor.testlab_backend.agents.web_mcp import shared_browser
    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import DshWebAgentExecutor
    from deeptutor.testlab_backend.provider.host_integration import TestcaseHostSettings

    package = dsh_driver_generic._REPO_ROOT / "deeptutor/testlab_backend/dsh_plugins/domains/testcase"
    adapter = tmp_path / "isolated-scripted-model.mjs"
    adapter.write_text(r"""
import { LlmAdapter, ToolCallId } from '@deepseek-ai/dsh-llm'
import { createArguments, scriptedText, scriptedToolCall } from '<PACKAGE>/test/fixtures.ts'
const script = [
  scriptedToolCall('headless-isolated-create', 'testcase_case_create', {
    ...createArguments(), name: 'DSH native headless isolated create',
    test_case_steps: [{ step: 'Open the isolated form', result: 'It opens' }],
  }),
  scriptedText('isolated headless create committed'),
]
class Adapter extends LlmAdapter {
  resolveModel(provider, model) {
    return Promise.resolve({ provider, id: model, name: model, inputModalities: ['text'] })
  }
  async *stream(options) {
     const chunks = script.shift()
    if (chunks === undefined) throw new Error('unexpected extra model generation')
    options.signal?.throwIfAborted()
    for (const chunk of chunks) { options.signal?.throwIfAborted(); yield chunk }
  }
}
export const name = 'testlab-isolated-headless-model'
export const inject = ['llm']
export function apply(ctx) { ctx.llm.registerAdapter(['isolated-scripted-model'], new Adapter()) }
""".replace("<PACKAGE>", package.as_uri()).replace(
            "from '@deepseek-ai/dsh-llm'",
            f"from '{(dsh_driver_generic._REPO_ROOT / 'vendor/deepseek-harness/packages/llm/llm/lib/index.js').as_uri()}'",
        ), encoding="utf-8")
    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import _load_dsh_rows
    # Read the trusted text through the existing non-evaluating YAML boundary.
    # The test's adapter contains no server JavaScript tag; preserve the rest as text.
    for line in (dsh_driver_generic._REPO_ROOT / "data/dsh_profile_web_agent/cordis.patch.yml").read_text(encoding="utf-8").splitlines():
        _ = line
    rows = _load_dsh_rows(dsh_driver_generic._REPO_ROOT / "data/dsh_profile_web_agent/cordis.patch.yml")
    rows.insert(0, {"insert": [{"name": adapter.as_uri()}]})
    (tmp_path / "cordis.patch.yml").write_text(yaml.safe_dump(rows), encoding="utf-8")
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    listener.close()
    server = uvicorn.Server(uvicorn.Config(
        isolated.app, host="127.0.0.1", port=port, log_level="error",
    ))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    settings = TestcaseHostSettings(
        enabled=True, provider=ProviderSettings(
            enabled=True, host_enabled=True, signing_key=SecretStr(SECRET),
        ), endpoint=f"http://127.0.0.1:{port}", node_bin="D:/Node.js/node.exe",
    )
    monkeypatch.setattr(TestcaseHostSettings, "from_environment", classmethod(lambda _: settings))
    monkeypatch.setattr(dsh_driver_generic, "_runtime_dir", lambda _: tmp_path / "runtime")
    monkeypatch.setattr(dsh_driver_generic, "_REPO_ROOT", tmp_path)
    monkeypatch.setattr(dsh_assets, "RUNTIME_ROOT", tmp_path / "assets")
    # Evaluation control uses the real capture adapter with no database/queue.
    @asynccontextmanager
    async def no_shared_browser(_context):
        yield
    monkeypatch.setattr(shared_browser, "shared_browser_lock", no_shared_browser)
    grant = (await isolated.session.execute(select(DomainRunGrant))).scalar_one()
    # The driver reads this exact factory during its Host preparation/cleanup.
    from deeptutor.testlab_backend.config import database
    monkeypatch.setattr(database, "async_session_factory", isolated.session_factory)
    actual_executor = dsh_driver_generic.DshWebAgentExecutor
    spawned = []
    class ObservedExecutor(actual_executor):
        def __init__(self, config):
            config.wall_timeout_s = 120
            config.silence_timeout_s = 30
            config.process_exit_timeout_s = 20
            spawned.append(config)
            super().__init__(config)
    monkeypatch.setattr(dsh_driver_generic, "DshWebAgentExecutor", ObservedExecutor)
    launches = []
    actual_popen = subprocess.Popen

    class ObservedPopen(actual_popen):
        def __init__(self, *args, **kwargs):
            launches.append(args)
            super().__init__(*args, **kwargs)

    # Keep Popen a real type: MCP imports evaluate Popen[bytes] annotations even
    # though this acceptance does not use MCP tools. Only observe actual launches.
    monkeypatch.setattr(subprocess, "Popen", ObservedPopen)
    actual_render = dsh_driver_generic.render_patch_yml_for_assets

    async def scripted_render(*args, **kwargs):
        rendered = await actual_render(*args, **kwargs)
        from urllib.parse import quote
        adapter_url = "data:text/javascript," + quote(adapter.read_text(encoding="utf-8"), safe="")
        rows = _load_dsh_rows(rendered)
        rows.insert(0, {"insert": [{"name": adapter_url}]})
        rows.append({"id": "session-title-llm", "disabled": True})
        for row in rows:
            if row.get("id") == "llm-pi-ai":
                row.clear()
                row.update({"id": "llm-pi-ai", "disabled": True})
            if row.get("id") == "agent-default-model":
                row["config"] = {"provider": "isolated-scripted-model", "model": "headless-fixture"}
            for plugin in row.get("insert", []):
                config = plugin.get("config") or {}
                for key in ("authorize", "bridgeAuthorization"):
                    if isinstance(config.get(key), str):
                        config[key] = _JsExpression(config[key])
        rendered.write_text(yaml.dump(rows, Dumper=_AuthorizationDumper), encoding="utf-8")
        return rendered

    monkeypatch.setattr(dsh_driver_generic, "render_patch_yml_for_assets", scripted_render)
    # No business MCP or CLI app participates in this native-domain acceptance.
    control = DshRunControl(
        origin="evaluation", learning_enabled=False, use_business_tools=False,
    )
    config = {"configurable": {
        "thread_id": "isolated-headless", "project_identifier": "PR-ISO",
        "project_id": str(grant.project_id), "user_id": str(grant.user_id),
        "llm_model": "headless-fixture", "llm_api_base": "http://192.0.2.1:1/v1",
        "llm_api_key": "isolated-never-sent-to-a-model", "enable_rag": False,
    }, "metadata": {}}
    original = isolated.run_id
    async def disallow_original(*args, **kwargs):
        if kwargs.get("run_id") == original or (args and args[0] == original):
            raise AssertionError("the unrelated fixture grant must remain active")
        return await revoke_run_grant(*args, **kwargs)
    from deeptutor.testlab_backend.provider import grants
    monkeypatch.setattr(grants, "revoke_run_grant", disallow_original)
    try:
        for _ in range(100):
            if server.started: break
            await asyncio.sleep(0.05)
        assert server.started
        result = await asyncio.wait_for(dsh_driver_generic._make_runner_node(
            "testcase_generator_agent", run_control=control,
        )({"messages": [HumanMessage(content="Save this explicit isolated test case.")]}, config), 180)
        message = result["messages"][0]
        metadata = message.additional_kwargs["dsh_meta"]
        assert not metadata["dsh_error"], message.content
        assert message.content == "isolated headless create committed"
        assert metadata["dsh_tool_call_count"] == 1
        assert metadata["dsh_tool_calls"][0]["name"] == "testcase_case_create"
        run_grant = (await isolated.session.execute(select(DomainRunGrant).where(
            DomainRunGrant.run_id != original,
        ))).scalar_one()
        operation = (await isolated.session.execute(select(DomainOperationCall).where(
            DomainOperationCall.grant_id == run_grant.id,
        ))).scalar_one()
        receipt = (await isolated.session.execute(select(DomainEventReceipt).where(
            DomainEventReceipt.grant_id == run_grant.id,
        ))).scalar_one()
        cursor = await isolated.session.get(DomainBridgeCursor, run_grant.run_id)
        case = (await isolated.session.execute(select(TestCase))).scalar_one()
        assert case.name == "DSH native headless isolated create"
        assert case.project_id == grant.project_id
        assert operation.status == "committed" and operation.tool_call_id == "headless-isolated-create"
        assert receipt.tool_call_id == operation.tool_call_id and cursor.ack_seq == receipt.seq >= 0
        assert run_grant.revoked_at is not None
        isolated.binding = {**isolated.binding, "runId": run_grant.run_id, "sessionId": run_grant.session_id}
        with pytest.raises(ValueError, match="invalid grant broker configuration"):
            isolated.tokens[PROVIDER_AUDIENCE] = issue_registered_grant(
                run_grant, audience=PROVIDER_AUDIENCE, secret_key=SECRET,
            )[0]
        assert (await post(isolated)).status_code == 403
        events = list(tmp_path.joinpath("runtime").rglob("events.jsonl"))
        raw = [event for path in events for event in map(json.loads, path.read_text(encoding="utf-8").splitlines())]
        assert raw == [], "evaluation explicitly disables learning/tool-event capture"
        expected_bin = spawned[0].dsh_bin

        def includes_headless(value):
            if isinstance(value, dict):
                return any(includes_headless(item) for item in value.values())
            if isinstance(value, (list, tuple)):
                return any(includes_headless(item) for item in value)
            return str(value) in {str(expected_bin), expected_bin.as_uri()}


        actual_headless = [args for args in launches if includes_headless(args)]
        assert len(spawned) == 1 and len(actual_headless) == 1
        assert cursor.next_offset == 0, "tail drain remains an explicitly separate capability"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
    assert not thread.is_alive()


@pytest.mark.asyncio
async def test_recollection_orchestration_handles_cancellation(isolated, monkeypatch):
    """A second cancellation cannot interrupt the already-started real grant cleanup."""
    from deeptutor.testlab_backend.provider.host_integration import _revoke_after_failure
    from deeptutor.testlab_backend.provider import grants

    started, finish = asyncio.Event(), asyncio.Event()
    real_revoke = grants.revoke_run_grant

    async def pause_before_real_commit(db, run_id):
        started.set()
        await finish.wait()
        return await real_revoke(db, run_id)

    monkeypatch.setattr(grants, "revoke_run_grant", pause_before_real_commit)

    async def compose_then_fail():
        try:
            raise asyncio.CancelledError()
        except BaseException:
            await _revoke_after_failure(isolated.run_id, isolated.session_factory)
            raise

    task = asyncio.create_task(compose_then_fail())
    await started.wait()
    task.cancel()
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await isolated.session.refresh((await isolated.session.execute(select(DomainRunGrant))).scalar_one())
    grant = (await isolated.session.execute(select(DomainRunGrant))).scalar_one()
    assert grant.revoked_at is not None
    assert (await post(isolated)).status_code == 401


@pytest.mark.asyncio
async def test_revocation_failure_does_not_mask_original_error(isolated, monkeypatch, caplog):
    from deeptutor.testlab_backend.provider.host_integration import _revoke_after_failure

    async def failed_cleanup(run_id, factory):
        raise RuntimeError("synthetic cleanup failure")

    monkeypatch.setattr(
        "deeptutor.testlab_backend.provider.host_integration._revoke_registered_run",
        failed_cleanup,
    )
    try:
        raise ValueError("original creation failure")
    except ValueError:
        with pytest.raises(ValueError, match="original creation failure"):
            try:
                raise
            except BaseException:
                await _revoke_after_failure(isolated.run_id, isolated.session_factory)
                raise
    records = [
        record for record in caplog.records
        if record.message == "testcase grant cleanup failed after composition error"
    ]
    assert len(records) == 1
    assert "synthetic cleanup failure" in records[0].exc_text


@pytest.mark.asyncio
async def test_host_run_grant_revokes_after_writer_closes(isolated):
    from dataclasses import replace
    from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import DshAgentAssets
    from deeptutor.testlab_backend.provider.host_integration import (
        PreparedTestcaseHost, revoke_testcase_host_run,
    )
    run = PreparedTestcaseHost(
        session_id=isolated.binding["sessionId"],
        assets=replace(DshAgentAssets(agent_slug="testcase_generator_agent", prompt_base_file=None),
                       replace_testcase_crud=True),
        environment={}, run_id=isolated.run_id,
    )
    assert await revoke_testcase_host_run(run, session_factory=isolated.session_factory) is None
    await isolated.session.refresh((await isolated.session.execute(select(DomainRunGrant))).scalar_one())
    grant = (await isolated.session.execute(select(DomainRunGrant))).scalar_one()
    assert grant.revoked_at is not None
    assert (await post(isolated)).status_code == 401
    assert await revoke_testcase_host_run(run, session_factory=isolated.session_factory) is None
    with pytest.raises(RuntimeError, match="missing"):
        await revoke_testcase_host_run(
            replace(run, run_id="missing-run"),
            session_factory=isolated.session_factory,
        )


def test_contract_requires_regular_steps_but_not_bdd_steps():
    with pytest.raises(ValidationError):
        CreateArguments(name="Missing steps")
    with pytest.raises(ValidationError):
        CreateArguments(name="Bad BDD", template="test_case_bdd", feature="Feature", scenario="")
    CreateArguments(name="BDD", template="test_case_bdd", feature="Feature", scenario="Scenario")
    with pytest.raises(ValidationError):
        UpdateArguments(id=str(uuid4()), expected_version=1)
    with pytest.raises(ValidationError):
        UpdateArguments(id=str(uuid4()), expected_version=1, folder_id=str(uuid4()), name="No move")


@pytest.mark.asyncio
async def test_http_crud_idempotency_and_version_conflict(isolated):
    assert (await post(isolated)).status_code == 404
    args = {"name": "Provider created", "description": "Before clearing", "test_case_steps": [{"step": "Open", "result": "Page opens"}], "tags": ["provider", "initial"]}
    key = deterministic_operation_key(isolated.run_id, "call-create", "testcase.case.create", args)
    create = await post(isolated, "testcase.case.create", args, idempotencyKey=key)
    assert create.status_code == 200, create.text
    original = TestCaseInfo.model_validate(create.json()["testCase"])
    assert original.version == 1 and original.folder_id is None
    repeat = await post(isolated, "testcase.case.create", args, idempotencyKey=key)
    assert repeat.status_code == 200
    assert repeat.json()["testCase"] == create.json()["testCase"]
    assert repeat.json()["requestId"] != create.json()["requestId"]
    conflict = await post(isolated, "testcase.case.create", {**args, "name": "Different"}, idempotencyKey=key)
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "conflict"
    lookup = await post(isolated, args={"id": str(original.id)})
    assert lookup.status_code == 200 and sorted(lookup.json()["testCase"]["tags"]) == ["initial", "provider"]
    update = await post(isolated, "testcase.case.update", {"id": str(original.id), "expected_version": 1, "name": "Updated", "description": None, "preconditions": None, "test_case_steps": [{"step": "New", "result": None}], "tags": ["replaced"]})
    assert update.status_code == 200, update.text
    updated = TestCaseInfo.model_validate(update.json()["testCase"])
    reread = await post(isolated, args={"identifier": original.identifier})
    assert reread.status_code == 200
    assert reread.json()["testCase"]["version"] == 2
    assert reread.json()["testCase"]["tags"] == ["replaced"]
    assert reread.json()["testCase"]["steps"] == update.json()["testCase"]["steps"]
    assert updated.version == 2 and updated.name == "Updated"
    assert updated.description is None and updated.preconditions is None
    assert updated.tags == ["replaced"] and len(updated.steps) == 1
    stale = await post(isolated, "testcase.case.update", {"id": str(original.id), "expected_version": 1, "name": "Stale"})
    assert stale.status_code == 409


@pytest.mark.asyncio
async def test_grant_audience_binding_and_revocation(isolated):
    isolated.tokens[PROVIDER_AUDIENCE] = "not-a-grant-at-least-sixteen-characters"
    assert_business_denial(await post(isolated), 401)
    assert_business_denial(await post(isolated), 401)
    isolated.tokens[PROVIDER_AUDIENCE] = isolated.tokens[BRIDGE_AUDIENCE]
    assert_business_denial(await post(isolated), 401)
    grant = (await isolated.session.execute(select(DomainRunGrant))).scalar_one()
    isolated.tokens[PROVIDER_AUDIENCE] = issue_registered_grant(
        grant, operation="testcase.case.lookup", audience=PROVIDER_AUDIENCE, secret_key=SECRET,
    )[0]
    create = {"name": "Not permitted", "test_case_steps": [{"step": "A", "result": "B"}]}
    assert_business_denial(await post(isolated, "testcase.case.create", create))
    isolated.tokens[PROVIDER_AUDIENCE] = isolated.tokens[BRIDGE_AUDIENCE]
    assert_business_denial(await post(isolated), 401)
    isolated.tokens[PROVIDER_AUDIENCE] = issue_registered_grant(grant, audience=PROVIDER_AUDIENCE, secret_key=SECRET)[0]
    assert_business_denial(await post(isolated, binding={**isolated.binding, "sessionId": "different"}))
    await isolated.session.refresh(grant)
    await revoke_run_grant(isolated.session, isolated.run_id)
    await isolated.session.commit()
    assert_business_denial(await post(isolated), 401)


def sample_envelope(isolated, case, seq=10, operation="testcase.case.create", tool_call_id="call-1", arguments=None):
    arguments = {"name": "Host case", "test_case_steps": [{"step": "Act", "result": "Done"}]} if arguments is None else arguments
    definition = case.copy()
    event_type = "testcase/case.read" if operation == "testcase.case.lookup" else "testcase/case.saved"
    view = {"kind": "testcase-case", "eventType": event_type, "operation": operation, "testCase": definition, "sourceOfTruth": "postgresql", "recorded": "in_memory_committed"}
    digest = hashlib.sha256(canonical_bytes(arguments)).hexdigest()
    meta = {"protocol": "testlab.domain.v1", "domain": "testcase", "plugin": "testlab-domain-testcase", "runId": isolated.run_id, "schema": "testcase/chat-turn.v1", "eventType": event_type, "operation": operation, "argument_digest": digest, "sessionSeq": -1, "toolCallId": tool_call_id, "rootCallId": "root-1", "correlationId": "root-1", "recordedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), "data": {"testCase": definition}, "view": view}
    return {**meta, "sessionId": isolated.binding["sessionId"], "seq": seq, "projectionKey": "testcase", "stateVersion": 1}


@pytest.mark.asyncio
async def test_host_exact_ack_duplicate_conflict_and_watermarks(isolated):
    create = await post(isolated, "testcase.case.create", {"name": "Host case", "test_case_steps": [{"step": "Act", "result": "Done"}]}, toolCallId="call-1")
    assert create.status_code == 200, create.text
    body = sample_envelope(isolated, create.json()["testCase"])
    headers = {"Authorization": f"Bearer {isolated.tokens[BRIDGE_AUDIENCE]}", "Content-Type": "application/json"}
    async with AsyncClient(transport=ASGITransport(app=isolated.app), base_url="http://test") as client:
        response = await client.post("/v1/domain-events", content=canonical_bytes(body), headers=headers)
        assert response.status_code == 200, response.text
        assert response.json() == {"protocol": "testlab.domain.v1", "accepted": True, "runId": isolated.run_id, "sessionId": "isolated-session", "seq": 10}
        assert (await client.post("/v1/domain-events", content=canonical_bytes(body), headers=headers)).json() == response.json()
        mismatch = await client.post("/v1/domain-events", content=canonical_bytes({**body, "view": {**body["view"], "recorded": "different-valid-value"}}), headers=headers)
        assert mismatch.status_code == 400
        # A legal envelope with a different recordedAt is a receipt conflict,
        # not a schema-validation response.
        previous = body["recordedAt"]
        body["recordedAt"] = "2026-11-23T00:00:00Z"
        assert body["recordedAt"] != previous
        conflict = await client.post("/v1/domain-events", content=canonical_bytes(body), headers=headers)
        assert conflict.status_code == 409
        wrong_session = await client.post("/v1/domain-events", content=canonical_bytes({**body, "sessionId": "other"}), headers=headers)
        assert wrong_session.status_code == 403
    cursor = await isolated.session.get(DomainBridgeCursor, isolated.run_id)
    await isolated.session.refresh(cursor)
    assert cursor.latest_observed_seq == cursor.ack_seq == 10 and cursor.next_offset == 0


CREATE_ARGS = {"name": "Cross-check case", "test_case_steps": [{"step": "Open form", "result": "Form opens"}], "tags": ["smoke"]}


async def fresh_grant(isolated, operations=None):
    async with isolated.session_factory() as db:
        grant = (await db.execute(select(DomainRunGrant))).scalar_one()
        grant.expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)
        grant.revoked_at = None
        if operations is not None:
            grant.operations = operations
        user = await db.get(User, grant.user_id)
        user.is_active = True
        if (await db.execute(select(ProjectMember).where(ProjectMember.user_id == user.id))).scalar_one_or_none() is None:
            db.add(ProjectMember(project_id=grant.project_id, user_id=user.id, role="owner"))
        await db.commit()
    return {
        audience: issue_registered_grant(grant, audience=audience, secret_key=SECRET)[0]
        for audience in (PROVIDER_AUDIENCE, BRIDGE_AUDIENCE)
    }


async def create_and_envelope(isolated, seq=10, **changes):
    args = changes.pop("arguments", CREATE_ARGS)
    call = changes.pop("toolCallId", "call-cross-runtime")
    created = await post(isolated, "testcase.case.create", args, toolCallId=call, **changes)
    assert created.status_code == 200, created.text
    return created, sample_envelope(isolated, created.json()["testCase"], seq=seq, tool_call_id=call, arguments=args)


async def receive(isolated, body):
    async with AsyncClient(transport=ASGITransport(app=isolated.app), base_url="http://test") as client:
        return await client.post(
            "/v1/domain-events", content=canonical_bytes(body),
            headers={"Authorization": f"Bearer {isolated.tokens[BRIDGE_AUDIENCE]}", "Content-Type": "application/json"},
        )


@pytest.mark.asyncio
async def test_grant_expiry_live_rbac_and_persisted_operation_subset(isolated):
    grant = (await isolated.session.execute(select(DomainRunGrant))).scalar_one()
    original_expiry = grant.expires_at
    grant.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    await isolated.session.commit()
    assert_business_denial(await post(isolated), 401)
    isolated.tokens = await fresh_grant(isolated)
    created, envelope = await create_and_envelope(isolated)
    async with isolated.session_factory() as db:
        expired = await db.get(DomainRunGrant, grant.id)
        expired.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        await db.commit()
    assert_business_denial(await receive(isolated, envelope), 401)
    assert list((await isolated.session.execute(select(DomainEventReceipt))).scalars()) == []

    await isolated.session.refresh(grant)
    grant.expires_at = original_expiry
    user = await isolated.session.get(User, grant.user_id)
    user.is_active = False
    await isolated.session.commit()
    assert (await post(isolated)).status_code == 404
    denied = await receive(isolated, envelope)
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "wrong_binding"

    user.is_active = True
    membership = (await isolated.session.execute(select(ProjectMember).where(ProjectMember.user_id == user.id))).scalar_one()
    await isolated.session.delete(membership)
    await isolated.session.commit()
    assert (await post(isolated)).status_code == 404
    denied = await receive(isolated, envelope)
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "wrong_binding"
    isolated.session.add(ProjectMember(project_id=grant.project_id, user_id=user.id, role="owner"))
    grant.operations = ["testcase.case.lookup"]
    await isolated.session.commit()
    assert_business_denial(await post(isolated, "testcase.case.create", CREATE_ARGS))
    denied = await receive(isolated, envelope)
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "wrong_binding"
    cursor = await isolated.session.get(DomainBridgeCursor, isolated.run_id)
    assert cursor.latest_observed_seq == cursor.ack_seq == -1 and cursor.next_offset == 0
    assert list((await isolated.session.execute(select(DomainEventReceipt))).scalars()) == []


@pytest.mark.asyncio
async def test_failed_write_rolls_back_claim_case_steps_and_tags(isolated, monkeypatch):
    from deeptutor.testlab_backend.repositories.test_case_repo import TestCaseRepository

    async def fail_after_case_write(_self, _test_case_id, _tag):
        raise RuntimeError("injected failure after the case and steps flushed")

    monkeypatch.setattr(TestCaseRepository, "add_tag_to_test_case", fail_after_case_write)
    async with AsyncClient(transport=ASGITransport(app=isolated.app, raise_app_exceptions=False), base_url="http://test") as client:
        body = {
            "protocol": "testlab.provider.v1", "requestId": str(uuid4()), "toolCallId": "call-rollback",
            "idempotencyKey": str(uuid4()), "binding": {key: value for key, value in isolated.binding.items() if key != "protocol"},
            "operation": "testcase.case.create", "arguments": CREATE_ARGS,
        }
        failure = await client.post("/v1/domains/testcase/operations", json=body, headers={"Authorization": f"Bearer {isolated.tokens[PROVIDER_AUDIENCE]}"})
    assert failure.status_code == 500
    async with isolated.session_factory() as db:
        assert (await db.execute(select(TestCase))).scalars().all() == []
        assert (await db.execute(select(TestStep))).scalars().all() == []
        assert (await db.execute(select(TestCaseTag))).scalars().all() == []
        assert (await db.execute(select(DomainOperationCall))).scalars().all() == []

    monkeypatch.undo()
    saved = await post(isolated, "testcase.case.create", CREATE_ARGS)
    assert saved.status_code == 200, saved.text
    # Seed version two in the same control session; the request must lock/read it and reject before tags mutate.
    tc = (await isolated.session.execute(select(TestCase))).scalar_one()
    tc.version = 2
    await isolated.session.commit()
    stale = await post(isolated, "testcase.case.update", {
        "id": saved.json()["testCase"]["id"], "expected_version": 1,
        "name": "Version conflict must not write", "tags": ["never-write"],
    })
    await isolated.session.refresh(tc)
    assert stale.status_code == 409 and tc.name == "Cross-check case" and tc.version == 2
    assert [tag.name for tag in (await isolated.session.execute(select(Tag))).scalars()] == ["smoke"]
    assert len((await isolated.session.execute(select(DomainOperationCall))).scalars().all()) == 1

    # An exception after replacing both association sets rolls back every
    # parent/relation change as well as this request's idempotency claim.
    before = await post(isolated, args={"id": saved.json()["testCase"]["id"]})
    assert before.status_code == 200

    async def fail_after_update_relations(_self, _test_case_id, _tag):
        raise RuntimeError("injected failure after replacing steps and tags")

    monkeypatch.setattr(TestCaseRepository, "add_tag_to_test_case", fail_after_update_relations)
    async with AsyncClient(transport=ASGITransport(app=isolated.app, raise_app_exceptions=False), base_url="http://test") as client:
        failed_update = await client.post("/v1/domains/testcase/operations", json={
            "protocol": "testlab.provider.v1", "requestId": str(uuid4()),
            "toolCallId": "call-update-rollback", "idempotencyKey": str(uuid4()),
            "binding": {key: value for key, value in isolated.binding.items() if key != "protocol"},
            "operation": "testcase.case.update", "arguments": {
                "id": saved.json()["testCase"]["id"], "expected_version": 2,
                "name": "Must roll back", "test_case_steps": [{"step": "Replacement", "result": "Temporary"}],
                "tags": ["never-persist"],
            },
        }, headers={"Authorization": f"Bearer {isolated.tokens[PROVIDER_AUDIENCE]}"})
    assert failed_update.status_code == 500
    monkeypatch.undo()
    preserved = await post(isolated, args={"id": saved.json()["testCase"]["id"]})
    assert preserved.status_code == 200
    assert preserved.json()["testCase"] == before.json()["testCase"]
    assert preserved.json()["testCase"]["steps"] == [{"id": step["id"], "step_number": 1, "action": "Open form", "expected_result": "Form opens"} for step in before.json()["testCase"]["steps"]]
    # Two lookups for preservation evidence are committed; the rejected update adds none.
    assert len((await isolated.session.execute(select(DomainOperationCall))).scalars().all()) == 3
    missing_update = await post(isolated, "testcase.case.update", {
        "id": str(uuid4()), "expected_version": 1, "name": "No hidden exception",
    })
    assert missing_update.status_code == 404 and missing_update.json()["error"]["code"] == "not_found"


@pytest.mark.asyncio
async def test_host_rejects_uncommitted_or_token_mismatched_events_without_watermarks(isolated):
    created, envelope = await create_and_envelope(isolated)
    assert (await receive(isolated, {**envelope, "argument_digest": "0" * 64})).status_code == 409
    assert (await receive(isolated, {**envelope, "toolCallId": "another-call", "rootCallId": "another-call", "correlationId": "another-call"})).status_code == 409
    altered = sample_envelope(isolated, {**created.json()["testCase"], "name": "Not a committed snapshot"}, arguments=CREATE_ARGS)
    assert (await receive(isolated, altered)).status_code == 409

    granted_token = isolated.tokens[BRIDGE_AUDIENCE]
    async with isolated.session_factory() as db:
        grant = (await db.execute(select(DomainRunGrant))).scalar_one()
        other = User(email="forged-principal@example.test", username="forged-principal", password_hash="unused")
        db.add(other)
        await db.flush()
        payload = decode_registered_grant(granted_token, audience=BRIDGE_AUDIENCE, secret_key=SECRET)
        original = dict(payload)
        original["jti"] = payload["jti"].hex
        from jose import jwt
        forged = {key: value for key, value in original.items() if key != "binding"}
        forged["uid"] = forged["sub"] = str(other.id)
        isolated.tokens[BRIDGE_AUDIENCE] = jwt.encode(forged, SECRET, algorithm="HS256")
        assert (await receive(isolated, envelope)).status_code == 403
        await db.rollback()
    cursor = await isolated.session.get(DomainBridgeCursor, isolated.run_id)
    await isolated.session.refresh(cursor)
    assert cursor.latest_observed_seq == cursor.ack_seq == -1 and cursor.next_offset == 0
    assert list((await isolated.session.execute(select(DomainEventReceipt))).scalars()) == []


@pytest.mark.asyncio
async def test_pending_readback_and_commit_failure_have_no_saved_fact(isolated, monkeypatch):
    _, envelope = await create_and_envelope(isolated)
    grant = (await isolated.session.execute(select(DomainRunGrant))).scalar_one()
    key = uuid4()
    lookup_args = {"id": envelope["data"]["testCase"]["id"]}
    isolated.session.add(DomainOperationCall(
        grant_id=grant.id, operation="testcase.case.lookup", idempotency_key=key,
        request_id=uuid4(), tool_call_id="call-pending", canonical_arguments=lookup_args,
        arguments_hash=hashlib.sha256(canonical_bytes(lookup_args)).hexdigest(),
    ))
    await isolated.session.commit()
    pending = await post(isolated, "testcase.case.lookup", lookup_args, idempotencyKey=str(key))
    assert pending.status_code == 200 and pending.json()["outcome"] == "pending"
    assert "testCase" not in pending.json()

    original_commit = AsyncSession.commit
    failed = False

    async def fail_commit_once(session):
        nonlocal failed
        if not failed:
            failed = True
            raise RuntimeError("injected commit failure")
        return await original_commit(session)

    monkeypatch.setattr(AsyncSession, "commit", fail_commit_once)
    async with AsyncClient(transport=ASGITransport(app=isolated.app, raise_app_exceptions=False), base_url="http://test") as client:
        failed_ack = await client.post("/v1/domain-events", content=canonical_bytes(envelope), headers={
            "Authorization": f"Bearer {isolated.tokens[BRIDGE_AUDIENCE]}", "Content-Type": "application/json",
        })
    assert failed_ack.status_code == 500
    async with isolated.session_factory() as db:
        assert list((await db.execute(select(DomainEventReceipt))).scalars().all()) == []
        cursor = await db.get(DomainBridgeCursor, isolated.run_id)
        assert cursor.latest_observed_seq == cursor.ack_seq == -1 and cursor.next_offset == 0
    monkeypatch.undo()
    accepted = await receive(isolated, envelope)
    assert accepted.status_code == 200 and accepted.json()["seq"] == 10
    assert (await receive(isolated, envelope)).json() == accepted.json()


@pytest.mark.asyncio
async def test_real_typescript_tool_provider_and_bridge_cross_check(isolated):
    """Built DSH ToolRuntime and both HTTP clients meet real Python endpoints in one flow."""
    script = r"""
import assert from 'node:assert/strict'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { Context } from '@deepseek-ai/cordis'
import SystemPrompt from '@deepseek-ai/dsh-system-prompt'
import ToolRuntime from '@deepseek-ai/dsh-tools'
import { Session, SessionId } from '@deepseek-ai/dsh-session'
import { ToolCallId } from '@deepseek-ai/dsh-llm'
const config = JSON.parse(process.argv[1])
const entry = subpath => pathToFileURL(resolve('lib', subpath + '.js')).href
const { TestcaseProviderClient } = await import(entry('provider-client'))
const { createDomainEnvelope, parseTestCase, createArgumentsSchema, updateArgumentsSchema } = await import(entry('contracts'))
const { HttpBridgeTransport } = await import(entry('bridge'))
const { createTestcaseTools } = await import(entry('dsh/tools'))
const { SessionBindingRegistry } = await import(entry('runtime'))
const binding = { protocol: 'testlab.runtime.v1', ...config.binding }
const provider = new TestcaseProviderClient({
  endpoint: config.endpoint, requestTimeoutMs: 15000, reconciliationTimeoutMs: 2000, fetch,
  authorize: async () => ({ authorization: 'Bearer ' + config.providerToken }),
})
const ctx = new Context()
await ctx.plugin(SystemPrompt, { personaPrefix: '' })
await ctx.plugin(ToolRuntime)
assert.equal(typeof ctx.tools, 'object')
const bindings = new SessionBindingRegistry()
bindings.register(binding, 'testlab.runtime.v1')
for (const tool of createTestcaseTools({ bindings, provider, now: () => '2026-11-23T00:00:00Z' })) ctx.tools.register(tool)
const agent = { session: Session.create(SessionId(binding.sessionId)) }
async function call(name, args, callId) {
  return ctx.tools.execute({ callId: ToolCallId(callId), name, arguments: args, agent, signal: new AbortController().signal })
}
try {
  const rawCreate = {
    name: 'Real TS to Python', test_case_steps: [{ step: 'Open', result: 'Open succeeds' }], tags: ['cross-runtime'],
    priority: 'medium', status: 'new', case_type: 'functional', automation_status: 'not_automated', template: 'test_case',
  }
  const created = await call('testcase_case_create', rawCreate, 'cross-root-create')
  assert.equal(created.isError, false, JSON.stringify(created.error))
  const normalized = createArgumentsSchema.parse(rawCreate)
  assert.equal(created.value.argument_digest, config.createDigest)
  assert.equal(created.value.rootCallId, 'cross-root-create')
  assert.equal(created.value.argument_digest.length, 64)
  const lookup = await provider.execute(binding, 'testcase.case.lookup', { id: created.value.data.testCase.id }, { callId: 'cross-lookup', rootCallId: 'cross-lookup', signal: new AbortController().signal })
  assert.deepEqual(lookup.testCase, created.value.data.testCase)
  const rawUpdate = { id: created.value.data.testCase.id, expected_version: 1, description: null, test_case_steps: [{ step: 'Replace' }], tags: ['replaced'] }
  const updated = await call('testcase_case_update', rawUpdate, 'cross-root-update')
  assert.equal(updated.isError, false, JSON.stringify(updated.error))
  assert.equal(updated.value.data.testCase.version, 2)
  const parsedUpdate = updateArgumentsSchema.parse(rawUpdate)
  assert.notEqual(updated.value.argument_digest, config.createDigest)
  const failures = []
  const bridge = new HttpBridgeTransport({
    endpoint: config.endpoint, requestTimeoutMs: 15000, fetch,
    authorization: 'Bearer ' + config.bridgeToken, onFailure: message => failures.push(message),
  })
  for (const [index, result] of [created, updated].entries()) {
    const envelope = createDomainEnvelope(result.value, binding.sessionId, 10 + index * 2)
    await bridge.deliver(envelope, new AbortController().signal)
    await bridge.deliver(envelope, new AbortController().signal)
  }
  assert.deepEqual(failures, [])
  console.log(JSON.stringify({
    create: created.value, update: updated.value,
    createRequest: normalized, updateRequest: parsedUpdate,
  }))
} finally {
  await ctx.fiber.dispose()
}
"""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    listener.close()
    import uvicorn
    server = uvicorn.Server(uvicorn.Config(isolated.app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _attempt in range(100):
            if server.started:
                break
            await asyncio.sleep(0.05)
        assert server.started and thread.is_alive()
        raw_create = {
            "name": "Real TS to Python", "test_case_steps": [{"step": "Open", "result": "Open succeeds"}], "tags": ["cross-runtime"],
            "priority": "medium", "status": "new", "case_type": "functional", "automation_status": "not_automated", "template": "test_case",
        }
        canonical_create = CreateArguments.model_validate(raw_create).model_dump(mode="json", exclude_unset=True)
        config = {
            "endpoint": f"http://127.0.0.1:{port}",
            "providerToken": isolated.tokens[PROVIDER_AUDIENCE],
            "bridgeToken": isolated.tokens[BRIDGE_AUDIENCE],
            "binding": {key: value for key, value in isolated.binding.items() if key != "protocol"},
            "createDigest": hashlib.sha256(canonical_bytes(canonical_create)).hexdigest(),
        }
        result = subprocess.run(
            ["D:/Node.js/node.exe", "--input-type=module", "--eval", script, json.dumps(config)], cwd="deeptutor/testlab_backend/dsh_plugins/domains/testcase",
            check=False, capture_output=True, text=True, encoding="utf-8", timeout=60,
        )
        assert result.returncode == 0, result.stderr[-4000:] + result.stdout[-4000:]
        assert result.returncode == 0
    finally:
        server.should_exit = True
        thread.join(timeout=10)
    assert not thread.is_alive()
    # Digest and acknowledgements are checked above by real built clients, not a Python-created envelope.
    assert len((await isolated.session.execute(select(DomainEventReceipt))).scalars().all()) == 2
    cursor = await isolated.session.get(DomainBridgeCursor, isolated.run_id)
    await isolated.session.refresh(cursor)
    assert cursor.latest_observed_seq == cursor.ack_seq == 12 and cursor.next_offset == 0
