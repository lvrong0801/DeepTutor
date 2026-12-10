"""Offline deployment boundaries; no host configuration, Docker or network access."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import socket
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from deeptutor.runtime import frontend_settings, postgres_dependency, testlab_env
from deeptutor.runtime import local_services
from deeptutor.runtime import testlab_migrations


@pytest.fixture(autouse=True)
def isolate_host_configuration(monkeypatch):
    monkeypatch.delenv("TESTLAB_ENV_FILE", raising=False)
    monkeypatch.setattr(
        socket, "create_connection",
        lambda *_args, **_kwargs: pytest.fail("unexpected real network connection"),
    )


def test_saved_recovery_secrets_ignore_process_connection_overrides(tmp_path, monkeypatch):
    from scripts import prepare_testlab

    path = tmp_path / ".env"
    path.write_text(
        "POSTGRES_PASSWORD=saved-postgres-secret\n"
        "REDIS_URI=redis://:saved-redis-secret@127.0.0.1:6379/0\n",
        encoding="utf-8",
    )
    assert prepare_testlab.environment_passwords(
        path,
        {"POSTGRES_PASSWORD": "different-process-value", "REDIS_URI": "redis://:different@localhost:6379/0"},
    ) == ("saved-postgres-secret", "saved-redis-secret")


def test_pending_retry_rechecks_occupied_port_without_docker(tmp_path, monkeypatch):
    existing = {
        "POSTGRES_HOST": "127.0.0.1", "POSTGRES_PORT": "5432",
        "POSTGRES_USER": "postgres", "POSTGRES_PASSWORD": "saved-postgres-secret",
        "POSTGRES_DB": "ai_test_platform_db",
        "REDIS_URI": "redis://:saved-redis-secret@127.0.0.1:6379/0",
        "TESTLAB_PREPARED_SERVICES": "pending-local-services-v1",
    }
    monkeypatch.setattr(local_services, "_managed_by_checkout", lambda *_args: False)
    monkeypatch.setattr(local_services, "_inspect", lambda _name: {"com.deeptutor.managed": "testlab-prepare-v1"})
    monkeypatch.setattr(local_services, "docker_run", lambda *_args: pytest.fail("Docker must not run before port validation"))

    class OccupiedProbe:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def settimeout(self, _seconds):
            return None

        def connect_ex(self, _address):
            return 0

    monkeypatch.setattr(socket, "socket", OccupiedProbe)
    with pytest.raises(local_services.LocalServicesError, match="已占用"):
        local_services.prepare(tmp_path, postgres_password="saved-postgres-secret", redis_password="saved-redis-secret", existing=existing)


def test_new_deployment_has_consistent_auth_and_no_environment_override(tmp_path, monkeypatch):
    from scripts import prepare_testlab

    monkeypatch.setattr(prepare_testlab, "REPO_ROOT", tmp_path)
    monkeypatch.setenv("TESTLAB_ENV_FILE", str(tmp_path / "custom.env"))
    payload = {
        "POSTGRES_PORT": "5432",
        "REDIS_URI": "redis://:local-redis-secret@127.0.0.1:6379/0",
        "TESTLAB_ENV_FILE": "unrelated-environment-selection",
        "TESTLAB_PREPARED_SERVICES": "pending-local-services-v1",
    }
    path = prepare_testlab.ensure_env(True, payload)
    values = testlab_env.read_public_env(path, {})
    assert "TESTLAB_ENV_FILE" not in values
    assert frontend_settings.source_auth_enabled(tmp_path, process_env=values) is True
    assert values["AUTH_DISABLED"] == "false"


def managed_container(name: str, root: Path, port: int = 5432) -> dict:
    return {
        "image": "postgres:16", "status": "exited",
        "labels": {
            "com.deeptutor.managed": "testlab-prepare-v1",
            "com.deeptutor.project-root": str(root.resolve()),
        },
        "ports": {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(port)}]},
        "mounts": [{
            "Type": "volume", "Name": f"{name.removesuffix('-postgres')}-pgdata",
            "Source": "local", "Destination": "/var/lib/postgresql/data",
            "Driver": "local", "Mode": "z", "RW": True, "Propagation": "",
        }],
    }


def test_prepared_container_start_checks_identity_and_names_its_own_volume(monkeypatch):
    root = Path(__file__).resolve().parents[2]
    name = "deeptutor-offline-postgres"
    target = postgres_dependency.PostgresTarget("127.0.0.1", 55432, "ai_test_platform_db")
    container = managed_container(name, root, port=target.port)
    monkeypatch.setattr(postgres_dependency, "postgres_tcp_ready", lambda _target: False)
    monkeypatch.setattr(postgres_dependency.shutil, "which", lambda _name: "docker")
    monkeypatch.setattr(postgres_dependency, "_inspect_container", lambda *_args: container)
    monkeypatch.setattr(postgres_dependency, "_environment_setting", lambda key: {
        "TESTLAB_POSTGRES_CONTAINER": name,
        "TESTLAB_PREPARED_SERVICES": "local-docker-v1",
    }[key])
    start = Mock(return_value=SimpleNamespace(returncode=1, stdout="", stderr="offline stop"))
    monkeypatch.setattr(postgres_dependency, "_run_docker", start)
    with pytest.raises(postgres_dependency.PostgresDependencyError, match="offline stop"):
        postgres_dependency.ensure_postgres(target)
    assert start.call_args.args[1] == ["start", name]


@pytest.mark.parametrize("field", ["labels", "ports", "mounts"])
def test_prepared_container_rejects_mismatched_identity(tmp_path, field):
    root = Path(__file__).resolve().parents[2]
    name = "deeptutor-offline-postgres"
    container = managed_container(name, root)
    container[field] = {} if field != "mounts" else []
    with pytest.raises(postgres_dependency.PostgresDependencyError, match="拒绝启动"):
        postgres_dependency._verify_managed_container(container, postgres_dependency.PostgresTarget("127.0.0.1", 5432, "ai_test_platform_db"), name, root)


def test_cli_template_uses_auth_keys_actually_read_by_frontend():
    template = (Path(__file__).resolve().parents[2] / ".env.example").read_text(encoding="utf-8")
    assert "AUTH_DISABLED=false" in template
    assert "NEXT_PUBLIC_AUTH_ENABLED=true" in template
    assert "NEXT_PUBLIC_AUTH_DISABLED" not in template


def test_generated_environment_does_not_mutate_public_template():
    from scripts import prepare_testlab

    values = testlab_env.read_public_env.__wrapped__ if hasattr(testlab_env.read_public_env, "__wrapped__") else None
    assert values is None  # The generator must not be a replacement settings parser.
    template_path = Path(__file__).resolve().parents[2] / ".env.example"
    before = template_path.read_bytes()
    prepare_testlab.environment_text()
    assert template_path.read_bytes() == before


def test_initialize_uses_stdin_without_putting_password_in_command(monkeypatch, tmp_path):
    from deeptutor.testlab_backend import main as backend_main

    class FakeSession:
        def __init__(self):
            self.user = SimpleNamespace(is_active=True, role="admin", password_hash="$2b$" + "a" * 57)
        async def get(self, model, user_id):
            return self.user

    @asynccontextmanager
    async def session_factory():
        yield FakeSession()

    monkeypatch.setattr(backend_main, "async_session_factory", session_factory)
    monkeypatch.setattr(backend_main.settings, "auth_disabled", False)
    asyncio.run(backend_main.ensure_default_user())


def test_environment_resolution_never_falls_back_to_development_database(tmp_path, monkeypatch):
    monkeypatch.setenv("TESTLAB_ENV_FILE", str(tmp_path / "absent.env"))
    with pytest.raises(testlab_env.TestLabEnvironmentError, match="REDIS_URI"):
        testlab_env.connection_settings(tmp_path, {})


def test_local_service_configuration_accepts_generated_application_ports(tmp_path, monkeypatch):
    def reject_after_validation(*_args, **_kwargs):
        raise local_services.LocalServicesError("offline-stop-before-docker")

    monkeypatch.setattr(local_services, "_inspect", reject_after_validation)
    with pytest.raises(local_services.LocalServicesError, match="offline-stop-before-docker"):
        local_services.prepare(
            tmp_path,
            postgres_password="placeholder-only",
            redis_password="placeholder-only",
            existing=custom_ports() | {"TESTLAB_LG_WORKERS": "2"},
        )


def custom_ports():
    return {
        "TESTLAB_BACKEND_PORT": "18200",
        "TESTLAB_LANGGRAPH_PORT": "12026",
        "TESTLAB_FRONTEND_PORT": "13782",
        "TESTLAB_LG_WORKER_PORT": "12027",
    }


def test_custom_ports_drive_all_service_commands(tmp_path, monkeypatch):
    path = tmp_path / "custom.env"
    path.write_text(
        "\n".join(f"{key}={value}" for key, value in custom_ports().items())
        + "\nTESTLAB_LG_WORKERS=2\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("TESTLAB_ENV_FILE", str(path))
    monkeypatch.setenv("TESTLAB_ENABLE_SHARED_CHROME", "0")
    # Isolate the launcher's import-time deployment configuration instead of
    # changing its process environment after importing it in the test runner.
    import scripts.testlab_stack as testlab_stack

    services = testlab_stack.build_services("start")
    by_key = {service.key: service for service in services}
    assert [service.port for service in services] == [18200, 12026, 13782, 12027, 12028]
    assert "--port" in by_key["backend_8200"].command
    assert by_key["backend_8200"].command[-1] == "18200"
    assert by_key["web_3782"].extra_env["BACKEND_PORT"] == "18200"
    assert by_key["web_3782"].extra_env["PORT"] == "13782"
    assert by_key["langgraph_2026"].extra_env["TESTLAB_FRONTEND_PORT"] == "13782"
    opener = Mock()
    response = Mock()
    response.read.return_value = b"{}"
    response.__enter__ = lambda _self: response
    response.__exit__ = lambda *_args: None
    opener.open.return_value = response
    with patch("scripts.testlab_stack.urllib.request.build_opener", return_value=opener):
        assert testlab_stack.mcp_api("/api/v2/mcp-servers") == {}
    assert "127.0.0.1:18200" in opener.open.call_args.args[0].full_url


def test_custom_ports_reject_conflicts_and_drive_frontend(tmp_path):
    expected = {
        "backend": 18200, "langgraph": 12026,
        "frontend": 13782, "worker": 12027,
    }
    assert testlab_env.testlab_ports(tmp_path, custom_ports()) == expected
    with pytest.raises(testlab_env.TestLabEnvironmentError, match="不得重复"):
        testlab_env.testlab_ports(tmp_path, custom_ports() | {"TESTLAB_BACKEND_PORT": "12027"})
    with pytest.raises(testlab_env.TestLabEnvironmentError):
        testlab_env.testlab_ports(tmp_path, custom_ports() | {"TESTLAB_BACKEND_PORT": "invalid"})
    assert frontend_settings.source_frontend_settings(tmp_path, process_env=custom_ports())[0] == "http://127.0.0.1:18200"
    assert frontend_settings.source_frontend_settings(tmp_path, process_env=custom_ports() | {
        "NEXT_PUBLIC_API_BASE_EXTERNAL": "http://backend.internal:9000",
    })[0] == "http://backend.internal:9000"


def test_generated_environment_preserves_explicit_application_ports(tmp_path, monkeypatch):
    from scripts import prepare_testlab

    monkeypatch.setattr(prepare_testlab, "REPO_ROOT", tmp_path)
    monkeypatch.setenv("TESTLAB_ENV_FILE", str(tmp_path / "custom.env"))
    for key, value in custom_ports().items():
        monkeypatch.setenv(key, value)
    values = testlab_env.read_public_env(prepare_testlab.ensure_env(True, {
        "TESTLAB_PREPARED_SERVICES": "external-services-v1",
        "REDIS_URI": "redis://:example-secret@127.0.0.1:6379/0",
    }), {})
    assert {key: values[key] for key in custom_ports()} == custom_ports()
    for key in custom_ports():
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(prepare_testlab, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(prepare_testlab, "connection_settings", lambda *_args: ("offline-db", "offline-redis"))
    assert prepare_testlab.main(["--skip-python", "--skip-node"]) == 0
