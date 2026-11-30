"""Android Host ownership, peer isolation and real preload evidence."""
import json
import os
from pathlib import Path
import subprocess

import pytest

from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import DshRunControl
from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import _android_plugin_rows


def _binding(tmp_path: Path) -> Path:
    source = tmp_path / "source-binding.json"
    source.write_text(json.dumps({
        "protocol": "testlab.android.runtime.v1", "runId": "app-loop",
        "projectId": "local-project", "userId": "local-user", "sessionId": "session-android-live",
        "executable": str(tmp_path / "mock-sdk" / "adb.exe"),
        "deviceIds": ["mock-emulator"], "auditFile": str(tmp_path / "not-shared.jsonl"),
    }), encoding="utf-8")
    return source


def test_app_binding_materializes_isolated_run_config_and_peer(tmp_path):
    execution = tmp_path / "execution"
    execution.mkdir()
    rows = _android_plugin_rows(DshRunControl(
        origin="isolated-test", learning_enabled=False, app_binding_file=_binding(tmp_path),
    ), {"project_id": "local-project", "user_id": "local-user"}, execution)
    assert len(rows) == 1
    entry = rows[0]["insert"][0]
    assert entry["id"] == "testlab-domain-android"
    config = json.loads((execution / "android-runtime-binding.json").read_text(encoding="utf-8"))
    assert config["auditFile"] == str(execution / "android-audit.jsonl")
    assert Path(entry["config"]["configFile"]).resolve() == execution / "android-runtime-binding.json"
    preload = (execution / "android-preload.cjs").read_text(encoding="utf-8")
    assert "androidPeerURLs" in preload
    assert "apiPeerURLs" not in preload
    assert "testcaseProviderToken" not in preload


def test_app_binding_rejects_other_user_without_creating_it(tmp_path):
    execution = tmp_path / "execution"
    execution.mkdir()
    with pytest.raises(ValueError, match="ownership differs"):
        _android_plugin_rows(DshRunControl(
            origin="isolated-test", learning_enabled=False, app_binding_file=_binding(tmp_path),
        ), {"project_id": "local-project", "user_id": "another-user"}, execution)
    assert not (execution / "android-runtime-binding.json").is_file()


def test_missing_app_binding_preserves_legacy_behavior():
    assert _android_plugin_rows(DshRunControl(origin="isolated-test"), {}, Path("/unused")) == []


def test_android_preload_and_compiled_package_drive_real_agentloop(tmp_path):
    execution = tmp_path / "execution"
    execution.mkdir()
    rows = _android_plugin_rows(DshRunControl(
        origin="isolated-test", learning_enabled=False, app_binding_file=_binding(tmp_path),
    ), {"project_id": "local-project", "user_id": "local-user"}, execution)
    root = Path(__file__).resolve().parents[4]
    result = subprocess.run([
        "D:/Node.js/node.exe", "--require", str(execution / "android-preload.cjs"),
        "--experimental-transform-types", "--test",
        "deeptutor/testlab_backend/dsh_plugins/domains/android/test/native.test.ts",
    ], cwd=root, env={**os.environ, "TESTLAB_ANDROID_BINDING_ENTRY": rows[0]["insert"][0]["name"]},
        capture_output=True, text=True, encoding="utf-8", timeout=40, check=False)
    assert result.returncode == 0, result.stdout[-6000:] + result.stderr[-6000:]
    assert "pass 1" in result.stdout and "fail 0" in result.stdout
