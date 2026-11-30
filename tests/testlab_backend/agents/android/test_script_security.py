"""Android script target authorization and execution-path boundaries."""
import json

import pytest
from types import SimpleNamespace
from unittest.mock import Mock

from deeptutor.testlab_backend.agents.android.tools import execution_tools as tools


def test_only_workspace_js_scripts_are_accepted(tmp_path):
    root = tmp_path / "android"
    candidate = tools._safe_android_script_path(root, "tests/android.spec.ts")
    assert candidate == root.resolve() / "tests" / "android.spec.ts"
    with pytest.raises(PermissionError, match="workspace"):
        tools._safe_android_script_path(root, tmp_path / "outside.ts")
    with pytest.raises(ValueError, match="JavaScript或TypeScript"):
        tools._safe_android_script_path(root, "tests/not-a-script.py")


@pytest.mark.asyncio
async def test_outside_script_never_reaches_subprocess(monkeypatch, tmp_path):
    root = tmp_path / "android"
    root.mkdir()
    outside = tmp_path / "outside.spec.ts"
    outside.write_text("not an authorized script")
    run = Mock()
    monkeypatch.setattr(tools, "_workspace_root", lambda: root)
    monkeypatch.setattr(tools.subprocess, "run", run)
    result = json.loads(await tools.execute_android_script.ainvoke({
        "local_script_path": str(outside), "project_identifier": "local-app-project",
    }))
    assert result["success"] is False
    run.assert_not_called()


@pytest.mark.asyncio
async def test_workspace_script_retains_existing_execution_contract(monkeypatch, tmp_path):
    root = tmp_path / "android"
    root.mkdir()
    actual = root / "tests" / "demo.spec.ts"
    actual.parent.mkdir()
    actual.write_text("// local fixture")
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout=b"spec passed", stderr=b""))
    monkeypatch.setattr(tools, "_workspace_root", lambda: root)
    monkeypatch.setattr(tools.subprocess, "run", run)
    from deeptutor.testlab_backend.services import midscene_service
    monkeypatch.setattr(midscene_service, "midscene_env", lambda: {})
    result = json.loads(await tools.execute_android_script.ainvoke({
        "local_script_path": str(actual), "project_identifier": "local-app-project",
    }))
    assert result["success"] is True
    assert result["return_code"] == 0
    assert result["report_attachment"] is None
    command = run.call_args.args[0]
    assert str(actual.resolve()) in command
    npx_index = command.index("npx")
    assert command[npx_index:npx_index + 3] == ["npx", "vitest", "run"]
    assert command[-2:] == ["--reporter", "default"]
    if tools.os.name == "nt":
        assert command[0].lower().endswith("cmd.exe")
