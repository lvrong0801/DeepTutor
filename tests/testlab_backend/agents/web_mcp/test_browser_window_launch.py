import json
from pathlib import Path

import pytest

from deeptutor.testlab_backend.agents.web_mcp import shared_browser


def _prepare_browser_root(tmp_path, monkeypatch):
    monkeypatch.setenv(shared_browser.ROOT_ENV, str(tmp_path))
    extension = tmp_path / "extension"
    extension.mkdir(exist_ok=True)
    (extension / "manifest.json").write_text(json.dumps({
        "name": "BrowserSkill", "manifest_version": 3,
    }), encoding="utf-8")
    monkeypatch.setenv(shared_browser.PROFILE_ENV, str(tmp_path / "profile"))


def test_headful_exploration_browser_maximizes_window_and_follows_its_size(tmp_path, monkeypatch):
    _prepare_browser_root(tmp_path, monkeypatch)

    launch = shared_browser.browser_launch_options()

    assert launch["headless"] is False
    assert launch["no_viewport"] is True
    assert "--start-maximized" in launch["args"]
    assert not any(arg.startswith("--window-size=") for arg in launch["args"])


def test_headful_launch_keeps_os_sandbox_so_chrome_hides_the_flag_warning(tmp_path, monkeypatch):
    """Playwright adds --no-sandbox unless chromiumSandbox === true.

    Chrome renders a red "unsupported command line flag: --no-sandbox" bar on
    top of every window when it sees that flag, which users reported as the
    browser misbehaving. Keeping the sandbox opted in removes the flag.
    """
    _prepare_browser_root(tmp_path, monkeypatch)

    launch = shared_browser.browser_launch_options()

    assert launch["chromium_sandbox"] is True
    assert "--no-sandbox" not in launch["args"]
    assert not any(arg.startswith("--disable-setuid-sandbox") for arg in launch["args"])


class _FakeDriver:
    def __init__(self, fail_when_sandboxed: bool):
        self.calls: list[dict] = []
        self._fail_when_sandboxed = fail_when_sandboxed
        self.chromium = self

    def launch_persistent_context(self, **kwargs):
        self.calls.append(kwargs)
        if self._fail_when_sandboxed and kwargs.get("chromium_sandbox") is True:
            raise RuntimeError("Failed to launch the browser process. exitCode=2147483651")
        return f"context-{len(self.calls)}"


def test_launch_uses_the_sandbox_when_the_host_supports_it(tmp_path, monkeypatch):
    _prepare_browser_root(tmp_path, monkeypatch)
    driver = _FakeDriver(fail_when_sandboxed=False)

    context = shared_browser.launch_managed_persistent_context(driver)

    assert context == "context-1"
    assert len(driver.calls) == 1
    assert driver.calls[0]["chromium_sandbox"] is True


def test_launch_falls_back_once_when_the_host_cannot_create_the_sandbox(
    tmp_path, monkeypatch, caplog,
):
    """A host that cannot start a sandboxed Chrome must not lose headful runs."""
    _prepare_browser_root(tmp_path, monkeypatch)
    driver = _FakeDriver(fail_when_sandboxed=True)

    with caplog.at_level("WARNING", logger=shared_browser.__name__):
        context = shared_browser.launch_managed_persistent_context(driver)

    assert context == "context-2"
    assert len(driver.calls) == 2
    assert driver.calls[0]["chromium_sandbox"] is True
    assert driver.calls[1]["chromium_sandbox"] is False
    assert "回退为 --no-sandbox" in caplog.text


def test_fallback_failure_is_not_retried_again(tmp_path, monkeypatch):
    """Without the sandbox there is nothing left to fall back to."""
    _prepare_browser_root(tmp_path, monkeypatch)

    class _AlwaysFailing(_FakeDriver):
        def launch_persistent_context(self, **kwargs):
            self.calls.append(kwargs)
            raise RuntimeError("no Chrome available")

    driver = _AlwaysFailing(fail_when_sandboxed=True)

    with pytest.raises(RuntimeError, match="no Chrome available"):
        shared_browser.launch_managed_persistent_context(driver)

    assert len(driver.calls) == 2
    assert driver.calls[1]["chromium_sandbox"] is False
