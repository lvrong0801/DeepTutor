"""A single test Chrome, launched on demand and shared by both browser tools.

A real browser-tool call may lease and launch Chrome with the dedicated profile;
metadata and ordinary chat do not. BrowserSkill's extension instance must match
the managed profile independently of the CDP check. Pytest connects to this same Chrome for the run. The extension binding ties the
CDP-loaded extension to its root process, profile, launch generation and daemon
instance. An old browser without that proof is never adopted or closed.
"""
from __future__ import annotations

import json
import logging
import os
import time
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
PROFILE_DIR = REPO_ROOT / "data" / "web_browser" / "chrome-profile"
ROOT_ENV = "TESTLAB_WEB_BROWSER_ROOT"
PROFILE_ENV = "TESTLAB_WEB_BROWSER_PROFILE_DIR"
CDP_ENV = "TESTLAB_WEB_CDP_ENDPOINT"
BSK_INSTANCE_ENV = "TESTLAB_WEB_BSK_INSTANCE_ID"
# 9222/9223 是各自动化项目的事实标准端口，本机多项目并存必撞；平台专用
# Chrome 固定走独立端口 9333，可用 TESTLAB_WEB_CDP_ENDPOINT 显式覆盖。
CDP_DEFAULT = "http://127.0.0.1:9333"
_RUN_BROWSER_LEASE_ACTIVE = ContextVar("testlab_headful_browser_lease", default=False)
logger = logging.getLogger(__name__)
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
    """The current CDP-loaded extension is the only accepted instance source."""
    owner = managed_browser_identity()
    instance = str((owner or {}).get("extension_instance") or "")
    import re
    if not owner or not owner.get("extension_id") or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", instance,
    ):
        raise RuntimeError("专用 Chrome 缺少本次扩展加载与实例绑定证明，拒绝复用")
    override = os.environ.get(BSK_INSTANCE_ENV, "").strip()
    if override and override != instance:
        raise RuntimeError("环境指定的 BrowserSkill 实例与本次 CDP 加载扩展不一致")
    return instance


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
        "key": "shared_chrome", "name": f"test Chrome :{port}", "port": port,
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
    """Serialise actual use of one Chrome profile, not preparation or chat.

    Windows byte-range locks and POSIX advisory locks are owned by one process.
    A revoked/crashed owner's operating system handle is released automatically;
    no PID file or wall-clock expiry can kill an actual browser run.
    """
    import asyncio

    if context.get("web_execution_mode") != "headful" or not _RUN_BROWSER_LEASE_ACTIVE.get():
        # A profile lock belongs to actual browser use, not to catalog loading or
        # ordinary text exchanged before any browser tool was requested.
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
        "launch_id": value.get("launch_id"),
        "extension_id": str(value.get("extension_id") or ""),
        "extension_instance": str(value.get("extension_instance") or ""),
    }
    if not owner["executable_path"] or not isinstance(owner["created_at"], (int, float)):
        return None
    return owner


@dataclass(frozen=True)
class ProcessQuery:
    """Keep \"the PID is absent\" separate from an unusable system query."""

    facts: dict | None = None
    error: str | None = None
    detail: str | None = field(default=None, repr=False, compare=False)


