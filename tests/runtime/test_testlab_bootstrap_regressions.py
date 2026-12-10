from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote, urlparse

import pytest

from deeptutor.runtime import local_services
from deeptutor.runtime.testlab_env import read_public_env
from scripts import prepare_testlab


def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / ".env"
    monkeypatch.setattr(prepare_testlab, "REPO_ROOT", tmp_path)
    monkeypatch.setenv("TESTLAB_ENV_FILE", str(path))
    monkeypatch.setenv("TESTLAB_ADMIN_PASSWORD", "an-explicit-test-password")
    return path


def test_new_local_deployment_saves_pending_credentials_on_engine_failure(tmp_path, monkeypatch):
    path = config(tmp_path, monkeypatch)
    monkeypatch.setattr(local_services, "docker_run", lambda _args: (_ for _ in ()).throw(local_services.LocalServicesError("Docker unavailable")))
    assert prepare_testlab.main(["--with-local-services", "--skip-python", "--skip-node"]) == 1
    assert path.is_file()
    values = read_public_env(path, {})
    assert values["TESTLAB_PREPARED_SERVICES"] == "pending-local-services-v1"
    assert values["POSTGRES_PASSWORD"]
    assert ":@@" not in values["REDIS_URI"]
    assert "$" not in values["POSTGRES_PASSWORD"] + values["REDIS_URI"]


def test_pending_resume_reuses_persisted_passwords(tmp_path, monkeypatch):
    config(tmp_path, monkeypatch)
    pg_name, redis_name, _ = local_services.service_identity(tmp_path)
    original = {
        "TESTLAB_POSTGRES_CONTAINER": pg_name,
        "TESTLAB_REDIS_CONTAINER": redis_name,
        "TESTLAB_PREPARED_SERVICES": "local-docker-v1",
    }
    supplied = []
    def provision(_root, **kwargs):
        supplied.append(kwargs)
        return original
    monkeypatch.setattr(prepare_testlab, "provision_local_services", provision)
    monkeypatch.setattr(prepare_testlab, "connection_settings", lambda _root: ("sqlite", "redis"))
    assert prepare_testlab.main(["--with-local-services", "--skip-python", "--skip-node"]) == 0
    first = read_public_env(tmp_path / ".env", {})
    assert prepare_testlab.main(["--with-local-services", "--skip-python", "--skip-node"]) == 0
    assert first == read_public_env(tmp_path / ".env", {})
    second_values = dict(supplied[1]["existing"])
    second_values["REDIS_URI"] = supplied[0]["existing"]["REDIS_URI"]
    second_values["POSTGRES_PASSWORD"] = supplied[0]["existing"]["POSTGRES_PASSWORD"]
    assert second_values == supplied[1]["existing"]


class DockerUnavailable(Exception):
    """Raised instead of permitting an unmocked real Docker invocation."""


