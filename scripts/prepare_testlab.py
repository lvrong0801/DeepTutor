#!/usr/bin/env python3
"""Prepare a checkout explicitly; never overwrite configuration or adopt old data."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import secrets
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from deeptutor.runtime.local_services import LocalServicesError
from deeptutor.runtime.local_services import prepare as provision_local_services
from deeptutor.runtime.testlab_env import (
    TESTLAB_PORT_KEYS, connection_settings, read_public_env, testlab_env_file,
    testlab_ports,
)

MANAGED_ENV_KEYS = ("TESTLAB_POSTGRES_CONTAINER", "TESTLAB_REDIS_CONTAINER", "TESTLAB_PREPARED_SERVICES")


def update_managed_markers(path: Path, values: dict[str, str], original: dict[str, str] | None = None) -> None:
    """Merge only ownership keys; retain every unrelated line and its quoting."""
    original = read_public_env(path, {}) if original is None else original
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    start, end = len(lines), len(lines)
    for index, line in enumerate(lines):
        if line == "# TestLab deployment ownership (managed by prepare)":
            start = index
            end = index + 1
            while end < len(lines) and (not lines[end].strip() or lines[end].split("=", 1)[0] in MANAGED_ENV_KEYS):
                end += 1
            break
    completing_pending = original.get("TESTLAB_PREPARED_SERVICES") == "pending-local-services-v1"
    for key in MANAGED_ENV_KEYS:
        if completing_pending and key == "TESTLAB_PREPARED_SERVICES" and values.get(key) == "local-docker-v1":
            continue
        if not values.get(key) or not original.get(key):
            continue
        if original[key] != values[key]:
            raise PreparationError(f"{key} 已指向其他部署；无法原子复用配置，已拒绝更新")
    block = ["# TestLab deployment ownership (managed by prepare)"]
    block += [f"{key}={values.get(key) or original.get(key, '')}" for key in MANAGED_ENV_KEYS]
    unchanged = {
        key: value for key, value in values.items() if key not in MANAGED_ENV_KEYS
    }
    ports = {
        key: original[key]
        for key in ("POSTGRES_HOST", "POSTGRES_PORT", "POSTGRES_USER", "POSTGRES_DB", "REDIS_URI")
        if unchanged.get(key, original.get(key, "")) != original.get(key, "")
    }
    if ports and original.get("TESTLAB_PREPARED_SERVICES") != "pending-local-services-v1":
        raise PreparationError("已绑定配置的数据库端点不能被准备命令改写；拒绝更新")
    replacements = {
        **{key: value for key, value in unchanged.items() if key.startswith("TESTLAB_")},
        **ports,
    }
    replaced: set[str] = set()
    for index in range(start):
        stripped = lines[index].strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, separator, _ = stripped.partition("=")
        key = key.strip().removeprefix("export ").strip()
        if separator and key in replacements:
            lines[index] = f"{key}={replacements[key]}"
            replaced.add(key)
    # Preserve all comments and unrelated settings, including quotes. Only
    # explicitly requested pending port overrides may introduce new TESTLAB_ keys.
    missing_replacements = set(replacements) - replaced
    new_lines = lines[:start] + ([""] if start and lines[start - 1].strip() else []) + block
    new_lines += [f"{key}={replacements[key]}" for key in sorted(missing_replacements)] + lines[end:]
    temporary = path.with_name(path.name + ".prepare-partial")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as output:
            output.write("\n".join(new_lines) + "\n")
        temporary.replace(path)
    finally:
        if temporary.exists():
            temporary.unlink()


class PreparationError(RuntimeError):
    """Preparation cannot safely continue."""


def run(command: list[str], cwd: Path, *, input_text: str | None = None) -> None:
    env = dict(os.environ, TEMP=str(REPO_ROOT / "data" / "tmp"), TMP=str(REPO_ROOT / "data" / "tmp"), DEEPTUTOR_SOURCE_ROOT=str(REPO_ROOT))
    Path(env["TEMP"]).mkdir(parents=True, exist_ok=True)
    result = subprocess.run(command, cwd=cwd, env=env, input=input_text, text=input_text is not None, check=False)
    if result.returncode != 0:
        raise PreparationError(f"命令失败（退出码 {result.returncode}）: {command[0]}；未宣称本阶段完成")


def project_python(create: bool) -> Path:
    candidate = REPO_ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if candidate.is_file():
        return candidate
    if not create:
        return Path(sys.executable)
    if not (3, 11) <= sys.version_info[:2] < (3, 14):
        raise PreparationError("请使用 Python 3.11、3.12 或 3.13 创建 TestLab 的 .venv")
    temporary = REPO_ROOT / "data" / "tmp"
    temporary.mkdir(parents=True, exist_ok=True)
    creation_env = dict(os.environ, TEMP=str(temporary), TMP=str(temporary))
    result = subprocess.run(
        [sys.executable, "-m", "venv", str(REPO_ROOT / ".venv")],
        cwd=REPO_ROOT, env=creation_env, check=False,
    )
    if result.returncode != 0:
        raise PreparationError("Python 虚拟环境创建失败；请检查输出，不会沿用开发机环境代替")
    if not candidate.is_file():
        raise PreparationError("Python 虚拟环境创建后解释器仍不可见")
    return candidate


def local_port(value: str, label: str) -> str:
    if not value.isdecimal() or not 1 <= int(value) <= 65535:
        raise PreparationError(f"{label} 端口无效；不会创建配置或容器")
    return value


def local_password() -> str:
    # Docker Compose-style environment interpolation must not change credentials.
    # Hex also keeps dotenv and Redis-URI serialization unambiguous.
    return secrets.token_hex(32)


def environment_text(local_values: dict[str, str] | None = None) -> str:
    local = local_values or {}
    password = local.get("POSTGRES_PASSWORD") or local_password()
    values = {
        "DEBUG": "false",
        # Explicit alignment avoids Pydantic Settings' env-disabledPrefix
        # and public frontend variables selecting different values.
        "AUTH_ENABLED": "true",
        "DEEPTUTOR_AUTH_ENABLED": "true",
        "NEXT_PUBLIC_AUTH_ENABLED": "true",
        "AUTH_DISABLED": "false",
        "NEXT_PUBLIC_AUTH_DISABLED": "false",
        "SECRET_KEY": secrets.token_urlsafe(48),
        "POSTGRES_HOST": local.get("POSTGRES_HOST", "127.0.0.1"),
        "POSTGRES_PORT": local.get("POSTGRES_PORT", "5432"),
        "POSTGRES_USER": local.get("POSTGRES_USER", "postgres"),
        "POSTGRES_PASSWORD": password,
        "POSTGRES_DB": local.get("POSTGRES_DB", "ai_test_platform_db"),
        "REDIS_URI": local.get("REDIS_URI", ""),
        **{
            key: local.get(key) or os.environ.get(key) or str(default)
            for _, key, default in TESTLAB_PORT_KEYS
        },
        **{key: value for key, value in local.items() if key.startswith("TESTLAB_") and key != "TESTLAB_ENV_FILE"},
        "GITNEXUS_ACCEPT_NONCOMMERCIAL": "false",
        "LANGSMITH_API_KEY": "",
        "LANGGRAPH_CLOUD_LICENSE_KEY": "",
    }
    header = """# Generated locally by scripts/testlab_stack.py prepare. Do not commit this file.