def _process_query(pid: int) -> ProcessQuery:
    if pid <= 0:
        return ProcessQuery(error="invalid_pid")
    import subprocess
    try:
        if os.name == "nt":
            script = (
                # stdin avoids PyCharm PowerShell expanding script arguments
                # before Windows PowerShell 5.1 receives its -Command argv.
                "$OutputEncoding = [System.Text.Encoding]::UTF8; "
                "[Console]::OutputEncoding = $OutputEncoding; "
                f"$p = Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}'; "
                "if ($null -ne $p) { [pscustomobject]@{ ProcessId = $p.ProcessId; "
                "ExecutablePath = $p.ExecutablePath; CommandLine = $p.CommandLine; "
                "CreatedAtMs = [DateTimeOffset]::new($p.CreationDate).ToUnixTimeMilliseconds() "
                "} | ConvertTo-Json -Compress }"
            ).encode("utf-8")
            checked = subprocess.run([
                "powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "-",
            ], input=script, capture_output=True, timeout=5, check=False)
            if checked.returncode != 0:
                # Do not copy PowerShell diagnostics into user errors: an inherited
                # console can contain environment text unrelated to process identity.
                return ProcessQuery(error="query_failed", detail=f"rc={checked.returncode}")
            value_query = _windows_process_json(checked.stdout)
            if value_query.error:
                return value_query
            if value_query.facts is None:
                return ProcessQuery()
            value = value_query.facts
            try:
                created = float(value["CreatedAtMs"]) / 1000.0
                actual_pid = int(value["ProcessId"])
            except (KeyError, TypeError, ValueError, OSError):
                return ProcessQuery(error="invalid_query_output")
            if actual_pid != pid:
                return ProcessQuery(error="invalid_query_output")
            return ProcessQuery(facts={
                "pid": actual_pid,
                "executable_path": str(value.get("ExecutablePath") or ""),
                "command_line": str(value.get("CommandLine") or ""),
                "created_at": created,
            })
        executable = Path(f"/proc/{pid}/exe").resolve()
        stat = Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()
        if stat[0] == "Z":
            return ProcessQuery()
        boot_time = next(
            line.split()[1] for line in Path("/proc/stat").read_text().splitlines()
            if line.startswith("btime ")
        )
        ticks = os.sysconf("SC_CLK_TCK")
        started = stat[19]
        return ProcessQuery(facts={
            "pid": pid,
            "executable_path": str(executable),
            "command_line": Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8"),
            "created_at": float(boot_time) + int(started) / ticks,
        })
    except FileNotFoundError:
        # /proc/PID files can disappear between any two reads. A missing Windows
        # PowerShell executable, on the other hand, is an unknown system query.
        return ProcessQuery() if os.name != "nt" else ProcessQuery(error="query_unavailable")
    except subprocess.TimeoutExpired:
        return ProcessQuery(error="query_timeout")
    except PermissionError:
        return ProcessQuery(error="query_unavailable")
    except (OSError, ValueError, TypeError, KeyError, IndexError, StopIteration):
        return ProcessQuery(error="query_unavailable")


