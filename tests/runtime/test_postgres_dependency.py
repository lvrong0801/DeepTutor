from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture(autouse=True)
def forbid_unmocked_processes_and_network(monkeypatch):
    def reject(*_args, **_kwargs):
        raise AssertionError("offline dependency test must mock every external operation")

    monkeypatch.setattr(dependency.subprocess, "run", reject)
    monkeypatch.setattr(dependency.socket, "create_connection", reject)
    monkeypatch.setenv("TESTLAB_ENV_FILE", "")

from deeptutor.runtime import postgres_dependency as dependency


TARGET = dependency.PostgresTarget("127.0.0.1", 5432, "ai_test_platform_db")
VALID_CONTAINER = {
    "image": "postgres:16",
    "status": "exited",
    "ports": {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "5432"}]},
    "mounts": [{
        "Type": "volume", "Name": "postgres_data",
        "Destination": "/var/lib/postgresql/data", "RW": True,
    }],
}


def test_public_target_uses_legacy_env_without_disclosing_password(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "POSTGRES_HOST=127.0.0.1\nPOSTGRES_PORT=5432\n"
        "POSTGRES_DB=ai_test_platform_db\nPOSTGRES_PASSWORD=must-not-be-read\n",
        encoding="utf-8",
    )
    assert dependency.configured_target({}, env_file=env_file) == TARGET


def test_already_reachable_postgres_does_not_touch_docker(monkeypatch):
    monkeypatch.setattr(dependency, "postgres_tcp_ready", lambda _target: True)
    monkeypatch.setattr(dependency.shutil, "which", lambda _name: pytest.fail("must not inspect Docker"))
    assert dependency.ensure_postgres(TARGET) == (TARGET, "已可达")


def test_start_verified_existing_container_and_wait(monkeypatch):
    probes = iter([False, False, True])
    monkeypatch.setattr(dependency, "postgres_tcp_ready", lambda _target: next(probes))
    monkeypatch.setattr(dependency, "_inspect_container", lambda _docker, _name: dict(VALID_CONTAINER))
    monkeypatch.setattr(dependency.shutil, "which", lambda _name: "docker")
    monkeypatch.setattr(dependency.time, "sleep", lambda _seconds: None)
    docker = Mock(return_value=SimpleNamespace(returncode=0, stdout="postgres\n", stderr=""))
    monkeypatch.setattr(dependency, "_run_docker", docker)

    target, message = dependency.ensure_postgres(TARGET, timeout_seconds=1)

    assert target == TARGET
    assert "postgres_data 卷" in message
    assert docker.call_args.args[1] == ["start", "postgres"]


@pytest.mark.parametrize("change", [
    {"image": "postgres:17"},
    {"mounts": []},
    {"ports": {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "55432"}]}},
])
def test_refuses_unverified_database_instead_of_replacing_it(monkeypatch, change):
    container = {**VALID_CONTAINER, **change}
    monkeypatch.setattr(dependency, "postgres_tcp_ready", lambda _target: False)
    monkeypatch.setattr(dependency, "_inspect_container", lambda *_args: container)
    monkeypatch.setattr(dependency.shutil, "which", lambda _name: "docker")
    monkeypatch.setattr(dependency, "_run_docker", lambda *_args: pytest.fail("must not start an unknown DB"))
    with pytest.raises(dependency.PostgresDependencyError):
        dependency.ensure_postgres(TARGET)


def test_remote_target_is_never_replaced_with_local_database(monkeypatch):
    monkeypatch.setattr(dependency, "postgres_tcp_ready", lambda _target: False)
    target = dependency.PostgresTarget("10.99.1.10", 5432, "existing")
    with pytest.raises(dependency.PostgresDependencyError, match="不是本机实例"):
        dependency.ensure_postgres(target)


def test_missing_original_container_is_not_recreated(monkeypatch):
    monkeypatch.setattr(dependency, "postgres_tcp_ready", lambda _target: False)
    monkeypatch.setattr(dependency, "_inspect_container", lambda *_args: (_ for _ in ()).throw(
        dependency.PostgresDependencyError("No such object: postgres")
    ))
    monkeypatch.setattr(dependency.shutil, "which", lambda _name: "docker")
    monkeypatch.setattr(dependency, "_run_docker", lambda *_args: pytest.fail("no docker run/create permitted"))
    with pytest.raises(dependency.PostgresDependencyError, match="No such object"):
        dependency.ensure_postgres(TARGET)


@pytest.mark.parametrize("engine_error", [
    "error during connect: pipe not found",
    "failed to connect to the docker API at npipe: pipe not found",
])
def test_engine_restart_retries_same_original_container(monkeypatch, tmp_path: Path, engine_error):
    desktop = tmp_path / "Docker Desktop.exe"
    desktop.write_text("", encoding="ascii")
    monkeypatch.setattr(dependency, "postgres_tcp_ready", lambda _target: False)
    monkeypatch.setattr(dependency.shutil, "which", lambda _name: "docker")
    monkeypatch.setattr(dependency.os, "name", "nt")
    monkeypatch.setattr(dependency.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(dependency.subprocess, "Popen", Mock())
    monkeypatch.setattr(dependency.Path, "is_file", lambda self: self == desktop)
    # Redirect the production executable path to an isolated file.
    # Avoid hard-coding a second install location in test data: redirect the
    # production path construction itself to an isolated executable.
    original_path = dependency.Path

    def fake_path(value):
        return desktop if value == r"D:\Docker\Docker Desktop.exe" else original_path(value)

    monkeypatch.setattr(dependency, "Path", fake_path)
    probes = iter([False, False, True])
    monkeypatch.setattr(dependency, "postgres_tcp_ready", lambda _target: next(probes))
    inspections = [
        dependency.PostgresDependencyError(engine_error),
        dict(VALID_CONTAINER),
    ]

    def inspect(*_args):
        value = inspections.pop(0)
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(dependency, "_inspect_container", inspect)
    docker = Mock(return_value=SimpleNamespace(returncode=0, stdout="postgres", stderr=""))
    monkeypatch.setattr(dependency, "_run_docker", docker)

    dependency.ensure_postgres(TARGET, timeout_seconds=2)

    dependency.subprocess.Popen.assert_called_once_with([str(desktop)], cwd=str(desktop.parent))
    assert docker.call_args.args[1] == ["start", "postgres"]
