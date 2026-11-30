import json
from pathlib import Path
import pytest
from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import DshRunControl
from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import _infra_plugin_rows


def binding(tmp_path: Path) -> Path:
    path = tmp_path / "input.json"
    path.write_text(json.dumps({
        "protocol": "testlab.infra.runtime.v1", "runId": "r1",
        "projectId": "INFRA-LOCAL", "userId": "local-user", "sessionId": "session-infra",
        "targetId": "00000000-0000-4000-8000-000000000001", "targetName": "local-sqlite",
        "workspaceRoot": str(tmp_path), "databaseFile": str(tmp_path / "seed.db"), "queryMaxBytes": 8192,
    }), encoding="utf-8")
    return path


def test_infra_binding_materializes_only_authorized_peer_and_execution_config(tmp_path):
    execution = tmp_path / "run"
    execution.mkdir()
    rows = _infra_plugin_rows(DshRunControl(origin="isolated-test", infra_binding_file=binding(tmp_path)), {
        "project_id": "INFRA-LOCAL", "user_id": "local-user",
    }, execution)
    assert len(rows) == 1
    entry = rows[0]["insert"][0]
    assert entry["id"] == "testlab-domain-infra"
    config = Path(entry["config"]["configFile"])
    assert config.parent == execution.resolve()
    text = (execution / "infra-preload.cjs").read_text(encoding="utf-8")
    assert "infraPeerURLs" in text
    assert "apiPeerURLs" not in text and "androidPeerURLs" not in text
    assert "testcaseProviderToken" not in text


def test_infra_binding_rejects_cross_project_or_user():
    with pytest.raises(ValueError, match="ownership differs"):
        _infra_plugin_rows(DshRunControl(origin="isolated-test", infra_binding_file=binding(Path.cwd())), {
            "project_id": "another-project", "user_id": "local-user",
        }, Path.cwd())


def test_missing_infra_binding_keeps_existing_tools():
    assert _infra_plugin_rows(DshRunControl(origin="isolated-test"), {}, Path("/unused")) == []
