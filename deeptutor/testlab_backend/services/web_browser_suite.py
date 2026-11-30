"""Run-scoped BrowserSkill contract for a visible Python Web-test suite.

The pytest process owns page-specific Playwright commands. This parent task owns
the BrowserSkill session and Chrome lease; they share a marked Agent Window tab,
never an arbitrary tab selected by URL. No command here can stop all sessions,
restart a daemon, or substitute an independently launched browser.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import urlparse

COMMAND_TIMEOUT_S = 75
# Strict syntax for the fixed web-suite protocol, checked by both the caller and
# the private desktop entry point. In particular, no daemon controls, browser
# flags, borrowed tabs, arbitrary CLI command, or ``session stop --all``.
_BSK_VALUE_SPECS: dict[str, tuple[str, ...]] = {
    "status": (),
    "navigate": ("--session", "--tab-id", "--wait-until", "--timeout"),
    "cooperate": ("--session", "--tab-id", "--policy", "--max-tokens"),
    "evaluate": ("--session", "--tab-id", "--context", "--observation", "--timeout"),
    "session": ("--browser", "--agent-name", "--name"),
    # Used by the isolated same-page probe, never a user-tab listing or borrow.
    "tab": ("--session", "--scope"),
}
_BSK_IDENTIFIERS = {
    "--session", "--browser", "--context", "--observation", "--agent-name", "--name",
}
_BSK_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.: -]{0,127}\Z")
_CHROME_TAB_MARKER = "deepTutorBrowserSkillTab"
_RUN_MARKER = "deepTutorRunId"
_READ_MARKER = "deepTutorBrowserSkillRead"
_LOCAL_TARGET_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://(?:127\.0\.0\.1|localhost)(?::\d{1,5})?(?:[/?#]|$)")


class BrowserSuiteError(RuntimeError):
    """An unverified external browser capability, never a business assertion."""


class BrowserSkillCommandError(BrowserSuiteError):
    """A failed bounded CLI command with sanitized diagnostic output."""

    def __init__(self, arguments: tuple[str, ...], result: subprocess.CompletedProcess[str]):
        payload = parse_cli_json(result.stdout)
        self.payload = payload if isinstance(payload, dict) else {}
        message = self.payload.get("message") or result.stderr.strip() or f"exit {result.returncode}"
        super().__init__(f"BrowserSkill {arguments[0]} 失败: {message}")
        self.arguments = arguments
        self.stdout = clipped(result.stdout)
        self.stderr = clipped(result.stderr)


def clipped(text: str | bytes | None, limit: int = 12_000) -> str:
    """Persist bounded diagnostics, not a whole page or extension secret storage."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", errors="replace")
    return (text or "")[-limit:]


def parse_cli_json(stdout: str | None) -> dict[str, Any]:
    """Only accept a complete object, never scrape a JSON-looking log line."""
    try:
        result = json.loads(stdout or "")
    except json.JSONDecodeError:
        return {}
    return result if isinstance(result, dict) else {}


def bsk_executable() -> str:
    discovered = shutil.which("bsk") or shutil.which("bsk.exe")
    if not discovered:
        raise BrowserSuiteError("可见测试要求 BrowserSkill，但未找到 bsk 可执行程序")
    return discovered


def command_environment() -> dict[str, str]:
    """Do not inherit a proxy for a local BrowserSkill daemon or CDP endpoint."""
    env = os.environ.copy()
    for key in (
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
        "http_proxy", "https_proxy", "all_proxy",
    ):
        env.pop(key, None)
    return env


