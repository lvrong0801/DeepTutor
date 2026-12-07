"""Common subprocess construction with safe volume paths and bounded output."""

import os
from pathlib import Path, PurePosixPath
import subprocess
from typing import Any
from uuid import uuid4

from deeptutor.testlab_backend.config.settings import settings


class ToolExecutionError(RuntimeError):
    """The checker could not produce trustworthy evidence (not a test failure)."""


def command_setting(name: str) -> list[str]:
    """Read a JSON command array or a legacy shell-like string without a shell."""
    raw: Any = getattr(settings, name, "")
    if isinstance(raw, list):
        return [str(item) for item in raw if str(item).strip()]
    import json
    import shlex

    text = str(raw or "").strip()
    if not text:
        return []
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return shlex.split(text, posix=False)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ToolExecutionError(f"{name} 必须是命令字符串或 JSON 字符串数组")
    return value


def container_path(path: Path, directory: Path) -> str:
    # pathlib.PurePath.as_posix retains the Windows drive colon; Docker accepts it
    # in a -v source while guest paths always use a fixed POSIX mount.
    if not path.resolve().is_relative_to(directory.resolve()):
        raise ToolExecutionError("工具输入必须位于独立任务目录")
    return str(PurePosixPath("/work") / path.resolve().relative_to(directory.resolve()).as_posix())


def is_docker_command(command: list[str]) -> bool:
    return bool(command) and command[0].lower() in {"docker", "docker.exe"}


def container_command(prefix: list[str], directory: Path, *, network: str | None = None) -> list[str]:
    if not prefix:
        raise ToolExecutionError("契约检查工具未配置")
    if not is_docker_command(prefix):
        return prefix
    # Options must precede the image. The image's own CLI follows afterwards.
    if network:
        prefix = [*prefix[:3], "--network", network, *prefix[3:]]
    if "--add-host" not in prefix:
        prefix = [*prefix[:3], "--add-host", "host.docker.internal:host-gateway", *prefix[3:]]
    return [*prefix[:3], "--workdir", "/work", "--read-only", "--cap-drop", "ALL",
            "-v", f"{directory.resolve().as_posix()}:/work:rw", *prefix[3:]]


def redact_secrets(value: Any, secrets: list[str]) -> Any:
    """Redact exact configured values recursively as well as common secret keys."""
    if isinstance(value, dict):
        return {
            key: "***REDACTED***" if any(marker in str(key).lower() for marker in (
                "authorization", "cookie", "token", "password", "secret", "api_key", "apikey",
            )) else redact_secrets(item, secrets)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_secrets(item, secrets) for item in value]
    if isinstance(value, str):
        text = redacted_output(value)
        for secret in secrets:
            if len(secret) >= 4:
                text = text.replace(secret, "***REDACTED***")
        return text
    return value


def redacted_output(data: dict | list | str) -> dict | list | str:
    """Remove common credentials before retaining command output in evidence."""
    if isinstance(data, dict):
        return {
            key: "***REDACTED***" if any(marker in key.lower() for marker in (
                "authorization", "cookie", "token", "password", "secret", "api_key", "apikey",
            )) else redacted_output(value)
            for key, value in data.items()
        }
    if isinstance(data, list):
        return [redacted_output(value) for value in data]
    if isinstance(data, str):
        import re

        text = re.sub(r"(?i)(bearer\s+)[a-z0-9._~+/=-]+", r"\1***REDACTED***", data)
        return re.sub(r"(?i)((?:token|password|secret|api[_-]?key)=)[^\s&]+", r"\1***REDACTED***", text)
    return data


def _tool_environment() -> dict[str, str]:
    env = os.environ.copy()
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env.pop(key, None)
    return env


def _run_process(command: list[str], cwd: Path, timeout: int, output_limit: int,
                 env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    """Use a process group on POSIX; timeout always cancels the direct child."""
    options: dict[str, Any] = {}
    if os.name != "nt":
        options["start_new_session"] = True
    process = subprocess.Popen(
        command, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", env=env or _tool_environment(), **options,
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        if os.name != "nt":
            import signal
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.kill()
        process.communicate()
        raise ToolExecutionError(f"工具执行超过 {timeout} 秒，子进程已终止，未得到有效结论") from exc
    if len(stdout) > output_limit or len(stderr) > output_limit:
        raise ToolExecutionError("工具输出超过保存预算，已阻断")
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


async def run_tool(command: list[str], cwd: Path, timeout: int, output_limit: int = 1_000_000,
                   env: dict[str, str] | None = None, secrets: list[str] | None = None) -> subprocess.CompletedProcess:
    """Run without shell, terminate a timed-out child, and redact configured secrets."""
    import asyncio
    merged_env = _tool_environment()
    merged_env.update(env or {})
    if is_docker_command(command):
        # Tools requiring temp files use a disposable, bounded, non-executable
        # filesystem in the container rather than a host temp directory.
        command = [
            *command[:3], "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
            *command[3:],
        ]
    # Avoid a mutable closure racing a cancellation of the outer future.
    container_name = f"testlab-{uuid4().hex}"
    if is_docker_command(command) and "--name" not in command:
        command = [*command[:3], "--name", container_name, *command[3:]]
    result = None
    try:
        result = await asyncio.to_thread(_run_process, command, cwd, timeout, output_limit, merged_env)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ToolExecutionError(f"工具无法运行：{exc}") from exc
    finally:
        # On POSIX docker CLI receives SIGKILL before forwarding API actions,
        # so explicitly stop the named container. The child runs under --rm.
        # A missing CLI/runtime cleanup must not mask the engine's real result.
        if command[0].lower() in {"docker", "docker.exe"}:
            try:
                cleanup = await asyncio.to_thread(subprocess.run,
                    ["docker", "rm", "-f", container_name], capture_output=True,
                    timeout=20, check=False,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                if result is None:
                    # An already-active ToolExecutionError must retain its cause;
                    # cleanup failure is secondary when no tool ever started.
                    pass
                else:
                    result.stderr += f"\n工具容器清理未完成：{type(exc).__name__}: {exc}"
            else:
                if cleanup.returncode:
                    detail = cleanup.stderr.decode("utf-8", errors="replace") if isinstance(cleanup.stderr, bytes) else cleanup.stderr
                    detail = redact_secrets((detail or "")[-500:], secrets or [])
                    if result is None:
                        # Preserve the primary execution/start failure. Cleanup
                        # cannot turn an unavailable tool into a different error.
                        pass
                    else:
                        result.stderr += f"\n工具容器清理未完成：{detail}"
    if result is not None:
        result.stdout = redact_secrets(result.stdout, secrets or [])
        result.stderr = redact_secrets(result.stderr, secrets or [])
    return result
