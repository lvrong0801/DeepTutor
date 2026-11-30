import json
from pathlib import Path

from deeptutor.testlab_backend.agents.web_mcp import shared_browser


def test_headful_exploration_browser_maximizes_window_and_follows_its_size(tmp_path, monkeypatch):
    monkeypatch.setenv(shared_browser.ROOT_ENV, str(tmp_path))
    extension = tmp_path / "extension"
    extension.mkdir()
    (extension / "manifest.json").write_text(json.dumps({
        "name": "BrowserSkill", "manifest_version": 3,
    }), encoding="utf-8")

    launch = shared_browser.browser_launch_options()

    assert launch["headless"] is False
    assert launch["no_viewport"] is True
    assert "--start-maximized" in launch["args"]
    assert not any(arg.startswith("--window-size=") for arg in launch["args"])
 