def _windows_process_json(stdout: bytes) -> ProcessQuery:
    """Only an empty stdout plus a zero exit means an absent PID.

    A console warning that destroys the JSON is an unusable query, not an
    exited process. That distinction prevents a recovery from adopting a PID
    that the platform could not actually identify.
    """
    if not stdout.strip():
        return ProcessQuery()
    for line in stdout.splitlines():
        try:
            value = json.loads(line.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if isinstance(value, dict):
            return ProcessQuery(facts=value)
    return ProcessQuery(error="invalid_query_output")


def browser_process_facts(pid: int) -> dict | None:
    """Compatibility API; lifecycle decisions must use the classified query."""
    return _process_query(pid).facts


def browser_process_matches(
    pid: int, arguments: str | None = None, *, owner: dict | None = None,
    facts: dict | None = None,
) -> bool | None:
    """Match one process snapshot; never compare two different PIDs or owners."""
    if pid <= 0:
        return False
    facts = browser_process_facts(pid) if facts is None else facts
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
    owner = owner or managed_browser_identity() or {}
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
    expected = owner.get("executable_path")
    executable = str(facts.get("executable_path") or "")
    if not executable or (expected and os.path.normcase(executable) != os.path.normcase(str(expected))):
        return False
    created = owner.get("created_at")
    try:
        return (created is None or facts.get("created_at") is not None
                and abs(float(facts["created_at"]) - float(created)) <= 1.0)
    except (TypeError, ValueError, OSError):
        return False


class BrowserOwnerExitedError(RuntimeError):
    """The recorded process is definitively absent, not an unknown PID query."""

    def __init__(self, owner: dict):
        self.owner = owner
        super().__init__(f"平台专用 Chrome 的登记 PID {owner['pid']} 已退出")


def retire_exited_browser_owner(owner: dict) -> Path | None:
    """Archive only a definitively dead, unchanged owner; never a failed query."""
    query = _process_query(owner["pid"])
    if query.error or query.facts is not None:
        raise RuntimeError("Chrome 进程是否已退出尚不确定，不能清除其登记")
    current = managed_browser_identity()
    if current != owner:
        return None
    source = browser_root() / "browser-owner.json"
    retired = browser_root() / f"browser-owner.retired-{owner['launch_id']}.json"
    # A launch UUID is unique, so no older generation is overwritten. The
    # replacement run will write a new owner after Chrome is fully bound.
    source.replace(retired)
    logger.info("archived exited Chrome owner pid=%s; a new actual browser call may relaunch", owner["pid"])
    return retired


def probe_managed_chrome(process_matches=None) -> dict:
    """Verify process ownership and CDP; neither can substitute for the other."""
    identity = managed_browser_identity()
    if identity is None:
        raise RuntimeError("找不到平台专用 Chrome 的有效身份配置，请通过用户正常启动入口启动它")
    if identity["pid"] <= 0:
        raise RuntimeError("平台专用 Chrome 的进程身份无效")
    if process_matches is None:
        if os.name == "nt":
            query = _process_query(identity["pid"])
            if query.error:
                raise RuntimeError(
                    f"平台专用 Chrome 的登记 PID {identity['pid']} 暂时无法读取"
                    f"（{query.error}），拒绝操作或复用；请核对本机进程查询权限"
                )
            if query.facts is None:
                raise BrowserOwnerExitedError(identity)
            process_matches = lambda pid: browser_process_matches(  # noqa: E731
                pid, owner=identity, facts=query.facts,
            )
        else:
            query = _process_query(identity["pid"])
            if query.error:
                raise RuntimeError("平台专用 Chrome 的进程查询暂不可用，拒绝清除或复用")
            if query.facts is None:
                raise BrowserOwnerExitedError(identity)
            process_matches = lambda pid: browser_process_matches(  # noqa: E731
                pid, owner=identity, facts=query.facts,
            )
    if process_matches(identity["pid"]) is not True:
        raise RuntimeError("平台专用 Chrome 的进程无法核验，拒绝操作或复用")
    return {**probe_cdp(), "managed": True, "pid": identity["pid"]}


def write_browser_owner(
    pid: int, *, root: Path | None = None, facts: dict | None = None,
    launch_id: str | None = None, extension_id: str = "", extension_instance: str = "",
) -> Path:
    import tempfile
    query = _process_query(pid) if facts is None else ProcessQuery(facts=facts)
    if pid <= 0 or query.error:
        reason = query.error or "invalid_pid"
        raise RuntimeError(f"只登记当前可核验的 Chrome 进程，进程查询未完成（{reason}）")
    facts = query.facts
    if not facts or browser_process_matches(pid, owner=facts, facts=facts) is not True:
        raise RuntimeError("只登记已核验为平台专用 Chrome 的进程")
    directory = root or browser_root()
    directory.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({
        "pid": pid, "profile_dir": str(profile_dir()), "cdp_endpoint": cdp_endpoint(),
        "executable_path": facts["executable_path"], "created_at": facts["created_at"],
        "launch_id": launch_id, "extension_id": extension_id,
        "extension_instance": extension_instance,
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



def verify_extension_instance(bound: dict, browsers: object) -> bool:
    """A daemon match cannot replace CDP ownership, but is also mandatory."""
    identifier = re_identifier(bound.get("instance_id"))
    return bool(bound.get("extension_id")) and identifier is not None and len([
        item for item in browsers if isinstance(item, dict)
        and item.get("instance_id") == identifier and not item.get("unresponsive")
    ]) == 1


def re_identifier(value: object) -> str | None:
    import re
    return value if isinstance(value, str) and re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", value,
    ) else None


class ChromeService:
    """One synchronous Playwright driver, opened and closed on its host thread."""

    def __init__(self, driver, browser, *, persistent_context=None, owned: bool,
                 pid: int = 0, launch_id: str = ""):
        self.driver = driver
        self.browser = browser
        self.persistent_context = persistent_context
        self.owned = owned
        self.pid = pid
        self.launch_id = launch_id
        self.closed = False

    def bind(self) -> None:
        """Bind the actual root process, CDP extension and daemon extension UI."""
        from uuid import uuid4

        owner = managed_browser_identity()
        if owner is not None and self.owned:
            raise RuntimeError("新启动 Chrome 不得复用另一启动代际")
        if owner is not None and not all(
            owner.get(key) for key in ("launch_id", "extension_id", "extension_instance")
        ):
            raise RuntimeError("旧 Chrome 缺少扩展加载或启动代际证明，拒绝复用")
        cdp = self.browser.new_browser_cdp_session()
        popup = None
        refreshed_extension = False
        try:
            process_info = cdp.send("SystemInfo.getProcessInfo")["processInfo"]
            roots = [item for item in process_info
                     if item.get("type") == "browser" and int(item.get("id", 0)) > 0]
            if len(roots) != 1:
                raise RuntimeError("Playwright 未能核取唯一 Chrome 根进程")
            pid = int(roots[0]["id"])
            if owner is not None and pid != owner["pid"]:
                raise RuntimeError("复用 Chrome 的根进程与登记身份不一致")
            query = _process_query(pid)
            if (query.error or query.facts is None
                    or browser_process_matches(pid, owner=query.facts, facts=query.facts) is not True):
                raise RuntimeError("Chrome 根进程/专用 profile 核验失败")
            extension, manifest = extension_manifest()
            if owner is None:
                launch_id = uuid4().hex
                loaded = cdp.send("Extensions.loadUnpacked", {"path": str(extension)})
                extension_id = str(loaded.get("id") or "")
            else:
                launch_id = str(owner["launch_id"])
                extension_id = str(owner["extension_id"])
            if not re_identifier(extension_id):
                raise RuntimeError("本次 Chrome 未能核验 BrowserSkill 扩展加载身份")
            context = (self.persistent_context or
                       (self.browser.contexts[0] if self.browser.contexts else None))
            if context is None:
                raise RuntimeError("共享 Chrome 必须有默认持久上下文，禁止另建私有测试上下文")
            popup = context.new_page()
            popup.goto(f"chrome-extension://{extension_id}/popup.html")
            popup.wait_for_load_state("domcontentloaded")
            from deeptutor.testlab_backend.services.web_browser_suite import run_bsk_sync

            deadline = time.monotonic() + 25
            while True:
                status = run_bsk_sync(("status",))
                text = popup.locator("body").inner_text(timeout=3_000)
                candidates = {line.strip() for line in text.splitlines()
                              if re_identifier(line.strip())}
                matches = [item for item in status.get("browsers") or []
                           if isinstance(item, dict)
                           and item.get("instance_id") in candidates
                           and not item.get("unresponsive")]
                if len(matches) == 1:
                    instance = str(matches[0]["instance_id"])
                    if not verify_extension_instance(
                        {"instance_id": instance, "extension_id": extension_id},
                        status.get("browsers") or [],
                    ):
                        raise RuntimeError("本次扩展在 daemon 中不是唯一可用实例")
                    actual_version = str(matches[0].get("extension_version") or "")
                    if actual_version != manifest.get("version") or matches[0].get("version_skew"):
                        if refreshed_extension:
                            raise RuntimeError(
                                "扩展页面、CDP 扩展与 daemon 版本不一致"
                                f"（磁盘={manifest.get('version')}, 页面={actual_version or '未知'}, "
                                f"version_skew={bool(matches[0].get('version_skew'))}）"
                            )
                        # 旧 Chrome 复用时其内存扩展可能早于当前磁盘版本。仅在
                        # 已核验的专用进程内重载同一官方目录；扩展实例随后仍须由
                        # popup + daemon 独立确认，不能篡改版本号绕过门禁。
                        loaded = cdp.send("Extensions.loadUnpacked", {"path": str(extension)})
                        refreshed_id = str(loaded.get("id") or "")
                        if re_identifier(refreshed_id):
                            extension_id = refreshed_id
                        refreshed_extension = True
                        popup.goto(f"chrome-extension://{extension_id}/popup.html")
                        popup.wait_for_load_state("domcontentloaded")
                        deadline = time.monotonic() + 25
                        continue
                    if owner is not None and not refreshed_extension and instance != owner["extension_instance"]:
                        raise RuntimeError("专用 Chrome 的扩展实例不属于登记的启动代际")
                    self.pid, self.launch_id = pid, launch_id
                    # 窗口命令必须绑定这个专用 Chrome 的具体页面 target。
                    # 未指定 target 的 browser session 在本机 Chrome 的扩展
                    # 冷启动后会报 "No web contents in the target"，即使实际
                    # 弹窗和浏览器窗口都存在。还在弹窗存活时完成窗口操作，
                    # 不借 Target 枚举选择用户或其他任务的页面。
                    page_cdp = context.new_cdp_session(popup)
                    try:
                        window = page_cdp.send("Browser.getWindowForTarget")
                        if window["bounds"].get("windowState") != "maximized":
                            page_cdp.send("Browser.setWindowBounds", {
                                "windowId": window["windowId"],
                                "bounds": {"windowState": "maximized"},
                            })
                    except Exception:
                        logger.warning(
                            "专用 Chrome 的页面 target 窗口查询失败 pid=%s",
                            pid, exc_info=True,
                        )
                        raise
                    finally:
                        page_cdp.detach()
                    # 只有页面 target 已核验，才发布可复用的启动代际。
                    write_browser_owner(
                        pid, facts=query.facts, launch_id=launch_id,
                        extension_id=extension_id, extension_instance=instance,
                    )
                    logger.info("bound dedicated Chrome: pid=%s, extension_instance=%s", pid, instance)
                    return
                if len(matches) > 1 or time.monotonic() >= deadline:
                    raise RuntimeError("未能在本次专用 Chrome 中绑定唯一 BrowserSkill 扩展实例")
                time.sleep(0.25)
        finally:
            try:
                if popup is not None:
                    popup.close()
            finally:
                cdp.detach()

    def close(self) -> None:
        """Close only a browser owned by this lease; never a reused browser."""
        if self.closed:
            return
        self.closed = True
        errors = []
        try:
            if self.owned:
                if self.persistent_context is not None:
                    self.persistent_context.close()
                else:
                    self.browser.close()
        except BaseException as exc:
            errors.append(exc)
        try:
            self.driver.stop()
        except BaseException as exc:
            errors.append(exc)
        finally:
            if self.owned and self.pid and self.launch_id:
                try:
                    _release_run_browser_owner(self.pid, self.launch_id)
                except BaseException as exc:
                    errors.append(exc)
        if errors:
            raise RuntimeError("专用 Chrome 生命周期回收失败") from errors[0]


def _release_run_browser_owner(pid: int, launch_id: str) -> None:
    identity = managed_browser_identity()
    if not identity or identity["pid"] != pid or identity.get("launch_id") != launch_id:
        return
    (browser_root() / "browser-owner.json").unlink(missing_ok=True)


def extension_manifest() -> tuple[Path, dict]:
    extension = Path(os.environ.get(
        "TESTLAB_WEB_EXTENSION_DIR", str(Path.home() / ".bsk" / "extension" / "unpacked"),
    )).resolve()
    manifest = json.loads((extension / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("manifest_version") != 3 or manifest.get("name") != "BrowserSkill":
        raise RuntimeError("测试专用 Chrome 的 BrowserSkill 扩展目录不合法")
    return extension, manifest


def browser_launch_options() -> dict:
    from urllib.parse import urlparse
    extension, _manifest = extension_manifest()
    options = {
        "user_data_dir": str(profile_dir()), "channel": "chrome", "headless": False,
        # Persistent contexts otherwise default to a fixed 1280x720 viewport even
        # when the operating-system Chrome window is maximized.
        "no_viewport": True,
        # Playwright appends --no-sandbox whenever chromiumSandbox !== True, and
        # Chrome then shows the "unsupported command line flag" warning bar on
        # every window of this profile. Opting in explicitly keeps the OS
        # sandbox on (the desktop Chrome sandbox works on Windows) and silences
        # that bar, which users read as a browser fault.
        "chromium_sandbox": True,
        "ignore_default_args": [
            "--disable-extensions", "--disable-component-extensions-with-background-pages",
        ],
        "args": [
            f"--remote-debugging-port={urlparse(cdp_endpoint()).port}",
            "--remote-debugging-address=127.0.0.1", "--no-first-run",
            "--no-default-browser-check", "--start-maximized",
            # Only the isolated platform Chrome enables CDP extension loading.
            "--enable-unsafe-extension-debugging",
        ],
    }
    executable = os.environ.get("TESTLAB_CHROME_EXECUTABLE", "").strip()
    if executable:
        if Path(executable).name.lower() not in {"chrome.exe", "chrome"} or not Path(executable).is_file():
            raise RuntimeError("TESTLAB_CHROME_EXECUTABLE 不是有效的桌面 Chrome")
        options["executable_path"] = executable
    return options


def launch_managed_persistent_context(driver):
    """Launch the isolated Chrome with the OS sandbox on whenever the host allows it.

    Playwright appends ``--no-sandbox`` unless ``chromium_sandbox`` is true, and
    Chrome then paints a red "unsupported command line flag" bar across every
    window of the dedicated profile. Hosts that cannot create the Chrome sandbox
    (a low-integrity process, for example) fail the launch outright, so retry once
    without the sandbox rather than losing headful exploration over a warning bar.
    """
    options = browser_launch_options()
    try:
        return driver.chromium.launch_persistent_context(**options)
    except Exception as error:
        if options.get("chromium_sandbox") is not True:
            raise
        logger.warning(
            "专用 Chrome 开启操作系统沙箱后无法启动，回退为 --no-sandbox"
            "（窗口会显示命令行标记警告条）：%s",
            str(error).splitlines()[0] if str(error) else type(error).__name__,
        )
        options["chromium_sandbox"] = False
        return driver.chromium.launch_persistent_context(**options)


class BrowserLease:
    """One fixed, non-async host thread owns the synchronous driver and cleanup."""

    def __init__(self, context: dict):
        import queue
        from concurrent.futures import Future
        from threading import Thread

        self._context = context
        self._commands = queue.Queue()
        self._ready = Future()
        self._done = Future()
        self._thread = Thread(target=self._run, name="testlab-chrome-owner", daemon=False)
        self.service = None
        self.closed = False

    def _run(self) -> None:
        try:
            with run_browser_scope_sync(self._context) as service:
                self.service = service
                self._ready.set_result(None)
                while True:
                    item = self._commands.get()
                    if item is None:
                        # Reach the try/else after releasing this run's resources;
                        # return would skip its _done result and deadlock close().
                        break
                    future, function, arguments = item
                    if not future.set_running_or_notify_cancel():
                        continue
                    try:
                        future.set_result(function(*arguments))
                    except BaseException as exc:
                        future.set_exception(exc)
        except BaseException as exc:
            if not self._ready.done():
                self._ready.set_exception(exc)
            self._done.set_exception(exc)
        else:
            self._done.set_result(None)

    def start(self) -> None:
        self._thread.start()
        self._ready.result()

    def submit(self, function, *args):
        from concurrent.futures import Future

        if self.closed or self._done.done():
            self._ready.result()
            self._done.result()
            raise RuntimeError("专用 Chrome 所有者线程已退出，不能继续浏览器操作")
        future = Future()
        self._commands.put((future, function, args))
        return future

    async def run(self, function, *args):
        """Submit on the owning thread; asyncio cancellation cannot interrupt it."""
        import asyncio

        return await asyncio.wrap_future(self.submit(function, *args))

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._commands.put(None)
        self._ready.result()
        self._done.result()
        self._thread.join(timeout=35)
        if self._thread.is_alive():
            raise RuntimeError("专用 Chrome 所有者线程退出超时，未宣称资源已回收")


def run_browser_scope_sync(context: dict):
    """Synchronous core; it must run wholly in asyncio.to_thread's worker."""
    from contextlib import contextmanager

    @contextmanager
    def scope():
        if context.get("web_execution_mode") != "headful":
            yield
            return
        token = _RUN_BROWSER_LEASE_ACTIVE.set(True)
        from playwright.sync_api import sync_playwright

        driver = None
        managed = None
        try:
            driver = sync_playwright().start()
            existing = managed_browser_identity()
            owner = probe_managed_chrome() if existing is not None else None
            if owner is not None:
                browser = driver.chromium.connect_over_cdp(cdp_endpoint(), timeout=30_000)
                managed = ChromeService(
                    driver, browser, owned=False,
                    pid=owner["pid"], launch_id=str(existing["launch_id"]),
                )
            else:
                import urllib.error
                from urllib.request import build_opener, ProxyHandler

                try:
                    with build_opener(ProxyHandler({})).open(
                        cdp_endpoint() + "/json/version", timeout=1,
                    ):
                        raise RuntimeError("CDP 端口已有未核验监听，拒绝为任务另开浏览器")
                except urllib.error.URLError:
                    pass
                persistent = launch_managed_persistent_context(driver)
                managed = ChromeService(
                    driver, persistent.browser, persistent_context=persistent, owned=True,
                )
            managed.bind()
            context["web_browser_pid"] = str(managed.pid)
            yield managed
        finally:
            try:
                if managed is not None:
                    managed.close()
                elif driver is not None:
                    driver.stop()
            finally:
                _RUN_BROWSER_LEASE_ACTIVE.reset(token)

    return scope()


@asynccontextmanager
async def run_browser_scope(context: dict):
    """A single browser per outer run; a proven-dead owner may be relaunched."""
    if (context.get("web_execution_mode") != "headful"
            or _RUN_BROWSER_LEASE_ACTIVE.get()):
        yield
        return
    import asyncio
    token = _RUN_BROWSER_LEASE_ACTIVE.set(True)
    try:
        try:
            await asyncio.to_thread(probe_managed_chrome)
        except BrowserOwnerExitedError as error:
            # Only this exact owner and a repeated absent-PID proof may retire
            # the old generation. Query failures or another task's live browser
            # remain hard errors, never an excuse to adopt/delete their owner.
            async with shared_browser_lock(context):
                if managed_browser_identity() == error.owner:
                    await asyncio.to_thread(retire_exited_browser_owner, error.owner)
        except RuntimeError:
            # Absence of any owner is the normal first-call launch path. If an
            # owner reappears during probing, all other failures stay closed.
            if managed_browser_identity() is not None:
                raise
        else:
            # Reuse the exact verified owner without changing its profile lock.
            yield
            return
        lease = BrowserLease(context)
        async with shared_browser_lock(context):
            lease.start()
            try:
                yield lease
            finally:
                lease.close()
    finally:
        _RUN_BROWSER_LEASE_ACTIVE.reset(token)


def register_browserskill_instance(instance_id: str) -> None:
    """Record only the ID the operator has independently copied from this profile."""
    import re
    if not isinstance(instance_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", instance_id):
        raise ValueError("BrowserSkill 实例 ID 格式无效")
    root = browser_root()
    root.mkdir(parents=True, exist_ok=True)
    (root / "browserskill-instance.txt").write_text(instance_id + "\n", encoding="utf-8")