def validate_bsk_arguments(arguments: tuple[str, ...]) -> tuple[str, ...]:
    """Accept only the suite's explicitly modelled BrowserSkill protocol calls.

    Validation also runs in the desktop child, after JSON parsing. No arbitrary
    URI scheme, positional action, flag injection, or future unknown option can
    silently turn this fixed entry point into a general desktop command runner.
    """
    if (not arguments or len(arguments) > 16 or "--json" in arguments
            or not all(isinstance(value, str) and 0 < len(value) <= 4096 for value in arguments)):
        raise BrowserSuiteError("BrowserSkill 参数必须是有界的非空字符串列表，且由入口统一添加 --json")
    operation = arguments[0]
    if operation not in _BSK_VALUE_SPECS:
        raise BrowserSuiteError(f"受限通道不支持 BrowserSkill {operation!r} 命令")
    positional_counts = {"status": 0, "session": 1, "navigate": 1, "cooperate": 1, "evaluate": 1, "tab": 1}
    if len(arguments) == 3 and arguments[:2] == ("session", "stop"):
        positional_counts["session"] = 2
    # Session start begins with --browser; locate its action after its options.
    limit = next((index for index, value in enumerate(arguments[1:], 1) if value.startswith("--")), len(arguments))
    positionals = list(arguments[1:limit])
    if len(positionals) != positional_counts[operation]:
        raise BrowserSuiteError(f"BrowserSkill {operation} 的固定动作参数数量不正确")
    if (len(arguments) - limit) % 2 != 0:
        raise BrowserSuiteError("BrowserSkill 选项必须全部成对提供参数值")
    options: dict[str, str] = {}
    index = limit
    while index < len(arguments):
        option = arguments[index]
        if not option.startswith("--") or option not in _BSK_VALUE_SPECS[operation]:
            raise BrowserSuiteError(f"BrowserSkill {operation} 不允许参数 {option!r}")
        if option in options or index + 1 >= len(arguments):
            raise BrowserSuiteError(f"BrowserSkill {operation} 参数 {option} 缺失或重复")
        value = arguments[index + 1]
        if value.startswith("-"):
            raise BrowserSuiteError(f"BrowserSkill {operation} 参数 {option} 的值无效")
        if option in _BSK_IDENTIFIERS and not _BSK_ID_RE.fullmatch(value):
            raise BrowserSuiteError(f"BrowserSkill {operation} 参数 {option} 的身份格式无效")
        if option == "--tab-id" and (not value.isdigit() or int(value) <= 0):
            raise BrowserSuiteError("BrowserSkill tab_id 必须为正整数")
        if option == "--max-tokens" and (not value.isdigit() or int(value) <= 0):
            raise BrowserSuiteError("BrowserSkill max-tokens 必须为正整数")
        if option == "--policy" and value not in {"strict", "target"}:
            raise BrowserSuiteError("共享套件必须显式选择 strict 或 target 控制策略")
        if option == "--wait-until" and value not in {"load", "domcontentloaded", "networkidle", "commit"}:
            raise BrowserSuiteError("BrowserSkill 导航等待阶段无效")
        if option == "--timeout" and not re.fullmatch(r"[1-9]\d{0,2}(?:ms|s)", value):
            raise BrowserSuiteError("BrowserSkill 命令超时必须为有界毫秒或秒数")
        options[option] = value
        index += 2

    if operation == "session":
        if (positionals == ["stop"] and set(options) == {"--browser"}
                or len(positionals) == 2 and positionals[0] == "stop"
                and _BSK_ID_RE.fullmatch(positionals[1]) and not options):
            return arguments
        if positionals == ["stop"]:
            raise BrowserSuiteError("只允许按本次会话 ID 精确停止")
        if positionals != ["start"]:
            raise BrowserSuiteError("只允许启动同页测试会话或按 ID 精确停止")
        if "--browser" not in options or "--incognito" in arguments:
            raise BrowserSuiteError("必须绑定专用扩展实例，且不得改变隐身权限模式")
    elif operation == "navigate":
        parsed = urlparse(positionals[0])
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
            raise BrowserSuiteError("受限导航只接受无凭据的 HTTP(S) URL")
        if "--session" not in options:
            raise BrowserSuiteError("导航必须绑定本次会话")
    elif operation == "cooperate":
        if len(arguments) < 2 or arguments[1] != "sync" or "--session" not in options:
            raise BrowserSuiteError("受限通道只允许显式会话的 cooperate sync")
    elif operation == "evaluate":
        if "--session" not in options or "--context" not in options:
            raise BrowserSuiteError("脚本必须同时指定本次会话与合作控制上下文")
        if positionals[0].startswith("--"):
            raise BrowserSuiteError("脚本表达式不得伪装成命令行选项")
    elif operation == "tab":
        if positionals != ["list"] or options.get("--scope") != "user" or set(options) != {"--session", "--scope"}:
            raise BrowserSuiteError("探针只允许一次只读 user tab 列表，不允许借用")
    elif operation == "status" and len(arguments) != 1:
        raise BrowserSuiteError("status 不接受额外参数")
    return arguments


