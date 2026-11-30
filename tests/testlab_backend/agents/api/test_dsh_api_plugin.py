"""API domain Host binding, peer and no-cross-scope regression contracts."""
import json
import os
from pathlib import Path
import subprocess

import pytest

from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import DshRunControl
from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import _api_plugin_rows


def _binding(tmp_path: Path) -> Path:
    source = tmp_path / "source-binding.json"
    source.write_text(json.dumps({
        "protocol": "testlab.api.runtime.v1", "runId": "api-run",
        "projectId": "local-project", "userId": "local-user",
        "sessionId": "session-api", "auditFile": str(tmp_path / "never-outside.jsonl"),
        "targets": [{"origin": "http://127.0.0.1:9999", "pathPrefix": "/", "methods": ["GET"]}],
    }), encoding="utf-8")
    return source


def _control(path: Path) -> DshRunControl:
    return DshRunControl(origin="isolated-test", learning_enabled=False, api_binding_file=path)


def test_api_binding_materializes_execution_owned_config_and_peer(tmp_path):
    execution = tmp_path / "execution"
    execution.mkdir()
    rows = _api_plugin_rows(_control(_binding(tmp_path)), {
        "project_id": "local-project", "user_id": "local-user",
    }, execution)
    assert len(rows) == 1
    entry = rows[0]["insert"][0]
    assert entry["id"] == "testlab-domain-api"
    assert entry["name"].endswith("/api/lib/index.js")
    generated = execution / "api-runtime-binding.json"
    persisted = json.loads(generated.read_text(encoding="utf-8"))
    assert persisted["auditFile"] == str(execution / "api-audit.jsonl")
    assert persisted["projectId"] == "local-project"
    assert Path(entry["config"]["configFile"]).resolve() == generated
    preload = (execution / "api-preload.cjs").read_text(encoding="utf-8")
    assert "apiPeerURLs" in preload
    assert "webPeerURLs" not in preload
    assert "testcaseProviderToken" not in preload
    assert "@deepseek-ai/dsh-tools" in preload
    original = json.loads(_binding(tmp_path).read_text(encoding="utf-8"))
    assert original["auditFile"] != persisted["auditFile"], "source binding is never rewritten"


def test_api_binding_rejects_cross_project_before_creating_files(tmp_path):
    execution = tmp_path / "execution"
    execution.mkdir()
    with pytest.raises(ValueError, match="ownership differs"):
        _api_plugin_rows(_control(_binding(tmp_path)), {
            "project_id": "different-project", "user_id": "local-user",
        }, execution)
    assert not (execution / "api-runtime-binding.json").is_file()
    assert not (execution / "api-preload.cjs").is_file()


def test_missing_api_binding_does_not_add_capabilities():
    assert _api_plugin_rows(DshRunControl(origin="isolated-test", learning_enabled=False), {}, Path("/unused")) == []


def test_api_preload_and_compiled_package_drive_real_agentloop(tmp_path):
    execution = tmp_path / "execution"
    execution.mkdir()
    rows = _api_plugin_rows(_control(_binding(tmp_path)), {
        "project_id": "local-project", "user_id": "local-user",
    }, execution)
    entry = rows[0]["insert"][0]
    repo = Path(__file__).resolve().parents[4]
    output = subprocess.run([
        "D:/Node.js/node.exe", "--require", str(execution / "api-preload.cjs"),
        "--experimental-transform-types", "--test",
        "deeptutor/testlab_backend/dsh_plugins/domains/api/test/agent-loop.test.ts",
    ], cwd=repo, env={**os.environ, "TESTLAB_API_BINDING_ENTRY": entry["name"]},
        capture_output=True, text=True, encoding="utf-8", timeout=40, check=False)
    assert output.returncode == 0, output.stdout[-6000:] + output.stderr[-6000:]
    assert "pass 1" in output.stdout and "fail 0" in output.stdout
