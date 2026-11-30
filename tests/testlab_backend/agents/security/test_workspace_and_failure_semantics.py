import json

import pytest

from deeptutor.testlab_backend.agents.tools.security import _workspace, recon_tools


def test_security_outputs_never_escape_workspace(tmp_path):
    root = tmp_path / "security"
    inside = _workspace.safe_workspace_path("child/result.json", root=root)
    absolute_inside = _workspace.safe_workspace_path(inside, root=root)
    assert inside == absolute_inside == (root / "child/result.json").resolve()
    assert not root.exists() and not inside.parent.exists(), "validation must not create a stray directory"
    for candidate in ("../outside.json", "../../outside.json", str(tmp_path / "outside.json"), "", "."):
        with pytest.raises(ValueError):
            _workspace.safe_workspace_path(candidate, root=root)


@pytest.mark.asyncio
async def test_unavailable_fingerprint_tools_return_failed_without_network_or_false_success(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(recon_tools, "SECURITY_WORKSPACE", tmp_path)
    def unavailable(command, timeout=300, cwd=None):
        calls.append(command)
        return {"success": False, "error": "command unavailable"}
    monkeypatch.setattr(recon_tools, "_run_command", unavailable)
    raw = await recon_tools._recon_fingerprint_impl("http://127.0.0.1/untested", output_file="fingerprint-failure.json")
    result = json.loads(raw)
    assert result["success"] is False
    assert {row["tool"] for row in result["errors"]} == {"httpx", "whatweb", "wafw00f"}
    assert [command[0] for command in calls] == ["httpx", "whatweb", "wafw00f"]
    assert (tmp_path / "fingerprint-failure.json").is_file()
    # A path violation is rejected before any candidate scan subprocess runs.
    previous = len(calls)
    with pytest.raises(ValueError):
        await recon_tools._recon_fingerprint_impl("http://127.0.0.1/untested", output_file="../outside.json")
    with pytest.raises(ValueError):
        await recon_tools._recon_subdomains_impl("untested.invalid", output_file="../outside.json")
    assert len(calls) == previous
