"""A single explicitly managed test Chrome, shared by both browser tools.

No browser is launched here. Stack management owns the instance; workers only
validate it and serialize runs sharing a site cookie jar. BrowserSkill's
extension instance must correspond to the managed profile, independently of
the CDP check. Persistent pytest browsers remain separate test processes.
"""
from __future__ import annotations

import json
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
PROFILE_DIR = REPO_ROOT / "data" / "web_browser" / "chrome-profile"
ROOT_ENV = "TESTLAB_WEB_BROWSER_ROOT"
PROFILE_ENV = "TESTLAB_WEB_BROWSER_PROFILE_DIR"
CDP_ENV = "TESTLAB_WEB_CDP_ENDPOINT"
BSK_INSTANCE_ENV = "TESTLAB_WEB_BSK_INSTANCE_ID"
CDP_DEFAULT = "http://127.0.0.1:9222"
from urllib.parse import urlparse


def browser_root() -> Path:
    return Path(os.environ.get(ROOT_ENV) or REPO_ROOT / "data" / "web_browser")


def profile_dir() -> Path:
    return Path(os.environ.get(PROFILE_ENV) or PROFILE_DIR)


def cdp_endpoint() -> str:
    from urllib.parse import urlparse

    endpoint = os.environ.get(CDP_ENV, CDP_DEFAULT).rstrip("/")
    parsed = urlparse(endpoint)
    if (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost"}
            or parsed.username or parsed.password or parsed.path or parsed.params or parsed.query):
        raise RuntimeError("共享测试 Chrome 仅接受本机根路径 CDP HTTP 地址")
    if not parsed.port:
        raise RuntimeError("共享测试 Chrome 必须提供明确的 CDP 端口")
    return endpoint


def browserskill_instance() -> str:
    """Only the operator-bound project profile may supply an instance identity."""
    import re
    path = browser_root() / "browserskill-instance.txt"
    try:
        recorded = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError as exc:
        raise RuntimeError(
            "尚未核验共享测试 Chrome 的扩展实例；请执行 "
            "python scripts/testlab_stack.py browser-login --browser <instance-id>"
        ) from exc
    except OSError as exc:
        raise RuntimeError("共享测试 Chrome 的扩展实例配置不可读") from exc
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", recorded):
        raise RuntimeError("共享测试 Chrome 的扩展实例配置格式无效，请重新核验登记")
    override = os.environ.get(BSK_INSTANCE_ENV, "").strip()
    if override and override != recorded:
        raise RuntimeError("环境指定的 BrowserSkill 实例与共享测试 Chrome 的登记身份不一致")
    return recorded


def browser_allocation() -> dict[str, str]:
    return {
        ROOT_ENV: str(browser_root()),
        PROFILE_ENV: str(profile_dir()),
        CDP_ENV: cdp_endpoint(),
        BSK_INSTANCE_ENV: browserskill_instance(),
    }


def browser_service_settings(*, executable: Path | None = None) -> dict:
    """A local Chrome service; no ad-hoc process names or remote CDP ownership."""
    from urllib.parse import urlparse
    endpoint = cdp_endpoint()
    port = urlparse(endpoint).port
    if executable is None:
        raise ValueError("测试专用 Chrome 必须提供明确的浏览器可执行文件")
    return {
        "key": "shared_chrome", "name": "test Chrome :9222", "port": port,
        "health_path": "/json/version",
        "executable": str(executable),
    }


def probe_cdp() -> dict:
    import urllib.request

    request = urllib.request.Request(cdp_endpoint() + "/json/version")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=3) as response:
            result = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise RuntimeError("共享测试 Chrome 的本机 CDP 不可用；请通过 testlab_stack 重启专用 Chrome") from exc
    if not isinstance(result, dict) or "Chrome/" not in str(result.get("Browser") or ""):
        raise RuntimeError("CDP 端点不是受支持的 Chrome，拒绝为 Playwright 回退新浏览器")
    websocket = str(result.get("webSocketDebuggerUrl") or "")
    if not websocket.startswith(("ws://127.0.0.1:", "ws://localhost:")):
        raise RuntimeError("共享测试 Chrome 的 CDP websocket 不是本机连接")
    # Include no cookies or devtools targets in readiness logs or run metadata.
    return {"endpoint": cdp_endpoint(), "browser": result["Browser"]}