def _direct_bsk_command(arguments: tuple[str, ...], environment: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [bsk_executable(), *arguments, "--json"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=COMMAND_TIMEOUT_S,
        env=environment, check=False,
    )


def _ipc_access_denied(result: subprocess.CompletedProcess[str]) -> bool:
    """The host must provide an authorized per-command exception, not a relay."""
    diagnostic = f"{result.stdout}\n{result.stderr}".lower()
    return (
        result.returncode != 0 and "os error 5" in diagnostic
        and "named pipe" in diagnostic and "access denied" in diagnostic
    )


def run_bsk_sync(arguments: tuple[str, ...], *, environment: dict[str, str] | None = None) -> dict[str, Any]:
    """Run a validated protocol call with no silent browser or daemon fallback."""
    arguments = validate_bsk_arguments(arguments)
    selected_environment = environment or command_environment()
    selected_environment["BSK_AUTO_START"] = "0"
    try:
        result = _direct_bsk_command(arguments, selected_environment)
    except subprocess.TimeoutExpired as exc:
        raise BrowserSuiteError(f"BrowserSkill {arguments[0]} 超过 {COMMAND_TIMEOUT_S}s，未继续执行页面操作") from exc
    if result.returncode:
        raise BrowserSkillCommandError(arguments, result)
    payload = parse_cli_json(result.stdout)
    if not payload:
        raise BrowserSuiteError(f"BrowserSkill {arguments[0]} 未返回结构化成功结果")
    return payload


def observe_bsk_sync(arguments: tuple[str, ...], result_path: str, *, local_target: str = "") -> dict[str, Any]:
    """One terminal follow-up command, with its own timeout and persisted stdout.

    The follow-up command refuses to silently target an external page after the
    test's marker was established locally. This prevents a malformed test script
    from turning the platform's BrowserSkill diagnostic into arbitrary navigation.
    """
    if local_target and not _LOCAL_TARGET_RE.match(local_target):
        raise BrowserSuiteError("隔离探针只接受本机 HTTP 地址，不改变目标站点")
    target = Path(result_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf-8") as record:
        try:
            result = run_bsk_sync(arguments)
        except BrowserSkillCommandError as exc:
            json.dump({"ok": False, "arguments": list(arguments), "stdout": exc.stdout,
                       "stderr": exc.stderr}, record, ensure_ascii=False, indent=2)
            raise
        except Exception as exc:
            json.dump({"ok": False, "arguments": list(arguments),
                       "error": f"{type(exc).__name__}: {exc}"}, record, ensure_ascii=False, indent=2)
            raise
        json.dump({"ok": True, "arguments": list(arguments), "stdout": result},
                  record, ensure_ascii=False, indent=2)
        return result


class BrowserSuitePreparation:
    """Implementation internals of a single BrowserSkill-owned Agent Window tab."""

    def __init__(self, *, instance: str, cdp_endpoint: str, base_url: str, run_identifier: str, artifact_dir: Path):
        self._arguments = (
            "session", "start", "--browser", instance, "--incognito",
            "--agent-name", "DeepTutor pytest",
            "--name", f"web-suite-{run_identifier[-24:]}",
        )
        self.instance = instance
        self.cdp_endpoint = cdp_endpoint
        self.base_url = base_url
        self.run_identifier = run_identifier
        self.artifact_dir = artifact_dir
        self.session_id = ""
        self.tab_id = 0
        self.context_id = ""
        self.run_marker = f"dt-{run_identifier}-{secrets.token_urlsafe(18)}"
        self.environment = command_environment()
        # These files are created before the first external action. A pytest
        # fixture failure cannot pretend the BrowserSkill work never happened.
        self.environment["WEBTEST_SHARED_BROWSER"] = "1"
        self.environment["WEBTEST_BROWSER_SKILL_RUNNING_PATH"] = str(artifact_dir / "pytest-running.json")
        self.environment["WEBTEST_BROWSER_SKILL_RESULT_PATH"] = str(artifact_dir / "pytest-result.json")
        self.environment["WEBTEST_BROWSER_SKILL_FOLLOWUP_PATH"] = str(artifact_dir / "browserskill-followup.json")
        self.environment["WEBTEST_BROWSER_SKILL_TAB"] = str(self.artifact_dir / "browserskill-tab.json")
        self.environment["WEBTEST_RUN_IDENTIFIER"] = run_identifier
        self.environment["WEBTEST_RUN_MARKER"] = self.run_marker
        self.environment["WEBTEST_CDP_ENDPOINT"] = cdp_endpoint
        self.environment["WEBTEST_BROWSER"] = "chrome"
        self.environment["WEBTEST_BSK_CLI"] = bsk_executable()
        self.error: BaseException | None = None
        self.events: list[dict[str, Any]] = []

    @property
    def control_arguments(self) -> tuple[str, ...]:
        return ("--session", self.session_id, "--tab-id", str(self.tab_id))

    def event(self, phase: str, **details: Any) -> None:
        self.events.append({"phase": phase, **details})

    def save(self, name: str, payload: Any) -> str:
        path = self.artifact_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return str(path)

    def prepare(self) -> dict[str, Any]:
        """Create the session, navigate, synchronize, then bind a page marker.

        The marker is both random and recoverable from the real page, so CDP can
        distinguish this task from a duplicate user tab on the same URL.
        """
        from playwright.sync_api import sync_playwright

        if not base_url_allowed(self.base_url):
            raise BrowserSuiteError("Web 套件必须有正式的 base_url，才能绑定 BrowserSkill 任务页")
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        session = run_bsk_sync(self._arguments, environment=self.environment)
        self.session_id = str(session.get("session_id") or "")
        if session.get("browser_instance_id") != self.instance or not self.session_id:
            raise BrowserSuiteError("BrowserSkill 会话未经目标专用 Chrome 实例核验")
        self.save("browserskill-session.json", {"instance": self.instance, "response": session})
        try:
            navigated = run_bsk_sync(
                ("navigate", self.base_url, "--session", self.session_id),
                environment=self.environment,
            )
            self.tab_id = int(navigated.get("tab_id") or 0)
            if self.tab_id <= 0:
                raise BrowserSuiteError("BrowserSkill 导航未返回有效任务页 tab_id")
            self.save("browserskill-tab.json", navigated)
            observed = result_with_local_diagnostics(
                ("observe", "--session", self.session_id, "--tab-id", str(self.tab_id), "--max-tokens", "1500"),
                self.artifact_dir / "browserskill-before.json", self.environment,
            )
            observation = observed.get("observation") or {}
            self.event("browserskill_before", tab_id=self.tab_id,
                       observation_id=observed.get("observation_id") or observation.get("observation_id"),
                       text=clipped(observed.get("text") or observation.get("text"), 1000))
            synchronized = run_bsk_sync(
                ("cooperate", "sync", *self.control_arguments, "--policy", "target"),
                environment=self.environment,
            )
            self.context_id = str(synchronized.get("context_id") or "")
            if not self.context_id:
                raise BrowserSuiteError("BrowserSkill 未取得本会话的合作控制上下文")
            self.save("browserskill-cooperate.json", synchronized)
            self.event("browserskill_synchronized", tab_id=self.tab_id)
            try:
                self.prepare_marker_and_context()
            except BrowserSuiteError:
                self.finish("failed")
                raise
            self.save(
                self.environment["WEBTEST_BROWSER_SKILL_RUNNING_PATH"],
                {"status": "running", "run_identifier": self.run_identifier},
            )
            return self.environment
        except BaseException as exc:
            self.error = exc
            self.finish("failed")
            raise

    def prepare_marker_and_context(self) -> None:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            connected = playwright.chromium.connect_over_cdp(self.cdp_endpoint, timeout=30_000)
            try:
                pages = [page for context in connected.contexts for page in context.pages]
                matches = [page for page in pages if page.url.startswith(self.base_url)]
                target = uniquely_bound_page(connected, self.base_url, self.cdp_endpoint)
                target.evaluate(
                    """([runMarker, surfaceMarker]) => {
                        window.__deepTutorRunMarker = runMarker;
                        document.documentElement.setAttribute('data-deep-tutor-suite', runMarker);
                        window.__deepTutorBrowserSkillTab = surfaceMarker;
                    }""", [self.run_marker, f"{self.instance}:{self.tab_id}"],
                )
                info = page_target_info(target)
                self.save("playwright-page.json", info)
                actual_tab = self.evaluate(
                    "({href:location.href, marker:window.__deepTutorRunMarker})",
                    operation="page-marker",
                )
                if actual_tab.get("marker") != self.run_marker:
                    raise BrowserSuiteError("BrowserSkill 与 Playwright 的页面标记不一致")
            finally:
                disconnect_playwright_sync(playwright)

    def evaluate(self, expression: str, *, operation: str) -> dict[str, Any]:
        """Read a controlled marker, with the full response held on disk."""
        saved = self.artifact_dir / f"browserskill-{operation}.json"
        if saved.exists():
            raise BrowserSuiteError("同一运行的 BrowserSkill 诊断动作只允许执行一次")
        return result_with_local_diagnostics(
            ("evaluate", expression, *self.control_arguments, "--context", self.context_id),
            saved, self.environment,
        )

    def finish(self, status: str) -> None:
        """Best-effort precise stop for one started session, safe during teardown."""
        if not self.session_id:
            return
        path = self.artifact_dir / "browserskill-stop.json"
        if path.exists():
            return
        try:
            stopped = run_bsk_sync(("session", "stop", self.session_id), environment=self.environment)
            path.write_text(json.dumps(stopped, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            path.write_text(json.dumps({
                "session_id": self.session_id,
                "error": f"{type(exc).__name__}: {exc}",
            }, ensure_ascii=False, indent=2), encoding="utf-8")


def result_with_local_diagnostics(arguments: tuple[str, ...], path: Path, environment: dict[str, str]) -> dict[str, Any]:
    """Save one BrowserSkill operation's raw result without a fake success state."""
    try:
        result = run_bsk_sync(arguments, environment=environment)
    except BrowserSkillCommandError as exc:
        path.write_text(json.dumps({"ok": False, "arguments": list(arguments),
                                    "stdout": exc.stdout, "stderr": exc.stderr}, ensure_ascii=False, indent=2), encoding="utf-8")
        raise
    path.write_text(json.dumps({"ok": True, "arguments": list(arguments), "result": result},
                                ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def base_url_allowed(value: str) -> bool:
    parsed = urlparse(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.hostname) and not parsed.username and not parsed.password


def uniquely_bound_page(browser, base_url: str, cdp_endpoint: str):
    """Initial identity uses the BrowserSkill-selected URL, then stores a marker.

    At this point the run owns the only Agent Window just created and a previous
    user tab may share the URL. This pre-marker helper is replaced in the product
    by the BrowserSkill/CDP numeric target-ID correlation before any modification.
    The probe documents this temporary limitation; no production fallback exists.
    """
    raise BrowserSuiteError("必须先核验 BrowserSkill tab_id 与 CDP target ID，不能按 URL 冒险接管页面")


def page_target_info(page) -> dict[str, Any]:
    session = page.context.new_cdp_session(page)
    try:
        target = session.send("Target.getTargetInfo").get("targetInfo") or {}
    finally:
        session.detach()
    return {"target_id": target.get("targetId"), "url": target.get("url"),
            "contexts": len(page.context.browser.contexts)}


def disconnect_playwright_sync(playwright) -> None:
    """Disconnect only the client driver; never Browser.close() shared Chrome."""
    playwright.stop()


def prepare_suite_environment_sync(
    *, instance: str, cdp_endpoint: str, base_url: str, run_identifier: str, artifact_dir: Path,
) -> dict[str, Any]:
    """Temporary integration target; completed after real identity verification."""
    return BrowserSuitePreparation(
        instance=instance, cdp_endpoint=cdp_endpoint,
        base_url=base_url, run_identifier=run_identifier, artifact_dir=artifact_dir,
    ).prepare()


@asynccontextmanager
async def visible_suite_browser(project, web_test, *, execution_config: dict,
                                run_identifier: str, artifact_root: Path) -> AsyncIterator[dict[str, str]]:
    """Yield scoped environment to the unchanged pytest/Allure process runner."""
    import asyncio
    from deeptutor.testlab_backend.agents.web_mcp.browser_execution import ensure_headful_prerequisites
    from deeptutor.testlab_backend.agents.web_mcp.shared_browser import (
        BSK_INSTANCE_ENV, CDP_ENV, browser_allocation, run_browser_scope,
    )

    async with run_browser_scope({"web_execution_mode": "headful"}):
        await ensure_headful_prerequisites("web_agent", {"configurable": {"web_execution_mode": "headful"}})
        allocation = browser_allocation()
        preparation = await asyncio.to_thread(
            prepare_suite_environment_sync,
            instance=allocation[BSK_INSTANCE_ENV], cdp_endpoint=allocation[CDP_ENV],
            base_url=str(execution_config["base_url"]), run_identifier=run_identifier,
            artifact_dir=artifact_root / "browser-coordination",
        )
        yield preparation
