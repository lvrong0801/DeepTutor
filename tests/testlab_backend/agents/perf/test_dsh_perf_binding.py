import json
import os
from pathlib import Path
import subprocess
import pytest
from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import DshRunControl
from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import _perf_plugin_rows


def _binding(path: Path):
    path.write_text(json.dumps({
        "protocol": "testlab.perf.runtime.v1", "runId": "perf-local",
        "projectId": "PERF-LOCAL", "userId": "local-user", "sessionId": "session-perf-live",
        "modelId": "Kimi-K3", "keyCount": 1, "runner": "aliyun-pressure-host",
        "tiers": [64, 128, 129, 64, 1], "purpose": "baseline",
        "outputRoot": "/model-must-not-select-this", "durationSeconds": 180,
    }), encoding="utf-8")


def test_perf_binding_materializes_execution_owned_plan(tmp_path):
    _binding(tmp_path / "source.json")
    execution = tmp_path / "run"
    execution.mkdir()
    rows = _perf_plugin_rows(DshRunControl(origin="isolated-test", perf_binding_file=tmp_path / "source.json"), {
        "project_id": "PERF-LOCAL", "user_id": "local-user",
    }, execution)
    assert len(rows) == 1
    persisted = json.loads((execution / "perf-runtime-binding.json").read_text(encoding="utf-8"))
    assert persisted["outputRoot"] == str(execution / "perf-plan")
    preload = (execution / "perf-preload.cjs").read_text(encoding="utf-8")
    assert "perfPeerURLs" in preload and "infraPeerURLs" not in preload


def test_perf_binding_rejects_wrong_owner_and_missing_binding(tmp_path):
    assert _perf_plugin_rows(DshRunControl(origin="isolated-test"), {}, tmp_path) == []
    _binding(tmp_path / "source.json")
    with pytest.raises(ValueError, match="ownership differs"):
        _perf_plugin_rows(DshRunControl(origin="isolated-test", perf_binding_file=tmp_path / "source.json"), {
            "project_id": "PERF-OTHER", "user_id": "local-user",
        }, tmp_path)


def test_actual_host_consumes_compiled_perf_plugin_with_native_cap(tmp_path):
    _binding(tmp_path / "source.json")
    execution = tmp_path / "run"
    execution.mkdir()
    rows = _perf_plugin_rows(DshRunControl(origin="isolated-test", perf_binding_file=tmp_path / "source.json"), {
        "project_id": "PERF-LOCAL", "user_id": "local-user",
    }, execution)
    result = subprocess.run([
        "D:/Node.js/node.exe", "--require", str(execution / "perf-preload.cjs"),
        "--experimental-transform-types", "--test",
        "deeptutor/testlab_backend/dsh_plugins/domains/perf/test/native.test.ts",
    ], cwd=Path(__file__).resolve().parents[4],
       env={**os.environ, "TESTLAB_PERF_BINDING_ENTRY": rows[0]["insert"][0]["name"]},
       capture_output=True, text=True, encoding="utf-8", timeout=45, check=False)
    assert result.returncode == 0, result.stdout[-6000:] + result.stderr[-3000:]
    assert "pass 1" in result.stdout and "fail 0" in result.stdout
