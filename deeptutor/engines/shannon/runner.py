"""Explicitly enabled CLI adapter with bounded diagnostics and no host fallback."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import signal
import subprocess
from typing import Any


class SidecarUnavailable(RuntimeError):
    pass


class CommandExecutionError(SidecarUnavailable):
    """The CLI finished unsuccessfully; retain only redacted bounded diagnostics."""

    def __init__(self, message: str, *, exit_code: int, stderr: str,
                 stdout: str = "", truncated: bool = False) -> None:
        super().__init__(message)
        self.exit_code = exit_code
        self.stderr = stderr[-8000:]
        self.stdout = stdout[-4000:]
        self.truncated = truncated


def validate_workspace(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{32}", value):
        raise SidecarUnavailable("workspace 固定为本任务 UUID hex，不允许自定义")
    return value


def command_prefix() -> list[str]:
    raw = os.environ.get("TESTLAB_SHANNON_CLI_COMMAND", "")
    if not raw:
        raise SidecarUnavailable("未固定 Shannon CLI 命令前缀")
    try:
        command = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SidecarUnavailable("CLI 命令前缀必须是 JSON 字符串数组") from exc
    if (not isinstance(command, list) or not command
            or any(not isinstance(item, str) or not item or any(c in item for c in "\x00\r\n") for item in command)):
        raise SidecarUnavailable("CLI 命令前缀必须是非空字符串数组")
    _, extension = os.path.splitext(command[0])
    if Path(command[0]).stem.lower() in {"bash", "sh", "cmd", "powershell", "pwsh"} or extension.lower() in {".sh", ".bash", ".bat", ".cmd", ".ps1"}:
        raise SidecarUnavailable("不接受会启动命令解释器的 CLI 前缀，请固定 exe/node 及脚本路径")
    return command


def minimal_environment(*, api_key: str, model: str) -> dict[str, str]:
    """Allowlist by construction; never copy platform DB/proxy/admin/API settings."""
    environment = {name: os.environ.get(name, "") for name in (
        "PATH", "SystemRoot", "USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA",
        "TEMP", "TMP", "TESTLAB_SHANNON_HOME",
    ) if os.environ.get(name)}
    environment.update({"SHANNON_AI_API_KEY": api_key, "SHANNON_AI_MODEL": model,
                        "CI": "1", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1"})
    return environment


class _BoundedOutput:
    """A real OS file with a bounded tail; no unbounded stdout buffering."""

    def __init__(self, directory: Path, filename: str, limit: int):
        self._file = open(directory / filename, "w+b")
        self.limit = limit
        self._tail = bytearray()
        self.truncated = False

    def fileno(self) -> int:
        return self._file.fileno()

    def finish(self) -> tuple[str, bool]:
        self._file.seek(0)
        length, chunk_size = 0, 128 * 1024
        while True:
            chunk = self._file.read(chunk_size)
            if not chunk:
                break
            length += len(chunk)
            self._tail.extend(chunk)
            if len(self._tail) > self.limit:
                del self._tail[:-self.limit]
        self._file.close()
        return self._tail.decode("utf-8", errors="replace"), length > self.limit


def _terminate(tree: subprocess.Popen) -> None:
    if tree.poll() is not None:
        return
    if os.name == "nt":
        tree.kill()
    else:
        try:
            os.killpg(tree.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    tree.kill()
    tree.wait(timeout=10)


def _spawn(argv: list[str], cwd: Path, env: dict[str, str], timeout: int) -> dict:
    cwd = cwd.resolve(strict=True)
    stdout, stderr = _BoundedOutput(cwd, ".cli.stdout", 256_000), _BoundedOutput(cwd, ".cli.stderr", 32_000)
    options: dict[str, Any] = {}
    if os.name != "nt":
        options["start_new_session"] = True
    else:
        options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    process: subprocess.Popen | None = None
    try:
        process = subprocess.Popen(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                                   stdout=stdout, stderr=stderr, shell=False, **options)
        code = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        if process is not None:
            _terminate(process)
        stdout.finish()
        stderr.finish()
        raise SidecarUnavailable("CLI 等待超时；直接进程树已请求终止，运行时仍需对容器租约核验") from exc
    except OSError as exc:
        stdout.finish()
        stderr.finish()
        raise SidecarUnavailable(f"CLI 无法执行：{type(exc).__name__}") from exc
    finally:
        if process is not None and process.poll() is None:
            _terminate(process)
    out, out_limited = stdout.finish()
    err, err_limited = stderr.finish()
    return {"exit_code": code, "stdout": out, "stderr": err,
            "diagnostics_truncated": out_limited or err_limited}


async def run_tool(argv: list[str], cwd: Path, *, env: dict[str, str],
                   timeout_seconds: int = 10800) -> dict:
    result = await asyncio.to_thread(_spawn, argv, cwd, env, timeout_seconds)
    from deeptutor.testlab_backend.services.subprocess_utils import redact_secrets
    # Status/stop deliberately run without a model key. Only redact keys that
    # this invocation actually received; never require or invent a secret.
    secrets = [value for name, value in env.items()
               if name == "SHANNON_AI_API_KEY" and isinstance(value, str) and value]
    return {**result, "stdout": redact_secrets(result["stdout"], secrets),
            "stderr": redact_secrets(result["stderr"], secrets)}


def _parse_status(raw: str) -> dict:
    if len(raw.encode()) > 2 * 1024 * 1024:
        raise SidecarUnavailable("状态导出超过 2MiB")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SidecarUnavailable("status --json 没有返回单个 JSON 对象") from exc
    if not isinstance(data, dict):
        raise SidecarUnavailable("status --json 必须是对象，不支持自定义 tool/data 信封")
    return data


def normalize_terminal_status(status: dict) -> dict:
    """Apply the platform terminal vocabulary before persisting adapter proof."""
    document = dict(status)
    if document.get("status") in {"cancelled", "timed_out"}:
        document["status"] = {"cancelled": "stopped", "timed_out": "failed"}[document["status"]]
    return document


async def export_status(task_id: str, root: Path, *, env: dict[str, str]) -> dict:
    """Official status always queried explicitly; no guessed human-output schema."""
    validate_workspace(task_id)
    result = await run_tool([*command_prefix(), "status", task_id, "--json"], root,
                            env=env, timeout_seconds=120)
    status = normalize_terminal_status(_parse_status(result["stdout"]))
    if status.get("workspace") != task_id or not isinstance(status.get("status"), str):
        raise SidecarUnavailable("状态导出任务身份/状态无效")
    destination = root / ".shannon" / "deliverables" / "shannon-status.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(".tmp")
    with temporary.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(status, handle, ensure_ascii=True, indent=2)
        handle.write("\n")
    os.replace(temporary, destination)
    return status


def read_exported_snapshot(root: Path) -> dict | None:
    path = root / ".shannon" / "deliverables" / "shannon-status.json"
    try:
        if path.is_symlink() or not path.is_file():
            return None
        document = json.loads(path.read_text(encoding="utf-8"))
        return document if isinstance(document, dict) else None
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None


def write_final_manifest(task_id: str, root: Path, status: dict, exit_code: int,
                         *, execution_id: str, input_hash: str) -> None:
    path = root / ".shannon" / "deliverables" / "task-adapter.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    marker = {"schema": "testlab-shannon-adapter/v1", "task_id": task_id, "workspace": task_id,
              "execution_id": execution_id, "input_hash": input_hash,
              "status": status.get("status"), "exit_code": exit_code,
              "at": datetime.now(timezone.utc).isoformat()}
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(marker, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


async def execute(task_id: str, workspace_root: Path, args: list[str], *, env: dict[str, str],
                  status_environment: dict[str, str] | None = None, export_env: dict[str, str] | None = None,
                  execution_id: str, input_hash: str, timeout: int = 10800) -> dict:
    validate_workspace(task_id)
    # Shannon source-build resolves workspaces relative to its CLI cwd, not cwd
    # itself. Reports and session state must therefore live under this child.
    result = await run_tool([*command_prefix(), *args], workspace_root, env=env, timeout_seconds=timeout)
    if result["exit_code"]:
        raise CommandExecutionError("Shannon CLI 未成功结束，不能把进程退出当作漏洞扫描成功",
            exit_code=result["exit_code"], stderr=result["stderr"], stdout=result["stdout"],
            truncated=result["diagnostics_truncated"])
    delivery = workspace_root / "workspaces" / task_id
    # Credentials are released by the controller after this call; status has no secret key.
    env_for_status = export_env if export_env is not None else status_environment if status_environment is not None else env
    status = await export_status(task_id, workspace_root, env=env_for_status)
    if status["status"] not in {"completed", "partial", "failed", "stopped"}:
        raise SidecarUnavailable("CLI 返回后仍是 running，未取得可证明的执行终态")
    write_final_manifest(task_id, delivery, status, result["exit_code"],
                         execution_id=execution_id, input_hash=input_hash)
    for filename in (".cli.stdout", ".cli.stderr"):
        (workspace_root / filename).unlink(missing_ok=True)
    return {"status": status["status"], "exit_code": result["exit_code"], "snapshot": status,
            "stdout": result["stdout"], "stderr": result["stderr"],
            "execution_id": execution_id}


async def stop(task_id: str, root: Path, *, env: dict[str, str]) -> dict:
    validate_workspace(task_id)
    result = await run_tool([*command_prefix(), "stop", task_id, "--yes"], root, env=env, timeout_seconds=60)
    if result["exit_code"]:
        raise SidecarUnavailable("工具不能接受停止请求，任务仍为运行中")
    return {"requested": True}
