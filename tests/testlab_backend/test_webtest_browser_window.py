import importlib.util
from pathlib import Path
from unittest.mock import Mock

import pytest

from deeptutor.testlab_backend.services import webtest_workspace

ROOT = Path(__file__).resolve().parents[2]


def load_fixture_module():
    spec = importlib.util.spec_from_file_location(
        "webtest_window_conftest", ROOT / "backend" / "workspace" / "webtest" / "conftest.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("headless", [True, False])
def test_launch_only_maximizes_headful_chrome(monkeypatch, headless):
    module = load_fixture_module()
    monkeypatch.setenv("WEBTEST_HEADLESS", "1" if headless else "0")
    monkeypatch.delenv("WEBTEST_BROWSER_CHANNEL", raising=False)
    browser = Mock()
    chromium = Mock()
    chromium.launch.return_value = browser
    fixtures = module.browser.__wrapped__(Mock(chromium=chromium))
    tracked = next(fixtures)
    assert chromium.launch.call_args.kwargs == {
        "headless": headless,
        "channel": None if headless else "chrome",
        "args": [] if headless else ["--start-maximized"],
    }
    with pytest.raises(StopIteration):
        next(fixtures)
    browser.close.assert_called_once_with()
    assert tracked._headless is headless



def test_headful_context_defaults_to_window_viewport_but_preserves_explicit_settings():
    module = load_fixture_module()
    browser = Mock()
    wrapped = module._TrackedBrowser(browser, headless=False)
    for overrides, expected in (
        ({}, True),
        ({"viewport": {"width": 390, "height": 844}}, None),
        ({"no_viewport": False}, False),
        ({"no_viewport": True}, True),
    ):
        wrapped.new_context(**overrides)
        kwargs = browser.new_context.call_args.kwargs
        if expected is None:
            assert "no_viewport" not in kwargs
        else:
            assert kwargs["no_viewport"] is expected
        assert kwargs.get("viewport") == overrides.get("viewport")
    headless = module._TrackedBrowser(browser, headless=True)
    headless.new_context()
    assert "no_viewport" not in browser.new_context.call_args.kwargs


def test_rebuild_template_compiles_and_preserves_chrome_maximization():
    compile(webtest_workspace._ROOT_CONFTEST, "generated-conftest.py", "exec")
    assert 'launch_args = [] if headless else ["--start-maximized"]' in webtest_workspace._ROOT_CONFTEST
    assert 'kwargs["no_viewport"] = True' in webtest_workspace._ROOT_CONFTEST
    assert '"viewport" not in kwargs and "no_viewport" not in kwargs' in webtest_workspace._ROOT_CONFTEST