@asynccontextmanager
async def shared_browser_lock(context: dict):
    """Serialise site login state across worker processes, not just threads.

    Windows byte-range locks and POSIX advisory locks are owned by one process.
    A revoked/crashed owner's operating system handle is released automatically;
    no PID file or wall-clock expiry can kill an actual browser run.
    """
    import asyncio

    if context.get("web_execution_mode") != "headful" or not context.get("browser_auth_dataset"):
        yield
        return
    root = browser_root()
    root.mkdir(parents=True, exist_ok=True)
    path = root / "shared-chrome.lock"
    handle = await asyncio.to_thread(path.open, "a+b")
    try:
        def acquire() -> None:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            handle.seek(0)
            handle.truncate()
            handle.write(json.dumps({
                "acquired_at": time.time(), "pid": os.getpid(),
                "dataset": context.get("browser_auth_dataset"),
                "row": context.get("browser_auth_row", "0"),
            }).encode("utf-8"))
            handle.flush()
        await asyncio.to_thread(acquire)
        yield
    finally:
        def release() -> None:
            try:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            finally:
                handle.close()
        await asyncio.to_thread(release)


def managed_browser_identity(root: Path | None = None) -> dict | None:
    """Read deployment-owned metadata, never extension-local storage."""
    try:
        value = json.loads(((root or browser_root()) / "browser-owner.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(value, dict) or not isinstance(value.get("pid"), int):
        return None
    if Path(str(value.get("profile_dir") or "")) != profile_dir():
        return None
    if value.get("cdp_endpoint") != cdp_endpoint():
        return None
    owner = {
        "pid": value["pid"], "profile_dir": value["profile_dir"],
        "cdp_endpoint": value["cdp_endpoint"],
        "executable_path": str(value.get("executable_path") or ""),
        "created_at": value.get("created_at"),
    }
    if not owner["executable_path"] or not isinstance(owner["created_at"], (int, float)):
        return None
    return owner


def _windows_process_json(stdout: bytes) -> dict | None:
    """Read only a complete JSON record; ignore localized console diagnostics."""
    for line in stdout.splitlines():
        try:
            value = json.loads(line.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if isinstance(value, dict):
            return value
    return None


def browser_process_facts(pid: int) -> dict | None:
    """Read process identity without text interpolation into a system command."""
    if pid <= 0:
        return None
    import subprocess
    try:
        if os.name == "nt":
            checked = subprocess.run([
                "powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "& {",
                # PowerShell 使用系统 ANSI 输出且默认把 WMI 日期转为 /Date(...)/。
                # 必须显式固定 UTF-8 与数字时间戳，不能依赖宿主 locale。
                "$OutputEncoding = [System.Text.Encoding]::UTF8; "
                "[Console]::OutputEncoding = $OutputEncoding; "
                "$p = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $args[0]); "
                "if ($null -ne $p) { [pscustomobject]@{ ProcessId = $p.ProcessId; "
                "ExecutablePath = $p.ExecutablePath; CommandLine = $p.CommandLine; "
                "CreatedAtMs = [DateTimeOffset]::new($p.CreationDate).ToUnixTimeMilliseconds() "
                "} | ConvertTo-Json -Compress } }", str(pid),
            ], stdin=subprocess.DEVNULL, capture_output=True, timeout=5, check=False)
            value = _windows_process_json(checked.stdout) if checked.returncode == 0 else None
            if not isinstance(value, dict):
                return None
            try:
                created = float(value["CreatedAtMs"]) / 1000.0
            except (KeyError, TypeError, ValueError, OSError):
                return None
        return {
            "pid": int(value["ProcessId"]),
            "executable_path": str(value.get("ExecutablePath") or ""),
            "command_line": str(value.get("CommandLine") or ""),
            "created_at": created,
        }
        executable = Path(f"/proc/{pid}/exe").resolve()
        stat = Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()
        if stat[0] == "Z":
            return None
        boot_time = next(
            line.split()[1] for line in Path("/proc/stat").read_text().splitlines()
            if line.startswith("btime ")
        )
        ticks = os.sysconf("SC_CLK_TCK")
        started = stat[19]
        return {
            "pid": pid,
            "executable_path": str(executable),
            "command_line": Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8"),
            "created_at": float(boot_time) + int(started) / ticks,
        }
    except (OSError, ValueError, TypeError, KeyError, IndexError, StopIteration):
        return None


def browser_process_matches(
    pid: int, arguments: str | None = None, *, owner: dict | None = None,
) -> bool | None:
    """Match parsed launch args, executable and creation time, not just a PID."""
    if pid <= 0:
        return False
    facts = browser_process_facts(pid)
    if facts is None:
        if arguments is not None:
            # Deterministic fixture/programmatic check; production reads facts.
            facts = {
                "executable_path": str(owner.get("executable_path") or "") if owner else "",
                "command_line": arguments,
                "created_at": owner.get("created_at") if owner else None,
            }
        else:
            return None
    if facts.get("pid") is not None:
        try:
            if int(facts["pid"]) != pid:
                return False
        except (TypeError, ValueError):
            return False
    import shlex
    try:
        tokens = shlex.split(str(facts.get("command_line") or ""), posix=os.name != "nt")
    except ValueError:
        return None
    # child --type=... processes cannot be registered as the managed browser.
    if "--type" in tokens:
        return False
    actual_profile = next((value for key, value in zip(tokens, tokens[1:] + [""])
                           if key == "--user-data-dir"), "")
    port = next((value for key, value in zip(tokens, tokens[1:] + [""])
                 if key == "--remote-debugging-port"), "")
    for key in ("--user-data-dir", "--remote-debugging-port"):
        actual = next((token.split("=", 1)[1] for token in tokens if token.startswith(key + "=")), "")
        if key.endswith("dir"):
            actual_profile = actual_profile or actual
        else:
            port = port or actual
    # A blank or repeatable marker cannot prove browser ownership.
    if (not actual_profile or not port
            or os.path.normcase(os.path.abspath(actual_profile)) != os.path.normcase(os.path.abspath(profile_dir()))
            or port != str(urlparse(cdp_endpoint()).port)):
        return False
    expected = (owner or managed_browser_identity() or {}).get("executable_path")
    executable = str(facts.get("executable_path") or "")
    if not executable or (expected and os.path.normcase(executable) != os.path.normcase(str(expected))):
        return False
    created = (owner or managed_browser_identity() or {}).get("created_at")
    return (created is None or facts.get("created_at") is not None
            and abs(float(facts["created_at"]) - float(created)) <= 1.0)


def probe_managed_chrome(process_matches=None) -> dict:
    """Verify process ownership and CDP; neither can substitute for the other."""
    identity = managed_browser_identity()
    if identity is None:
        raise RuntimeError("找不到平台专用 Chrome 的有效身份配置，请通过用户正常启动入口启动它")
    if identity["pid"] <= 0:
        raise RuntimeError("平台专用 Chrome 的进程身份无效")
    if process_matches is None:
        process_matches = browser_process_matches
    if process_matches(identity["pid"]) is not True:
        raise RuntimeError("平台专用 Chrome 的进程无法核验，拒绝操作或复用")
    return {**probe_cdp(), "managed": True, "pid": identity["pid"]}


def write_browser_owner(pid: int, *, root: Path | None = None) -> Path:
    import tempfile
    facts = browser_process_facts(pid)
    if pid <= 0 or not facts or browser_process_matches(pid, owner=facts) is not True:
        raise RuntimeError("只登记已核验为平台专用 Chrome 的进程")
    directory = root or browser_root()
    directory.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({
        "pid": pid, "profile_dir": str(profile_dir()), "cdp_endpoint": cdp_endpoint(),
        "executable_path": facts["executable_path"], "created_at": facts["created_at"],
    }, ensure_ascii=False)
    descriptor, temporary = tempfile.mkstemp(prefix="browser-owner-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        Path(temporary).replace(directory / "browser-owner.json")
    finally:
        Path(temporary).unlink(missing_ok=True)
    return directory / "browser-owner.json"



def register_browserskill_instance(instance_id: str) -> None:
    """Record only the ID the operator has independently copied from this profile."""
    import re
    if not isinstance(instance_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", instance_id):
        raise ValueError("BrowserSkill 实例 ID 格式无效")
    root = browser_root()
    root.mkdir(parents=True, exist_ok=True)
    (root / "browserskill-instance.txt").write_text(instance_id + "\n", encoding="utf-8")
