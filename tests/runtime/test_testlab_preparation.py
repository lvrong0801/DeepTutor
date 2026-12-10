"""Deployment preparation safety tests; no Docker or real database is contacted."""
from __future__ import annotations

from pathlib import Path
import subprocess
from urllib.parse import quote

import pytest

from deeptutor.runtime import local_services
from deeptutor.runtime.local_services import LocalServicesError, service_identity
from deeptutor.runtime.testlab_env import connection_settings, read_public_env, testlab_env_file as env_file_for_checkout
from scripts import prepare_testlab


class FakeSocket:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def settimeout(self, timeout):
        pass

    def connect_ex(self, address):
        return 1


def completed(arguments: list[str], code: int = 0, stdout: str = "", stderr: str = ""):
    return subprocess.CompletedProcess(arguments, code, stdout, stderr)


def test_connection_uses_checkout_env_and_quotes_credentials(tmp_path: Path):
    (tmp_path / ".env").write_text(
        "POSTGRES_USER=test@example\nPOSTGRES_PASSWORD='p@ss:word'\nREDIS_URI=redis://localhost:6380/1\n",
        encoding="utf-8",
    )
    postgres, redis = connection_settings(tmp_path, {})
    assert postgres == "postgresql://test%40example:p%40ss%3Aword@127.0.0.1:5432/ai_test_platform_db"
    assert redis == "redis://localhost:6380/1"
    assert env_file_for_checkout(tmp_path, {}) == (tmp_path / ".env").resolve()


def test_connection_requires_redis_and_valid_postgres(tmp_path: Path):
    (tmp_path / ".env").write_text("POSTGRES_URI=mysql://localhost/db\n", encoding="utf-8")
    with pytest.raises(Exception, match="PostgreSQL"):
        connection_settings(tmp_path, {})
    with pytest.raises(Exception, match="REDIS_URI"):
        connection_settings(tmp_path, {"POSTGRES_URI": "postgresql://localhost/db"})


def test_service_identity_is_checkout_scoped(tmp_path: Path):
    pg, redis, volume = service_identity(tmp_path)
    assert pg not in {"postgres", "postgres_data"}
    assert pg.endswith("-postgres") and redis.endswith("-redis")
    assert volume.endswith("-pgdata")
    assert pg != service_identity(tmp_path / "other")[0]


def test_prepare_never_adopts_an_unlabelled_volume(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(local_services, "_volume_labels", lambda name: {})
    with pytest.raises(LocalServicesError, match="拒绝修改或复用"):
        local_services._ensure_volume("foreign-volume", tmp_path)


def test_prepare_creates_only_owned_resources_and_waits(tmp_path: Path, monkeypatch):
    commands: list[list[str]] = []
    containers: dict[str, dict[str, str]] = {}
    volumes: dict[str, dict[str, str]] = {}
    pg, redis, volume = service_identity(tmp_path)

    def fake_docker(arguments: list[str]):
        commands.append(arguments)
        if arguments[:2] == ["container", "inspect"]:
            labels = containers.get(arguments[2])
            if labels is None:
                return completed(arguments, 1, stderr="No such object")
            if arguments[-1] == "{{.State.Status}}":
                return completed(arguments, stdout="running")
            return completed(arguments, stdout=__import__('json').dumps(labels))
        if arguments[:2] == ["volume", "inspect"]:
            labels = volumes.get(arguments[2])
            return completed(arguments, 0 if labels is not None else 1,
                             __import__('json').dumps(labels) if labels else "",
                             "" if labels else "No such volume")
        if arguments[0] == "run" or arguments[0] == "volume" and arguments[1] == "create":
            labels = {k: v for k, v in (arg.split("=", 1) for arg in arguments if arg.startswith("com.deeptutor."))}
            name = arguments[arguments.index("--name") + 1] if arguments[0] == "run" else arguments[-1]
            (containers if arguments[0] == "run" else volumes)[name] = labels
        if arguments[0] == "exec":
            return completed(arguments, stdout="PONG")
        return completed(arguments)

    monkeypatch.setattr(local_services, "docker_run", fake_docker)
    import socket
    monkeypatch.setattr(socket, "socket", lambda: FakeSocket())
    result = local_services.prepare(tmp_path, postgres_password="pg-original", redis_password="redis-original")
    assert result["TESTLAB_POSTGRES_CONTAINER"] == pg
    assert any(command[0] == "exec" for command in commands)
    assert not any(command[0] in {"rm", "rename", "volume"} and "rm" in command for command in commands)

    rerun = local_services.prepare(tmp_path, postgres_password="new-password", redis_password="new-password", existing=result)
    assert rerun["POSTGRES_PASSWORD"] == "pg-original"
    assert rerun["REDIS_URI"] == f"redis://:{quote('redis-original')}@127.0.0.1:6379/0"
    assert not any(command[0] == "run" for command in commands[len(commands):])


def test_prepare_rejects_old_containers_when_configuration_is_missing(tmp_path: Path, monkeypatch):
    pg, _, _ = service_identity(tmp_path)
    monkeypatch.setattr(local_services, "_inspect", lambda name: {"com.deeptutor.managed": "testlab-prepare-v1"} if name == pg else None)
    with pytest.raises(LocalServicesError, match="缺少已保存配置"):
        local_services.prepare(tmp_path, postgres_password="new", redis_password="new")


def test_managed_markers_are_idempotent_and_preserve_configuration(tmp_path: Path):
    path = tmp_path / ".env"
    path.write_text("POSTGRES_PASSWORD=original\nCUSTOM_VALUE=preserve\n", encoding="utf-8")
    values = dict.fromkeys(prepare_testlab.MANAGED_ENV_KEYS, "owned")
    for _ in range(2):
        prepare_testlab.update_managed_markers(path, values, read_public_env(path, {}))
    text = path.read_text(encoding="utf-8")
    assert "POSTGRES_PASSWORD=original" in text
    assert "CUSTOM_VALUE=preserve" in text
    assert text.count("# TestLab deployment ownership") == 1
    assert text.count("TESTLAB_PREPARED_SERVICES=owned") == 1


def test_gitnexus_unsupported_preparation_fails_cleanly(monkeypatch):
    monkeypatch.setattr(prepare_testlab, "REPO_ROOT", Path("/does-not-matter"))
    assert prepare_testlab.main(["--with-gitnexus"]) == 1
