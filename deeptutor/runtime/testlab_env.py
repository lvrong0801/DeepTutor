"""Checkout-local TestLab environment resolution without application dependencies."""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import quote, urlparse


__test__ = False


class TestLabEnvironmentError(RuntimeError):
    """A required persistent-service setting is absent or invalid."""


# Public, per-checkout service addresses. Stable service keys remain unchanged
# so existing process records stop/restart only their own default-port services.
TESTLAB_PORT_KEYS = (
    ("backend", "TESTLAB_BACKEND_PORT", 8200),
    ("langgraph", "TESTLAB_LANGGRAPH_PORT", 2026),
    ("frontend", "TESTLAB_FRONTEND_PORT", 3782),
    ("worker", "TESTLAB_LG_WORKER_PORT", 2027),
)


def testlab_ports(
    project_root: Path, environ: dict[str, str] | None = None,
) -> dict[str, int]:
    values = read_public_env(testlab_env_file(project_root, environ), environ)
    selected: dict[str, int] = {}
    for name, key, default in TESTLAB_PORT_KEYS:
        raw = (values.get(key) or str(default)).strip()
        if not raw.isdecimal() or not 1 <= int(raw) <= 65535:
            raise TestLabEnvironmentError(f"{key} 必须是 1–65535 的端口，当前值无效")
        selected[name] = int(raw)
    if len(set(selected.values())) != len(selected):
        raise TestLabEnvironmentError("TestLab 的 backend、LangGraph、frontend 和 worker 端口不得重复")
    return selected


def testlab_env_file(project_root: Path, environ: dict[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    return Path(env.get("TESTLAB_ENV_FILE") or project_root / ".env").expanduser().resolve()


def read_public_env(path: Path, environ: dict[str, str] | None = None) -> dict[str, str]:
    """Read settings needed by the bootstrap, without logging secret values."""
    result: dict[str, str] = {}
    lines: list[str] = []
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise TestLabEnvironmentError(f"无法读取 TestLab 配置文件 {path}: {exc}") from exc
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[7:].lstrip()
        key, separator, value = stripped.partition("=")
        if separator and key.strip():
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                value = value[1:-1]
            result[key.strip()] = value
    for key, value in (os.environ if environ is None else environ).items():
        if value.strip():
            result[key] = value.strip()
    return result


def connection_settings(
    project_root: Path, environ: dict[str, str] | None = None,
) -> tuple[str, str]:
    values = read_public_env(testlab_env_file(project_root, environ), environ)
    host = values.get("POSTGRES_HOST", "127.0.0.1")
    port = values.get("POSTGRES_PORT", "5432")
    user = values.get("POSTGRES_USER", "postgres")
    password = values.get("POSTGRES_PASSWORD", "postgres")
    database = values.get("POSTGRES_DB", "ai_test_platform_db")
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    postgres = values.get("POSTGRES_URI") or values.get("DATABASE_URI") or (
        f"postgresql://{quote(user, safe='')}:{quote(password, safe='')}"
        f"@{host}:{port}/{quote(database, safe='')}"
    )
    parsed = urlparse(postgres)
    normalized = parsed._replace(scheme="postgresql").geturl()
    if parsed.scheme not in {"postgres", "postgresql", "postgresql+psycopg"}:
        raise TestLabEnvironmentError("POSTGRES_URI/DATABASE_URI 必须是 PostgreSQL 连接地址")
    if not parsed.hostname or not parsed.path.strip("/"):
        raise TestLabEnvironmentError("PostgreSQL 地址必须包含主机和数据库名")
    try:
        parsed.port
    except ValueError as exc:
        raise TestLabEnvironmentError("PostgreSQL 地址端口无效") from exc
    redis = values.get("REDIS_URI", "").strip()
    if not redis:
        raise TestLabEnvironmentError(
            f"缺少 REDIS_URI，请在 {testlab_env_file(project_root, environ)} 中配置；"
            "或显式执行 python scripts/testlab_stack.py prepare --with-local-services"
        )
    if urlparse(redis).scheme not in {"redis", "rediss"}:
        raise TestLabEnvironmentError("REDIS_URI 必须是以 redis:// 或 rediss:// 开头的完整地址")
    return normalized, redis


__all__ = [
    "TESTLAB_PORT_KEYS", "TestLabEnvironmentError",
    "connection_settings", "read_public_env", "testlab_env_file", "testlab_ports",
]
