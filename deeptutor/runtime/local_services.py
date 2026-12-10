"""Provision new, deployment-scoped local databases without replacing existing data.

This module is only invoked by the explicit preparation CLI. Regular application
startup never calls it, and it never manages the legacy postgres/postgres_data pair.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess


class LocalServicesError(RuntimeError):
    """A local service cannot be safely provisioned or identified."""


PROTECTED_CONTAINER = "postgres"
PROTECTED_VOLUME = "postgres_data"


def service_identity(project_root: Path) -> tuple[str, str, str]:
    identity = str(project_root.resolve()).replace("/", "\\").rstrip("\\").casefold()
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:12]
    return f"deeptutor-{digest}-postgres", f"deeptutor-{digest}-redis", f"deeptutor-{digest}-pgdata"


def _docker() -> str:
    executable = shutil.which("docker")
    if not executable:
        raise LocalServicesError("未找到 docker；请先安装并手动启动 Docker，再执行本地服务准备")
    return executable


def docker_run(arguments: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [_docker(), *arguments], capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=1800, check=False,
    )


MANAGED_LABEL = "com.deeptutor.managed=testlab-prepare-v1"
ROOT_LABEL = "com.deeptutor.project-root"


def _inspect(container: str) -> dict[str, str] | None:
    result = docker_run(["container", "inspect", container, "--format", "{{json .Config.Labels}}"])
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        if "No such object" in detail or "No such container" in detail:
            return None
        raise LocalServicesError(f"Docker 不可用或无法检查容器 {container}: {detail[-400:]}")
    try:
        labels = json.loads(result.stdout) or {}
    except json.JSONDecodeError as exc:
        raise LocalServicesError(f"无法识别容器 {container} 的部署标签") from exc
    if not isinstance(labels, dict):
        raise LocalServicesError(f"容器 {container} 的部署标签不是对象")
    return labels


def _managed_by_checkout(labels: dict[str, str] | None, project_root: Path, resource: str) -> bool:
    """Return whether a resource is absent; never adopt an unnamed resource."""
    if labels is None:
        return True
    if labels.get("com.deeptutor.managed") != "testlab-prepare-v1":
        raise LocalServicesError(f"资源 {resource} 不是本准备命令创建的，拒绝修改或复用")
    if labels.get(ROOT_LABEL) != str(project_root.resolve()):
        raise LocalServicesError(f"资源 {resource} 属于另一个部署目录，拒绝修改或复用")
    return False


def _volume_labels(volume: str) -> dict[str, str] | None:
    result = docker_run(["volume", "inspect", volume, "--format", "{{json .Labels}}"])
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        if "no such volume" in detail.casefold():
            return None
        raise LocalServicesError(f"Docker 不可用或无法检查数据卷 {volume}: {detail[-400:]}")
    try:
        return json.loads(result.stdout) or {}
    except json.JSONDecodeError as exc:
        raise LocalServicesError(f"无法识别数据卷 {volume} 的部署标签") from exc


def _ensure_volume(volume: str, project_root: Path) -> None:
    missing = _managed_by_checkout(_volume_labels(volume), project_root, volume)
    if missing:
        _run_checked([
            "volume", "create", "--label", MANAGED_LABEL,
            "--label", f"{ROOT_LABEL}={project_root.resolve()}", volume,
        ])


def _wait_ready(container: str, kind: str, password: str) -> None:
    """Readiness is observed through the service CLI, never inferred from a running PID."""
    import time
    deadline = time.monotonic() + 90
    command = (
        ["exec", container, "pg_isready", "-U", "postgres", "-d", "ai_test_platform_db"]
        if kind == "postgres"
        else ["exec", container, "redis-cli", "-a", password, "--no-auth-warning", "ping"]
    )
    while True:
        result = docker_run(command)
        if result.returncode == 0 and (kind == "postgres" or result.stdout.strip() == "PONG"):
            return
        if time.monotonic() >= deadline:
            raise LocalServicesError(f"{container} 尚未就绪；保留现有容器和数据，请检查日志后重试")
        time.sleep(1)


def _run_checked(arguments: list[str]) -> None:
    result = docker_run(arguments)
    if result.returncode != 0:
        raise LocalServicesError(f"Docker 命令失败: {(result.stderr or result.stdout).strip()[-400:]}")


def prepare(
    project_root: Path, *,
    postgres_password: str, redis_password: str,
    existing: dict[str, str] | None = None,
) -> dict[str, str]:
    """Create resources once; on a rerun use only this checkout's saved settings.

    This function never rotates a password. Reusing an existing container with a
    new password is a hard error rather than an implicit recovery action.
    """
    import socket
    from urllib.parse import quote, unquote, urlparse

    if not postgres_password or not redis_password or any(c.isspace() for c in postgres_password + redis_password):
        raise LocalServicesError("本地数据库口令不能为空或包含空白字符")
    pg_name, redis_name, volume = service_identity(project_root)
    redis_volume = f"{redis_name}-data"
    if {pg_name, redis_name, volume, redis_volume} & {PROTECTED_CONTAINER, PROTECTED_VOLUME}:
        raise LocalServicesError("内部命名错误：拒绝接触原始数据容器或卷")
    existing = existing or {}
    saved_pg_name = existing.get("TESTLAB_POSTGRES_CONTAINER")
    saved_redis_name = existing.get("TESTLAB_REDIS_CONTAINER")
    if any(name in {PROTECTED_CONTAINER, "postgres"} for name in (saved_pg_name, saved_redis_name)):
        raise LocalServicesError("配置指向原有 postgres 容器；显式准备不会接管它")
    bound = existing.get("TESTLAB_PREPARED_SERVICES") == "local-docker-v1"
    pending = existing.get("TESTLAB_PREPARED_SERVICES") == "pending-local-services-v1"
    if not existing.keys() <= {
        "AUTH_DISABLED", "AUTH_ENABLED", "DEBUG", "NEXT_PUBLIC_AUTH_ENABLED",
        "NEXT_PUBLIC_AUTH_DISABLED", "DEEPTUTOR_AUTH_ENABLED",
        "SECRET_KEY", "POSTGRES_HOST", "POSTGRES_PORT", "POSTGRES_USER",
        "POSTGRES_PASSWORD", "POSTGRES_DB", "REDIS_URI", "TESTLAB_ENV_FILE",
        "TESTLAB_POSTGRES_CONTAINER", "TESTLAB_REDIS_CONTAINER",
        "TESTLAB_PREPARED_SERVICES", "TESTLAB_LG_WORKERS",
        "TESTLAB_BACKEND_PORT", "TESTLAB_LANGGRAPH_PORT",
        "TESTLAB_FRONTEND_PORT", "TESTLAB_LG_WORKER_PORT",
        "GITNEXUS_ACCEPT_NONCOMMERCIAL",
        "LANGSMITH_API_KEY", "LANGGRAPH_CLOUD_LICENSE_KEY",
    }:
        raise LocalServicesError("该配置不是本准备器创建的待部署配置；拒绝覆盖或接管")
    if not bound and not pending and any(existing.get(key) for key in (
        "TESTLAB_POSTGRES_CONTAINER", "TESTLAB_REDIS_CONTAINER", "TESTLAB_PREPARED_SERVICES",
    )):
        raise LocalServicesError("配置不是可恢复的本地服务部署；拒绝覆盖")
    if bound and saved_pg_name != pg_name:
        raise LocalServicesError("配置的 PostgreSQL 容器不属于本部署目录，拒绝修改")
    if pending and saved_pg_name not in (None, "", pg_name):
        raise LocalServicesError("待完成的 PostgreSQL 容器名称不属于本部署，拒绝修改")
    if (bound or pending) and saved_redis_name not in (None, "", redis_name):
        raise LocalServicesError("配置的 Redis 容器不属于本部署目录，拒绝修改")
    containers = {name: _inspect(name) for name in (pg_name, redis_name)}
    created_before = any(labels is not None for labels in containers.values())
    # Labels are part of recovery, not a report to trust merely because a name matches.
    for name, labels in containers.items():
        missing = _managed_by_checkout(labels, project_root, name)
        if bound and missing:
            raise LocalServicesError("绑定配置与现存容器不完整；不做部分重建，请人工核对容器与配置")
    if created_before and not existing:
        raise LocalServicesError("本部署已有容器但缺少已保存配置；请恢复其原始 .env 后重试")
    if bound:
        expected = {
            "POSTGRES_HOST": "127.0.0.1", "POSTGRES_USER": "postgres",
            "POSTGRES_DB": "ai_test_platform_db", "TESTLAB_POSTGRES_CONTAINER": pg_name,
        }
        for key, value in expected.items():
            if existing.get(key) != value:
                raise LocalServicesError(f"已保存配置 {key} 与本部署的隔离服务不一致，拒绝修改")
        for key in ("POSTGRES_PORT", "POSTGRES_PASSWORD", "REDIS_URI"):
            if not existing.get(key):
                raise LocalServicesError(f"已保存配置缺 {key}；不会生成新配置或新口令覆盖")
        redis = urlparse(existing.get("REDIS_URI", ""))
        if (
            redis.scheme != "redis" or redis.hostname != "127.0.0.1"
            or not redis.password or redis.username not in {None, ""} or redis.path != "/0"
        ):
            raise LocalServicesError("已保存 REDIS_URI 不是本部署的隔离 Redis；拒绝修改")
        postgres_password = existing["POSTGRES_PASSWORD"]
        redis_password = unquote(redis.password)
        pg_port = existing.get("POSTGRES_PORT", "")
        redis_port = str(redis.port or "")
    elif pending:
        # A previous attempt saved credentials before creating Docker resources.
        # Reuse exactly those credentials; a failed later stage is recoverable.
        for key in ("POSTGRES_HOST", "POSTGRES_PORT", "POSTGRES_USER", "POSTGRES_DB", "POSTGRES_PASSWORD", "REDIS_URI"):
            if not existing.get(key):
                raise LocalServicesError(f"待完成的配置缺 {key}；请恢复原值后重试，不会隐式换口令")
        if (existing["POSTGRES_HOST"], existing["POSTGRES_USER"], existing["POSTGRES_DB"]) != (
            "127.0.0.1", "postgres", "ai_test_platform_db",
        ):
            raise LocalServicesError("待完成的配置不是本部署的隔离 PostgreSQL；拒绝覆盖")
        redis = urlparse(existing["REDIS_URI"])
        if (
            redis.scheme != "redis" or redis.hostname != "127.0.0.1"
            or not redis.password or redis.username not in {None, ""} or redis.path != "/0"
        ):
            raise LocalServicesError("待完成的 REDIS_URI 无效或为外部实例；拒绝修改")
        postgres_password = existing["POSTGRES_PASSWORD"]
        redis_password = unquote(redis.password)
        pg_port = existing["POSTGRES_PORT"]
        redis_port = str(redis.port or "")
        if created_before:
            # Both containers were created in the earlier attempt. Preserve their
            # original host ports; switching to unrelated free ports would break
            # the resource/configuration ownership contract.
            ports = {}
            for kind, name in (("PostgreSQL", pg_name), ("Redis", redis_name)):
                details = docker_run(["container", "inspect", name])
                if details.returncode != 0:
                    raise LocalServicesError(f"无法读取原隔离 {kind} 容器的端口绑定")
                container_port = "5432/tcp" if kind == "PostgreSQL" else "6379/tcp"
                expected_image = "postgres:16" if kind == "PostgreSQL" else "redis:7-alpine"
                expected_volume = volume if kind == "PostgreSQL" else redis_volume
                destination = "/var/lib/postgresql/data" if kind == "PostgreSQL" else "/data"
                try:
                    payload = json.loads(details.stdout)[0]
                    bindings = payload["NetworkSettings"]["Ports"][container_port]
                    binding = bindings[0]
                    mounts = payload["Mounts"]
                    if (
                        len(bindings) != 1 or binding["HostIp"] != "127.0.0.1"
                        or not binding["HostPort"].isdecimal()
                        or payload["Config"]["Image"] != expected_image
                        or len(mounts) != 1 or mounts[0].get("Type") != "volume"
                        or mounts[0].get("Name") != expected_volume
                        or mounts[0].get("Destination") != destination
                        or mounts[0].get("RW") is not True
                    ):
                        raise ValueError("unexpected resource identity")
                    ports[kind] = binding["HostPort"]
                except (ValueError, TypeError, KeyError, IndexError) as exc:
                    raise LocalServicesError(f"原隔离 {kind} 容器不符合准备器的镜像、卷和唯一本机端口合同；拒绝接管") from exc
            pg_port, redis_port = ports["PostgreSQL"], ports["Redis"]
    else:
        for key in ("POSTGRES_PASSWORD", "REDIS_URI"):
            if existing.get(key):
                raise LocalServicesError(f"未绑定的配置已包含 {key}；请明确这是待完成的新部署，拒绝覆盖")
        pg_port = os.environ.get("TESTLAB_PREPARE_POSTGRES_PORT", "5432")
        redis_port = os.environ.get("TESTLAB_PREPARE_REDIS_PORT", "6379")
    for name, port in (("PostgreSQL", pg_port), ("Redis", redis_port)):
        if not port.isdecimal() or not 1 <= int(port) <= 65535:
            raise LocalServicesError(f"{name} 的端口无效")
        if not bound and not (pending and created_before):
            # Pending after a first container create still must not steal a
            # port now used by another local process. It probes, never binds.
            with socket.socket() as probe:
                probe.settimeout(0.5)
                if probe.connect_ex(("127.0.0.1", int(port))) == 0:
                    raise LocalServicesError(f"127.0.0.1:{port} 已占用；请通过对应 TESTLAB_PREPARE_*_PORT 选择空闲端口")

    for name in (volume, redis_volume):
        _ensure_volume(name, project_root)
    if _inspect(pg_name) is None:
        _run_checked([
            "run", "-d", "--name", pg_name, "--label", MANAGED_LABEL,
            "--label", f"{ROOT_LABEL}={project_root.resolve()}",
            "-e", "POSTGRES_DB=ai_test_platform_db", "-e", f"POSTGRES_PASSWORD={postgres_password}",
            "-v", f"{volume}:/var/lib/postgresql/data", "-p", f"127.0.0.1:{pg_port}:5432", "postgres:16",
        ])
    elif _inspect_state(pg_name) != "running":
        _run_checked(["start", pg_name])
    if _inspect(redis_name) is None:
        _run_checked([
            "run", "-d", "--name", redis_name, "--label", MANAGED_LABEL,
            "--label", f"{ROOT_LABEL}={project_root.resolve()}", "-v", f"{redis_volume}:/data",
            "-p", f"127.0.0.1:{redis_port}:6379", "redis:7-alpine",
            "redis-server", "--appendonly", "yes", "--requirepass", redis_password,
        ])
    elif _inspect_state(redis_name) != "running":
        _run_checked(["start", redis_name])
    _wait_ready(pg_name, "postgres", postgres_password)
    _wait_ready(redis_name, "redis", redis_password)
    return {
        "POSTGRES_HOST": "127.0.0.1", "POSTGRES_PORT": pg_port,
        "POSTGRES_USER": "postgres", "POSTGRES_PASSWORD": postgres_password,
        "POSTGRES_DB": "ai_test_platform_db",
        "REDIS_URI": f"redis://:{quote(redis_password, safe='')}@127.0.0.1:{redis_port}/0",
        "TESTLAB_POSTGRES_CONTAINER": pg_name, "TESTLAB_REDIS_CONTAINER": redis_name,
        "TESTLAB_PREPARED_SERVICES": "local-docker-v1",
    }


def _inspect_state(container: str) -> str:
    result = docker_run(["container", "inspect", container, "--format", "{{.State.Status}}"])
    if result.returncode != 0:
        raise LocalServicesError(f"无法识别容器 {container} 的运行状态")
    return result.stdout.strip()


__all__ = ["LocalServicesError", "prepare", "service_identity"]