def test_pending_resume_reuses_persisted_passwords_real_provision(tmp_path, monkeypatch):
    resources = {"containers": set(), "volumes": set(), "runs": []}

    def docker(arguments):
        if arguments[0] in {"container", "volume"}:
            present = arguments[2] in resources["containers" if arguments[0] == "container" else "volumes"]
            if "--format" in arguments and not present:
                return SimpleNamespace(returncode=1, stdout="", stderr="No such object" if arguments[0] == "container" else "No such volume")
            if arguments[0] == "container" and arguments[-1] == "{{.State.Status}}":
                return SimpleNamespace(returncode=0, stdout="running", stderr="")
            return SimpleNamespace(returncode=0, stdout='{"com.deeptutor.managed":"testlab-prepare-v1","com.deeptutor.project-root":"' + str(tmp_path.resolve()).replace("\\", "\\\\") + '"}', stderr="")
        if arguments[:2] == ["volume", "create"]:
            resources["volumes"].add(arguments[-1])
        if arguments[0] == "run":
            resources["containers"].add(arguments[arguments.index("--name") + 1])
            resources["runs"].append(arguments)
        if arguments[0] == "exec":
            return SimpleNamespace(returncode=0, stdout="PONG\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(local_services, "docker_run", docker)
    credentials = []
    for _ in range(2):
        result = local_services.prepare(tmp_path, postgres_password="replace-pg", redis_password="replace-redis", existing=read_public_env(tmp_path / ".env", {}))
        if not (tmp_path / ".env").is_file():
            (tmp_path / ".env").write_text("\n".join(f"{key}={value}" for key, value in result.items()), encoding="utf-8")
        else:
            values = read_public_env(tmp_path / ".env", {})
            values.update(result)
            (tmp_path / ".env").write_text("\n".join(f"{key}={value}" for key, value in values.items()), encoding="utf-8")
        credentials.append((result["POSTGRES_PASSWORD"], result["REDIS_URI"]))
    assert len(resources["runs"]) == 2
    assert credentials[0] == credentials[1]
    assert unquote(urlparse(credentials[0][1]).password) == "redis-password"


def test_create_env_only_is_a_template_stage(tmp_path, monkeypatch):
    path = config(tmp_path, monkeypatch)
    assert prepare_testlab.main(["--create-env", "--skip-python", "--skip-node"]) == 0
    values = read_public_env(path, {})
    assert values["REDIS_URI"] == ""
    assert values["TESTLAB_PREPARED_SERVICES"] == "external-services-v1"
    assert values["AUTH_DISABLED"] == "false"


def test_admin_password_is_piped_not_logged_or_written_to_config(tmp_path, monkeypatch):
    path = config(tmp_path, monkeypatch)
    path.write_text("TESTLAB_PREPARED_SERVICES=local-docker-v1\n", encoding="utf-8")
    submitted = {}
    monkeypatch.setattr(prepare_testlab, "run", lambda command, cwd, **kwargs: submitted.update(kwargs))
    prepare_testlab.initialize_database()
    assert submitted["input_text"] == "an-explicit-test-password\n"
    assert "TESTLAB_ADMIN_PASSWORD" not in path.read_text(encoding="utf-8")


def test_generated_local_passwords_survive_docker_env_rules():
    for _ in range(8):
        value = prepare_testlab.local_password()
        assert len(value) == 64
        assert all(character in "0123456789abcdef" for character in value)


def test_pending_local_service_resume_reuses_original_urls(tmp_path, monkeypatch):
    import json

    monkeypatch.setattr(local_services, "_wait_ready", lambda *_args: None)
    containers = set()
    volumes = set()
    runs = []

    def docker(arguments):
        if arguments[0] in {"container", "volume"}:
            resource = arguments[2]
            if arguments[-1] == "{{.State.Status}}":
                return SimpleNamespace(returncode=0, stdout="running\n", stderr="")
            if resource not in (containers if arguments[0] == "container" else volumes):
                return SimpleNamespace(returncode=1, stdout="", stderr="No such object" if arguments[0] == "container" else "No such volume")
            return SimpleNamespace(returncode=0, stdout=json.dumps({
                "com.deeptutor.managed": "testlab-prepare-v1",
                "com.deeptutor.project-root": str(tmp_path.resolve()),
            }), stderr="")
        if arguments[:2] == ["volume", "create"]:
            volumes.add(arguments[-1])
        if arguments[0] == "run":
            containers.add(arguments[arguments.index("--name") + 1])
            runs.append(arguments)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(local_services, "docker_run", docker)
    snapshots = []
    for attempt in range(2):
        values = read_public_env(tmp_path / ".env", {})
        result = local_services.prepare(
            tmp_path, postgres_password=f"replacement-{attempt}", redis_password=f"replacement-{attempt}", existing=values,
        )
        (tmp_path / ".env").write_text("\n".join(f"{key}={value}" for key, value in result.items()), encoding="utf-8")
        snapshots.append((result["POSTGRES_PASSWORD"], result["REDIS_URI"]))
    assert snapshots[0] == snapshots[1]
    assert len(runs) == 2
    assert unquote(urlparse(snapshots[0][1]).password) == "replacement-0"
    assert snapshots[0][0] == "replacement-0"
    assert "replacement-1" not in str(runs)


def test_invalid_local_port_creates_nothing(tmp_path, monkeypatch):
    path = config(tmp_path, monkeypatch)
    monkeypatch.setenv("TESTLAB_PREPARE_POSTGRES_PORT", "invalid")
    monkeypatch.setattr(prepare_testlab, "provision_local_services", lambda *args, **kwargs: pytest.fail("cannot provision with an invalid port"))
    assert prepare_testlab.main(["--with-local-services", "--skip-python", "--skip-node"]) == 1
    assert not path.exists()


def test_start_hook_does_not_create_or_reset_admin():
    import asyncio
    from deeptutor.testlab_backend import main as backend_main
    original = backend_main.settings.auth_disabled
    backend_main.settings.auth_disabled = False
    try:
        with pytest.raises(RuntimeError, match="不会创建、重置"):
            asyncio.run(backend_main.ensure_default_user())
    finally:
        backend_main.settings.auth_disabled = original
        asyncio.run(backend_main.engine.dispose())


def test_postgres_application_connection_url_encodes_credentials():
    from deeptutor.testlab_backend.config.settings import Settings
    instance = Settings(
        POSTGRES_HOST="::1", POSTGRES_USER="test@user", POSTGRES_PASSWORD="unsafe:value@local", POSTGRES_DB="database/name",
    )
    assert instance.postgres_url == "postgresql+asyncpg://test%40user:unsafe%3Avalue%40local@[::1]:5432/database%2Fname"
    assert instance.postgres_sync_url == "postgresql://test%40user:unsafe%3Avalue%40local@[::1]:5432/database%2Fname"