# Keep this file private: it contains local database credentials and a JWT secret.
# For an existing deployment, preserve its working authentication settings when migrating.
# Configure model providers through the UI; no provider secret is written by this command.
"""
    return header + "".join(f"{key}={value}\n" for key, value in values.items())


def stored_values(path: Path) -> dict[str, str]:
    return read_public_env(path, {})


def environment_passwords(path: Path, environ: dict[str, str] | None = None) -> tuple[str, str]:
    from urllib.parse import unquote, urlparse
    # Recovery must use exactly the artifact which owns existing Docker resources.
    # Process-level connection overrides belong to ordinary application startup,
    # not to provisioning: silently using them would rotate credentials on disk.
    saved = stored_values(path)
    redis = urlparse(saved.get("REDIS_URI", ""))
    return saved.get("POSTGRES_PASSWORD", ""), unquote(redis.password or "")


def ensure_env(create: bool, local_values: dict[str, str] | None) -> Path:
    path = testlab_env_file(REPO_ROOT)
    if not create:
        if not path.is_file():
            raise PreparationError(f"缺少 {path}；配置不会被隐式创建，请先执行 prepare --create-env")
        return path
    if path.exists():
        if not local_values:
            raise PreparationError(f"配置已存在：{path}；prepare 不会覆盖，请人工核对后复用")
        update_managed_markers(path, local_values)
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation prevents two preparers from replacing each other's secrets.
    with path.open("x", encoding="utf-8", newline="\n") as output:
        output.write(environment_text(local_values))
    if os.name != "nt":
        path.chmod(0o600)
    return path


def initialize_database() -> None:
    env_path = testlab_env_file(REPO_ROOT)
    values = read_public_env(env_path, {})
    if values.get("TESTLAB_PREPARED_SERVICES") != "local-docker-v1":
        raise PreparationError("只允许显式标记为本部署 PostgreSQL 的空库初始化；不会接管其他数据库")
    from deeptutor.runtime.source_python import source_python_command
    password = os.environ.get("TESTLAB_ADMIN_PASSWORD", "")
    if len(password) < 12:
        raise PreparationError("请显式设置 TESTLAB_ADMIN_PASSWORD（至少 12 字符）用于 --initialize；不会写入配置或日志")
    run(source_python_command(
        REPO_ROOT, [str(REPO_ROOT / "scripts" / "migrate_testlab.py"), "--initialize", "--password-stdin"],
    ), REPO_ROOT, input_text=password + "\n")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--create-env", action="store_true", help="原子创建当前检出的 .env；已有配置绝不覆盖")
    parser.add_argument("--with-local-services", action="store_true", help="显式创建本检出的 PostgreSQL/Redis 容器和数据卷")
    parser.add_argument("--initialize", action="store_true", help="只对已标记的新隔离数据库建基线并执行迁移")
    parser.add_argument("--with-gitnexus", action="store_true", help="预留：GitNexus 独立许可准备（当前不支持）")
    parser.add_argument("--accept-gitnexus-noncommercial", action="store_true")
    parser.add_argument("--skip-python", action="store_true")
    parser.add_argument("--skip-node", action="store_true")
    parser.add_argument("--skip-frontend-build", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    env_path = testlab_env_file(REPO_ROOT)
    new_environment = args.create_env or args.with_local_services
    try:
        # Reject collisions before creating resources. Explicit application
        # ports validate a new checkout, but never rewrite bound database settings.
        public_overrides = {
            key: os.environ[key]
            for key in {key for _, key, _ in TESTLAB_PORT_KEYS} | {"TESTLAB_LG_WORKERS"}
            if key in os.environ
        }
        selected_config = (
            env_path if env_path.is_file() or args.with_local_services
            else REPO_ROOT / ".env.example"
        )
        ports = testlab_ports(selected_config, public_overrides)
        raw_worker_count = read_public_env(selected_config, public_overrides).get("TESTLAB_LG_WORKERS", "2")
        try:
            worker_count = int(raw_worker_count)
        except ValueError as exc:
            raise PreparationError("TESTLAB_LG_WORKERS 必须是 0、1 或 2") from exc
        if worker_count not in {0, 1, 2}:
            raise PreparationError("TESTLAB_LG_WORKERS 当前仅支持 0、1、2 个 worker")
        if worker_count and (
            ports["worker"] + worker_count - 1 > 65535
            or any(ports["worker"] + index in {
                ports["backend"], ports["langgraph"], ports["frontend"],
            } for index in range(worker_count))
        ):
            raise PreparationError("worker 健康端口越界或与其他 TestLab 服务重复")
        if not new_environment and not env_path.is_file():
            raise PreparationError("缺少 .env；首次部署请使用 --with-local-services，或先 --create-env 再填写 PG/Redis")
        # Provisioning consumes this artifact only, not arbitrary host/tool
        # environment keys. Ordinary startup still supports process overrides.
        values = read_public_env(env_path, {}) if env_path.is_file() else {}
        if args.initialize and args.with_local_services is False and values.get("TESTLAB_PREPARED_SERVICES") != "local-docker-v1":
            raise PreparationError("初始化前必须完成本部署 PostgreSQL/Redis 的准备；当前配置不包含有效的本地服务绑定")
        if args.initialize and not env_path.is_file():
            raise PreparationError("缺少初始化配置；拒绝连接默认数据库")
        if args.with_gitnexus:
            raise PreparationError("GitNexus 尚未纳入可复现部署链；基础服务不需要它。请等待独立的固定版本、原生构建和许可验证入口")
        if args.with_local_services:
            if not env_path.is_file():
                if args.create_env:
                    raise PreparationError("--create-env 不能与新本地服务合并使用；请单独准备新隔离部署")
                pg_port = local_port(os.environ.get("TESTLAB_PREPARE_POSTGRES_PORT", "5432"), "PostgreSQL")
                redis_port = local_port(os.environ.get("TESTLAB_PREPARE_REDIS_PORT", "6379"), "Redis")
                ensure_env(True, {
                    "POSTGRES_PORT": pg_port,
                    "REDIS_URI": f"redis://:{local_password()}@127.0.0.1:{redis_port}/0",
                    "TESTLAB_PREPARED_SERVICES": "pending-local-services-v1",
                })
                print("[OK] 配置已创建；标记为待完成的新本地部署。")
                values = read_public_env(env_path, {})
            if values.get("TESTLAB_PREPARED_SERVICES") == "pending-local-services-v1":
                # Only these explicitly documented overrides may change a
                # pending configuration before any Docker resource is bound.
                pg_port = os.environ.get("TESTLAB_PREPARE_POSTGRES_PORT")
                redis_port = os.environ.get("TESTLAB_PREPARE_REDIS_PORT")
                if pg_port is not None:
                    values["POSTGRES_PORT"] = local_port(pg_port, "PostgreSQL")
                if redis_port is not None:
                    from urllib.parse import unquote, urlparse
                    saved_redis = urlparse(values.get("REDIS_URI", ""))
                    if saved_redis.scheme != "redis" or not saved_redis.password:
                        raise PreparationError("待完成配置中的 Redis 地址无效；请先恢复原配置")
                    values["REDIS_URI"] = (
                        f"redis://:{unquote(saved_redis.password)}@127.0.0.1:"
                        f"{local_port(redis_port, 'Redis')}/0"
                    )
                update_managed_markers(env_path, values)
            postgres_password, redis_password = environment_passwords(env_path)
            local_values = provision_local_services(
                REPO_ROOT, postgres_password=postgres_password or local_password(),
                redis_password=redis_password or local_password(), existing=values,
            )
            update_managed_markers(env_path, local_values)
            print("[OK] 本部署 PostgreSQL/Redis 已就绪；配置已绑定现有资源。")
        elif args.create_env:
            if env_path.exists():
                raise PreparationError("配置已存在；--create-env 不会覆盖任何设置或口令")
            ensure_env(True, {"TESTLAB_PREPARED_SERVICES": "external-services-v1"})
            print("[OK] 配置已创建；请填写外部 PostgreSQL 和 REDIS_URI 后再准备。")
        if not args.skip_python:
            import shutil
            if not shutil.which("uv"):
                raise PreparationError("需要 uv（https://docs.astral.sh/uv/）以固定并安装 Python 依赖")
            requirements = REPO_ROOT / "requirements" / "full.txt"
            if not requirements.is_file():
                raise PreparationError("完整源码依赖清单缺失；不会用当前开发机的 freeze 代替")
            project_python(create=True)
            run(["uv", "pip", "install", "--python", str(project_python(False)), "-r", str(requirements)], REPO_ROOT)
            # The full learning application uses TestLab's proxy API and scheduler.
            # It is an explicit source install, not the separate PyPI full extras.
            run(["uv", "pip", "install", "--python", str(project_python(False)), "--no-deps", "-e", str(REPO_ROOT)], REPO_ROOT)
            run(["uv", "pip", "check", "--python", str(project_python(False))], REPO_ROOT)
        if not args.skip_node:
            import shutil
            npm = shutil.which("npm") or shutil.which("npm.cmd")
            if not npm:
                raise PreparationError("缺少 Node.js 22+ / npm，无法准备前端")
            # PowerShell exposes npm.cmd; CreateProcess resolves its extension.
            run([npm, "ci", "--legacy-peer-deps"], REPO_ROOT / "web")
        if not args.skip_frontend_build and not args.skip_node:
            # Load auth settings from dotenv without printing database secrets;
            # the launcher otherwise sees only process-level variables.
            os.environ.update(read_public_env(env_path, {}))
            from scripts.testlab_stack import _prepare_web_runtime
            _prepare_web_runtime()
        if not (args.create_env and not args.with_local_services):
            connection_settings(REPO_ROOT)
        if args.initialize:
            if args.create_env and not args.with_local_services:
                raise PreparationError("只生成外部服务配置后，必须先填写连接信息；不会初始化空地址")
            initialize_database()
        if args.create_env:
            print("配置文件已保留在本地；只显示路径，不输出任何凭据。")
        if args.skip_python:
            print("[SKIP] Python 依赖安装；尚未确认新虚拟环境可用。")
        if args.skip_node:
            print("[SKIP] Node 依赖安装及前端构建。")
        elif args.skip_frontend_build:
            print("[SKIP] 前端构建；Node 安装成功不代表前端产物可用。")
        if not args.initialize:
            print("[SKIP] 业务数据库初始化；尚未创建管理员或验证迁移。")
    except (PreparationError, LocalServicesError, RuntimeError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print("Preparation checks completed; this is not a service-start or model-call acceptance test.")
    return 0


def source_command(root: Path, arguments: list[str]) -> list[str]:
    from deeptutor.runtime.source_python import source_python_command
    return source_python_command(root, arguments)


if __name__ == "__main__":
    raise SystemExit(main())
