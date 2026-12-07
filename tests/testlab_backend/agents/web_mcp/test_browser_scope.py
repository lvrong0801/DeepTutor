"""Per-run headful browser lifetime; no real browser is created in these tests."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deeptutor.testlab_backend.agents.web_mcp import shared_browser


@pytest.fixture
def browser_files(monkeypatch, tmp_path):
    root = tmp_path / "browser"
    profile = root / "chrome-profile"
    monkeypatch.setenv("TESTLAB_WEB_BROWSER_ROOT", str(root))
    monkeypatch.setenv("TESTLAB_WEB_BROWSER_PROFILE_DIR", str(profile))
    monkeypatch.setenv("TESTLAB_WEB_BSK_INSTANCE_ID", "browser-skill-test")
    # Never let a real user's 9222 endpoint affect this offline fixture.
    monkeypatch.setenv("TESTLAB_WEB_CDP_ENDPOINT", "http://127.0.0.1:65535")
    extension = tmp_path / "extension"
    extension.mkdir()
    (extension / "manifest.json").write_text(json.dumps({
        "manifest_version": 3, "name": "BrowserSkill", "version": "0.4.2",
    }), encoding="utf-8")
    monkeypatch.setenv("TESTLAB_WEB_EXTENSION_DIR", str(extension))
    monkeypatch.delenv("TESTLAB_CHROME_EXECUTABLE", raising=False)
    return root, profile


@pytest.fixture
def chrome_double(monkeypatch, browser_files):
    root, profile = browser_files
    calls = []
    popup = SimpleNamespace(
        goto=lambda url: calls.append(("popup", url)),
        wait_for_load_state=lambda _state: None,
        locator=lambda _selector: SimpleNamespace(
            inner_text=lambda timeout: "BrowserSkill\n实例 ID\nbrowser-skill-test",
        ),
        close=lambda: calls.append("popup_close"),
    )
    context = SimpleNamespace(
        browser=None, new_page=lambda: popup,
        new_cdp_session=lambda page: Cdp(target_bound=page is popup),
        close=lambda: calls.append("context_close"),
    )

    class Cdp:
        def __init__(self, *, target_bound=False):
            self.target_bound = target_bound

        def send(self, method, params=None):
            if method == "SystemInfo.getProcessInfo":
                return {"processInfo": [{"type": "browser", "id": 4242}]}
            if method == "Extensions.loadUnpacked":
                calls.append(("reload_extension", params["path"]))
                return {"id": "lodnnpjhekgflffdoecenoobdpodhpbi"}
            if method == "Browser.getWindowForTarget":
                assert self.target_bound, "Chrome 的窗口查询必须绑定具体任务页 target"
                calls.append(("window_state", "normal"))
                return {"windowId": 17, "bounds": {"windowState": "normal"}}
            if method == "Browser.setWindowBounds":
                calls.append(("window_state", params["bounds"]["windowState"]))
                return {}
            raise AssertionError(method)

        def detach(self):
            calls.append("cdp_detach")

    browser = SimpleNamespace(
        contexts=[context], new_browser_cdp_session=lambda: Cdp(),
        close=lambda: calls.append("browser_close"),
    )
    context.browser = browser
    driver = SimpleNamespace(stop=lambda: calls.append("driver_stop"))
    driver.chromium = SimpleNamespace(
        launch_persistent_context=lambda **kwargs: calls.append(("launch", kwargs)) or context,
        connect_over_cdp=lambda endpoint, timeout: browser,
    )
    monkeypatch.setitem(sys.modules, "playwright.sync_api", SimpleNamespace(
        sync_playwright=lambda: SimpleNamespace(start=lambda: driver),
    ))
    facts = {
        "pid": 4242, "executable_path": "chrome.exe",
        "command_line": f"chrome --user-data-dir={profile} --remote-debugging-port=65535",
        "created_at": 1234.0,
    }
    query = SimpleNamespace(error=None, facts=facts)
    monkeypatch.setattr(shared_browser, "_process_query", lambda _pid: query)
    status = {"browsers": [{"instance_id": "browser-skill-test", "extension_version": "0.4.2",
                            "version_skew": False, "unresponsive": False}]}
    from deeptutor.testlab_backend.services import web_browser_suite
    monkeypatch.setattr(web_browser_suite, "run_bsk_sync", lambda arguments: status)
    return root, profile, calls, driver, status, query


@pytest.mark.asyncio
async def test_run_creates_one_persistent_browser_and_closes_it(monkeypatch, chrome_double):
    root, profile, calls, driver, _status, _query = chrome_double
    async with shared_browser.run_browser_scope({"web_execution_mode": "headful"}):
        assert shared_browser.browserskill_instance() == "browser-skill-test"
        assert "context_close" not in calls
    launch = next(value for name, value in calls if name == "launch")
    assert launch["user_data_dir"] == str(profile)
    assert launch["headless"] is False
    assert "--load-extension" not in " ".join(launch["args"])
    assert "--enable-unsafe-extension-debugging" in launch["args"]
    assert ("window_state", "maximized") in calls
    assert calls.index(("window_state", "maximized")) < calls.index("popup_close")
    assert calls[-1] == "driver_stop"
    assert calls.count("context_close") == 1
    assert shared_browser.managed_browser_identity() is None


@pytest.mark.asyncio
async def test_existing_owner_refreshes_stale_extension_before_reuse(chrome_double, monkeypatch):
    """旧 Chrome 里的旧扩展必须刷新到磁盘版本，不得永久复用失配世代。"""
    root, profile, calls, driver, _status, _query = chrome_double
    root.mkdir(parents=True, exist_ok=True)
    old = {
        "pid": 4242, "profile_dir": str(profile), "cdp_endpoint": shared_browser.cdp_endpoint(),
        "executable_path": "chrome.exe", "created_at": 1234.0,
        "launch_id": "existing-generation", "extension_id": "lodnnpjhekgflffdoecenoobdpodhpbi",
        "extension_instance": "browser-skill-test",
    }
    (root / "browser-owner.json").write_text(json.dumps(old), encoding="utf-8")
    extension, _manifest = shared_browser.extension_manifest()
    (extension / "manifest.json").write_text(json.dumps({
        "manifest_version": 3, "name": "BrowserSkill", "version": "0.5.0",
    }), encoding="utf-8")
    states = iter([
        {"browsers": [{"instance_id": "browser-skill-test", "extension_version": "0.4.2",
                       "version_skew": True, "unresponsive": False}]},
        {"browsers": [{"instance_id": "browser-skill-test", "extension_version": "0.5.0",
                       "version_skew": False, "unresponsive": False}]},
    ])
    from deeptutor.testlab_backend.services import web_browser_suite
    monkeypatch.setattr(web_browser_suite, "run_bsk_sync", lambda arguments: next(states))
    browser = driver.chromium.connect_over_cdp("endpoint", 1)
    service = shared_browser.ChromeService(
        driver, browser, persistent_context=browser.contexts[0], owned=False,
        pid=4242, launch_id="existing-generation",
    )
    service.bind()
    assert calls.count(("reload_extension", str(extension))) == 1
    assert ("window_state", "maximized") in calls
    owner = shared_browser.managed_browser_identity()
    assert owner["launch_id"] == "existing-generation"
    assert owner["extension_instance"] == "browser-skill-test"


@pytest.mark.asyncio
async def test_persistent_version_mismatch_still_fails_with_real_versions(chrome_double, monkeypatch):
    root, profile, calls, driver, _status, _query = chrome_double
    root.mkdir(parents=True, exist_ok=True)
    old = {
        "pid": 4242, "profile_dir": str(profile), "cdp_endpoint": shared_browser.cdp_endpoint(),
        "executable_path": "chrome.exe", "created_at": 1234.0,
        "launch_id": "existing-generation", "extension_id": "lodnnpjhekgflffdoecenoobdpodhpbi",
        "extension_instance": "browser-skill-test",
    }
    (root / "browser-owner.json").write_text(json.dumps(old), encoding="utf-8")
    extension, _manifest = shared_browser.extension_manifest()
    (extension / "manifest.json").write_text(json.dumps({
        "manifest_version": 3, "name": "BrowserSkill", "version": "0.5.0",
    }), encoding="utf-8")
    from deeptutor.testlab_backend.services import web_browser_suite
    monkeypatch.setattr(web_browser_suite, "run_bsk_sync", lambda arguments: {
        "browsers": [{"instance_id": "browser-skill-test", "extension_version": "0.4.2",
                      "version_skew": True, "unresponsive": False}],
    })
    browser = driver.chromium.connect_over_cdp("endpoint", 1)
    service = shared_browser.ChromeService(
        driver, browser, persistent_context=browser.contexts[0], owned=False,
    )
    with pytest.raises(RuntimeError, match="磁盘=0.5.0.*页面=0.4.2"):
        service.bind()
    assert calls.count(("reload_extension", str(extension))) == 1


@pytest.mark.asyncio
async def test_cold_start_repairs_profile_stale_extension_once(chrome_double, monkeypatch):
    """Fresh owner metadata must not undo the official extension-directory upgrade."""
    _root, _profile, calls, driver, status, query = chrome_double
    extension, _manifest = shared_browser.extension_manifest()
    (extension / "manifest.json").write_text(json.dumps({
        "manifest_version": 3, "name": "BrowserSkill", "version": "0.5.0",
    }), encoding="utf-8")
    status["browsers"][0].update(extension_version="0.4.2", version_skew=True)

    def reload_on_first_old_page(arguments):
        reloads = [call for call in calls if call[0] == "reload_extension"]
        if len(reloads) >= 2:
            # The same popup and daemon instance are retained across the reload;
            # only the verified in-memory extension version changes.
            status["browsers"][0].update(extension_version="0.5.0", version_skew=False)
        return status

    from deeptutor.testlab_backend.services import web_browser_suite
    monkeypatch.setattr(web_browser_suite, "run_bsk_sync", reload_on_first_old_page)
    async with shared_browser.run_browser_scope({"web_execution_mode": "headful"}):
        assert shared_browser.browserskill_instance() == "browser-skill-test"
    assert calls.count(("reload_extension", str(extension))) == 2
    assert calls.count("context_close") == 1
    assert calls[-1] == "driver_stop"


@pytest.mark.asyncio
async def test_cold_start_failed_reload_still_closes_browser_without_stale_registration(chrome_double, monkeypatch):
    _root, _profile, calls, _driver, status, _query = chrome_double
    extension, _manifest = shared_browser.extension_manifest()
    (extension / "manifest.json").write_text(json.dumps({
        "manifest_version": 3, "name": "BrowserSkill", "version": "0.5.0",
    }), encoding="utf-8")
    status["browsers"][0].update(extension_version="0.4.2", version_skew=True)
    from deeptutor.testlab_backend.services import web_browser_suite
    monkeypatch.setattr(web_browser_suite, "run_bsk_sync", lambda _args: status)
    with pytest.raises(RuntimeError, match="磁盘=0.5.0.*页面=0.4.2"):
        async with shared_browser.run_browser_scope({"web_execution_mode": "headful"}):
            pass
    assert calls.count(("reload_extension", str(extension))) == 2, "首次加载与唯一一次受控重载"
    assert calls.count("context_close") == 1
    assert calls[-1] == "driver_stop"
    assert shared_browser.managed_browser_identity() is None


@pytest.mark.asyncio
async def test_definitively_exited_browser_is_relaunched_by_the_current_tool_call(chrome_double):
    root, profile, calls, _driver, _status, _query = chrome_double
    root.mkdir(parents=True, exist_ok=True)
    old = {
        "pid": 14956, "profile_dir": str(profile), "cdp_endpoint": shared_browser.cdp_endpoint(),
        "executable_path": "chrome.exe", "created_at": 123.0,
        "launch_id": "dead-generation", "extension_id": "extension-dead",
        "extension_instance": "dead-instance",
    }
    (root / "browser-owner.json").write_text(json.dumps(old), encoding="utf-8")
    live = shared_browser._process_query(4242)

    def query(pid):
        if pid == old["pid"]:
            return SimpleNamespace(error=None, facts=None)
        return live

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(shared_browser, "_process_query", query)
    try:
        async with shared_browser.run_browser_scope({"web_execution_mode": "headful"}):
            assert shared_browser.managed_browser_identity()["pid"] == 4242
        assert not (root / "browser-owner.json").exists()
        assert json.loads((root / "browser-owner.retired-dead-generation.json").read_text(encoding="utf-8"))["pid"] == old["pid"]
        assert any(name == "launch" for name, _value in calls)
    finally:
        monkeypatch.undo()


@pytest.mark.asyncio
async def test_same_process_nested_run_reuses_the_chrome(chrome_double):
    launch_count = []
    context = {
        "web_execution_mode": "headful", "browser_auth_dataset": "site-accounts",
        "browser_auth_row": "0", "browser_lock_scope": "outer-lease",
    }
    async with shared_browser.run_browser_scope(context) as outer:
        launch_count.append(outer is not None)
        # A nested owner branch with a distinct local identifier still shares
        # this proxy process and credential, not another execution's role.
        async with shared_browser.run_browser_scope({
            **context, "browser_lock_scope": "inner-lease",
        }) as inner:
            assert inner is None
        assert shared_browser.managed_browser_identity()["launch_id"]
    assert launch_count == [True]
    assert len([entry for entry in chrome_double[2] if isinstance(entry, tuple) and entry[0] == "launch"]) == 1
    assert shared_browser.managed_browser_identity() is None


@pytest.mark.asyncio
async def test_unknown_process_query_never_deletes_the_existing_owner(browser_files):
    root, profile = browser_files
    root.mkdir(parents=True, exist_ok=True)
    old = {
        "pid": 14956, "profile_dir": str(profile), "cdp_endpoint": shared_browser.cdp_endpoint(),
        "executable_path": "chrome.exe", "created_at": 123.0,
        "launch_id": "unknown-generation", "extension_id": "extension-unknown",
        "extension_instance": "unknown-instance",
    }
    (root / "browser-owner.json").write_text(json.dumps(old), encoding="utf-8")
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(shared_browser, "_process_query", lambda _pid: SimpleNamespace(error="query_timeout", facts=None))
    try:
        with pytest.raises(RuntimeError, match="暂时无法读取|进程查询暂不可用|暂时无法确定"):
            async with shared_browser.run_browser_scope({"web_execution_mode": "headful"}):
                pass
        assert (root / "browser-owner.json").is_file()
        assert not (root / "browser-owner.retired-unknown-generation.json").exists()
    finally:
        monkeypatch.undo()


@pytest.mark.asyncio
async def test_extension_binding_failure_still_closes_only_owned_chrome(chrome_double):
    from deeptutor.testlab_backend.services import web_browser_suite
    raise_binding = RuntimeError("extension missing")
    web_browser_suite.run_bsk_sync = Mock(side_effect=raise_binding)
    with pytest.raises(RuntimeError, match="extension missing"):
        async with shared_browser.run_browser_scope({"web_execution_mode": "headful"}):
            pass
    assert chrome_double[2][-1] == "driver_stop"
    assert "context_close" in chrome_double[2]


@pytest.mark.asyncio
async def test_existing_browser_is_reused_not_closed(monkeypatch, browser_files):
    monkeypatch.setattr(shared_browser, "probe_managed_chrome", lambda: {
        "pid": 4242, "browser": "Chrome/157", "managed": True,
    })
    # One BrowserSkill connection owns its native session. Reusing a healthy
    # dedicated browser does not require a second lock or any storage injection.
    monkeypatch.setattr(shared_browser, "shared_browser_lock", Mock(
        side_effect=AssertionError("existingBrowserSkill owner must not be relocked"),
    ))
    async with shared_browser.run_browser_scope({"web_execution_mode": "headful"}) as lease:
        assert lease is None


@pytest.mark.asyncio
async def test_non_headful_run_does_not_launch_or_lock(monkeypatch):
    monkeypatch.setattr(shared_browser, "probe_managed_chrome", Mock(
        side_effect=AssertionError("headless must not require a Chrome"),
    ))
    async with shared_browser.run_browser_scope({"web_execution_mode": "headless"}):
        pass


def test_sync_driver_has_no_private_event_loop_or_bridge():
    source = Path(shared_browser.__file__).read_text(encoding="utf-8")
    assert "playwright.async_api" not in source
    assert "ThreadPoolExecutor" not in source
    assert "run_until_complete" not in source


@pytest.mark.skipif(not (Path(shared_browser.__file__).parents[4] / "deeptutor" / "runtime" / "home.py").is_file(), reason="独立运行环境缺少启动器依赖")
def test_platform_boot_does_not_create_chrome(monkeypatch):
    from scripts import testlab_stack as stack
    chrome = stack.Service("shared_chrome", "test Chrome", 9222, "/json/version")
    backend = stack.Service("backend_8200", "backend", 8200, "/health")
    monkeypatch.delenv("TESTLAB_ENABLE_SHARED_CHROME", raising=False)
    monkeypatch.setattr(stack, "selected_services", lambda _args: ([chrome, backend], {"shared_chrome", "backend_8200"}))
    monkeypatch.setattr(stack, "launch_shared_chrome", Mock(side_effect=AssertionError("boot must not launch Chrome")))
    monkeypatch.setattr(stack, "ensure_testlab_dependencies", lambda _services: None)
    monkeypatch.setattr(stack, "health_ok", lambda _service: True)
    args = SimpleNamespace(action="start", only=None, web_mode="start", mcp=False, foreground=False)
    assert stack.cmd_start(args) == 0
    stack.launch_shared_chrome.assert_not_called()


@pytest.mark.skipif(not (Path(shared_browser.__file__).parents[4] / "deeptutor" / "runtime" / "home.py").is_file(), reason="独立运行环境缺少启动器依赖")
def test_foreground_start_reaches_process_creation(monkeypatch):
    from scripts import testlab_stack as stack
    backend = stack.Service("backend_8200", "backend", 8200, "/health")
    healthy = set()
    monkeypatch.setattr(stack, "selected_services", lambda _args: ([backend], {backend.key}))
    monkeypatch.setattr(stack, "ensure_testlab_dependencies", lambda _services: None)
    monkeypatch.setattr(stack, "shared_chrome_enabled", lambda: False)
    monkeypatch.setattr(stack, "read_pid", lambda _service: None)
    monkeypatch.setattr(stack, "port_in_use", lambda _port: False)
    monkeypatch.setattr(stack, "health_ok", lambda _service, *_args: backend.key in healthy)
    monkeypatch.setattr(stack, "wait_healthy", lambda *_args: healthy.add(backend.key) or True)
    monkeypatch.setattr(stack, "spawn", Mock(return_value=4421))
    monkeypatch.setattr(stack, "follow", Mock(return_value=0))
    args = SimpleNamespace(action="start", only=None, web_mode="start", mcp=False, foreground=True)
    assert stack.cmd_start(args) == 0
    stack.spawn.assert_called_once_with(backend, foreground=True, launch_id=None)
