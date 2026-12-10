"""Restore the existing TestLab PostgreSQL dependency without application imports.

The explicit preparation command creates checkout-scoped Docker resources.
This startup check can restore those resources or the deliberately migrated,
already-provisioned ``postgres`` container. It never creates a database,
replaces a container, or reads database credentials.
The backend resolves its connection and credentials from this checkout's
``.env`` or an explicitly supplied ``TESTLAB_ENV_FILE``.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import time
from urllib.parse import unquote, urlparse


DEFAULT_CONTAINER = "postgres"
DEFAULT_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


class PostgresDependencyError(RuntimeError):
    """The configured PostgreSQL is not ready or its provider is not safe to start."""


@dataclass(frozen=True)
class PostgresTarget:
    host: str
    port: int
    database: str

    def __str__(self) -> str:
        return f"{self.host}:{self.port}/{self.database}"


def _environment_value(name: str, env_file: Path, environ: dict[str, str]) -> str:
    """Small dotenv reader for public connection fields, not a second settings store."""
    override = environ.get(name)
    if override is not None and override.strip():
        return override.strip()
    try:
        lines = env_file.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return ""
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[7:].lstrip()
        key, separator, value = stripped.partition("=")
        if separator and key.strip() == name:
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                value = value[1:-1]
            return value.strip()
    return ""


def configured_target(
    environ: dict[str, str] | None = None,
    *,
    env_file: Path | None = None,
) -> PostgresTarget:
    env = dict(os.environ if environ is None else environ)
    file = env_file or Path(env.get("TESTLAB_ENV_FILE") or DEFAULT_ENV_FILE)
    uri = _environment_value("POSTGRES_URI", file, env) or _environment_value(
        "DATABASE_URI", file, env
    )
    parsed = urlparse(uri) if uri else None
    if parsed is not None and parsed.scheme not in {"postgres", "postgresql"}:
        raise PostgresDependencyError("POSTGRES_URI/DATABASE_URI 必须是 PostgreSQL 地址")
    host = _environment_value("POSTGRES_HOST", file, env) or (
        unquote(parsed.hostname) if parsed and parsed.hostname else "127.0.0.1"
    )
    port_text = _environment_value("POSTGRES_PORT", file, env)
    try:
        port = int(port_text or (parsed.port if parsed else None) or 5432)
    except ValueError as exc:
        raise PostgresDependencyError("PostgreSQL 端口不是有效整数") from exc
    if not 1 <= port <= 65535:
        raise PostgresDependencyError("PostgreSQL 端口必须在 1-65535 之间")
    database = _environment_value("POSTGRES_DB", file, env) or (
        unquote(parsed.path.lstrip("/")) if parsed and parsed.path.strip("/") else "ai_test_platform_db"
    )
    return PostgresTarget(host=host, port=port, database=database)


def postgres_tcp_ready(target: PostgresTarget, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((target.host, target.port), timeout=timeout):
            return True
    except OSError:
        return False


def _run_docker(docker: str, arguments: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            [docker, *arguments], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=15, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PostgresDependencyError(f"Docker 命令执行失败: {exc}") from exc


def _inspect_container(docker: str, name: str) -> dict:
    # Select only identity/lifecycle fields: container env and passwords never enter output.
    format_string = (
        '{"image":{{json .Config.Image}},"status":{{json .State.Status}},'
        '"labels":{{json .Config.Labels}},'
        '"ports":{{json .HostConfig.PortBindings}},"mounts":{{json .Mounts}}}'
    )
    result = _run_docker(docker, ["inspect", name, "--format", format_string])
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[-500:]
        raise PostgresDependencyError(
            f"Docker 不可用或容器 {name} 不存在: {detail or 'inspect 失败'}"
        )
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise PostgresDependencyError(f"无法识别 PostgreSQL 容器 {name} 的身份") from exc


def _verify_managed_container(container: dict, target: PostgresTarget, name: str, project_root: Path) -> None:
    """Start only the prepared database whose identity, volume and port all agree."""
    labels = container.get("labels") or {}
    if labels.get("com.deeptutor.managed") != "testlab-prepare-v1":
        raise PostgresDependencyError(f"容器 {name} 缺少部署归属标签；拒绝启动")
    if labels.get("com.deeptutor.project-root") != str(project_root.resolve()):
        raise PostgresDependencyError(f"容器 {name} 属于其他部署目录；拒绝启动")
    expected = {
        "image": "postgres:16",
        "ports": {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(target.port)}]},
    }
    for key, value in expected.items():
        if container.get(key) != value:
            raise PostgresDependencyError(f"容器 {name} 的 {key} 与已保存的部署身份不一致；拒绝启动")
    expected_mount = {
        "Type": "volume", "Name": f"{name.removesuffix('-postgres')}-pgdata",
        "Destination": "/var/lib/postgresql/data", "RW": True,
    }
    if not any(
        all(mount.get(key) == value for key, value in expected_mount.items())
        for mount in container.get("mounts") or []
    ):
        raise PostgresDependencyError(f"容器 {name} 的数据卷与已保存的部署身份不一致；拒绝启动")


def _environment_setting(name: str) -> str:
    return _environment_value(name, Path(os.environ.get("TESTLAB_ENV_FILE") or DEFAULT_ENV_FILE), os.environ)


def _verify_existing_container(container: dict, target: PostgresTarget, name: str) -> None:
    """Prevent a port number from starting an unrelated or newly created database."""
    if container.get("image") != "postgres:16":
        raise PostgresDependencyError(
            f"容器 {name} 镜像不是已核验的 postgres:16；拒绝启动或替换，请人工核对"
        )
    volumes = [
        mount for mount in container.get("mounts") or []
        if mount.get("Type") == "volume"
        and mount.get("Name") == "postgres_data"
        and mount.get("Destination") == "/var/lib/postgresql/data"
        and mount.get("RW") is True
    ]
    if not volumes:
        raise PostgresDependencyError(
            f"容器 {name} 未挂载原 postgres_data 卷；拒绝创建空库或改挂其他目录"
        )
    bindings = (container.get("ports") or {}).get("5432/tcp") or []
    if not any(
        str(binding.get("HostPort") or "") == str(target.port)
        and str(binding.get("HostIp") or "") in {"127.0.0.1", "0.0.0.0", "::"}
        for binding in bindings
    ):
        raise PostgresDependencyError(
            f"容器 {name} 未发布已配置的 {target.host}:{target.port}；拒绝改变端口绑定"
        )


def ensure_postgres(
    target: PostgresTarget | None = None,
    *,
    container_name: str | None = None,
    timeout_seconds: float = 60.0,
) -> tuple[PostgresTarget, str]:
    """Make the configured database reachable, starting only its verified existing provider."""
    target = target or configured_target()
    if postgres_tcp_ready(target):
        return target, "已可达"
    if target.host not in LOCAL_HOSTS:
        raise PostgresDependencyError(
            f"配置的 PostgreSQL {target} 不是本机实例；不会擅自启动本机替代数据库"
        )
    name = container_name or _environment_setting("TESTLAB_POSTGRES_CONTAINER") or DEFAULT_CONTAINER
    managed = (
        _environment_setting("TESTLAB_PREPARED_SERVICES") == "local-docker-v1"
        and name != DEFAULT_CONTAINER
    )
    if name != DEFAULT_CONTAINER and not managed:
        raise PostgresDependencyError("只接管原 postgres 容器或显式标记的本部署隔离容器")
    docker = shutil.which("docker")
    if not docker:
        raise PostgresDependencyError(
            f"PostgreSQL {target} 不可达，且未找到 docker；请先启动原 postgres 容器"
        )
    try:
        container = _inspect_container(docker, name)
    except PostgresDependencyError as exc:
        detail = str(exc)
        if "No such object" in detail:
            raise  # Existing provider has been deleted; never recreate an empty DB.
        engine_unavailable = (
            "error during connect" in detail.lower()
            or "failed to connect to the docker api" in detail.lower()
        )
        if not engine_unavailable:
            raise
        # This is the original deployment's explicit engine, not a new database
        # provisioned by this CLI. Start Docker Desktop and retry the same ID.
        if managed or os.name != "nt":
            raise
        configured_desktop = os.environ.get("TESTLAB_DOCKER_DESKTOP", "").strip()
        candidates = [Path(configured_desktop)] if configured_desktop else []
        if not configured_desktop:
            program_files = os.environ.get("ProgramFiles") or os.environ.get("PROGRAMFILES")
            if program_files:
                candidates.append(
                    Path(program_files) / "Docker" / "Docker" / "Docker Desktop.exe"
                )
        desktop = next((candidate for candidate in candidates if candidate.is_file()), None)
        if desktop is None:
            raise PostgresDependencyError(
                "原 postgres 容器尚未可见，且未找到 Docker Desktop；"
                f"请先手动启动 Docker 后重试；{exc}"
            ) from exc
        subprocess.Popen([str(desktop)], cwd=str(desktop.parent))
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            time.sleep(2)
            try:
                container = _inspect_container(docker, name)
                break
            except PostgresDependencyError:
                if time.monotonic() >= deadline:
                    raise PostgresDependencyError(
                        "Docker Desktop 已请求启动，但原 postgres 容器仍未出现"
                    ) from exc
        else:
            raise PostgresDependencyError("Docker Desktop 启动超时")
    if managed:
        _verify_managed_container(container, target, name, Path(__file__).resolve().parents[2])
    else:
        _verify_existing_container(container, target, name)
    if container.get("status") != "running":
        result = _run_docker(docker, ["start", name])
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()[-500:]
            raise PostgresDependencyError(f"启动现有容器 {name} 失败: {detail or '未知错误'}")
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if postgres_tcp_ready(target):
            volume = f"{name.removesuffix('-postgres')}-pgdata" if managed else "postgres_data"
            return target, f"已启动现有容器 {name}，保留其 {volume} 卷"
        time.sleep(1)
    raise PostgresDependencyError(
        f"PostgreSQL {target} 在 {timeout_seconds:g}s 内未就绪；请查看 docker logs {name}"
    )


__all__ = [
    "PostgresDependencyError",
    "PostgresTarget",
    "configured_target",
    "ensure_postgres",
    "postgres_tcp_ready",
]
