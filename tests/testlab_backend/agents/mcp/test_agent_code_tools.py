from pathlib import Path

import pytest

from deeptutor.testlab_backend.agents.mcp import agent_code_tools as tools
from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import _ORIGINAL_MODULES


def configure(monkeypatch, root: Path, agent: str):
    monkeypatch.setattr(tools, "_REPO", root)
    monkeypatch.setenv("TESTLAB_AGENT_SLUG", agent)
    monkeypatch.setenv("TESTLAB_ENABLE_CODE_EDIT", "1")


def seed_code(root: Path, group: str = "web_mcp", workspace: str = "webtest"):
    for directory in (
        root / "deeptutor/testlab_backend/agents" / group,
        root / "deeptutor/testlab_backend/services",
        root / "deeptutor/testlab_backend/api/v2",
        root / "backend/workspace" / workspace,
    ):
        directory.mkdir(parents=True)
    (root / "deeptutor/testlab_backend/services/webtest_workspace.py").write_text("template = 'old'\n", encoding="utf-8")
    (root / "backend/workspace" / workspace / "conftest.py").write_text("old\n", encoding="utf-8")


@pytest.mark.parametrize("agent", list(_ORIGINAL_MODULES))
def test_every_registered_agent_has_an_executable_writable_scope(monkeypatch, tmp_path, agent):
    group = _ORIGINAL_MODULES[agent]
    configure(monkeypatch, tmp_path, agent)
    seed_code(tmp_path, group, "webtest" if group == "web_mcp" else group)
    scopes = tools.code_scope(agent)
    assert scopes
    target = next(path for path in scopes if path.is_dir()) / "regression.py"
    relative = "regression.py"
    result = tools.create_code(relative, "VALUE = 1\n")
    assert result["created"] is True
    assert tools.read_code(relative)["content"] == "VALUE = 1\n"
    assert tools.edit_code(relative, "VALUE = 1", "VALUE = 2")["updated"] is True
    assert tools.read_code(relative)["content"] == "VALUE = 2\n"


def test_web_agent_can_edit_conftest_and_rebuild_template(monkeypatch, tmp_path):
    configure(monkeypatch, tmp_path, "web_agent")
    seed_code(tmp_path)
    assert tools.edit_code("conftest.py", "old", "new")["updated"]
    assert tools.edit_code("webtest_workspace.py", "'old'", "'new'")["updated"]
    assert (tmp_path / "backend/workspace/webtest/conftest.py").read_text(encoding="utf-8") == "new\n"
    assert tools.read_code("backend/workspace/webtest/conftest.py")["content"] == "new\n"
    created = tools.create_code(
        "backend/workspace/webtest/tests/test_new_scope.py", "VALUE = 3\n",
    )
    assert created["path"] == "backend/workspace/webtest/tests/test_new_scope.py"
    with pytest.raises(ValueError, match="凭据"):
        tools._resolve("backend/workspace/webtest/creds.py")


def test_existing_creation_ambiguous_edit_and_read_fail_closed(monkeypatch, tmp_path):
    configure(monkeypatch, tmp_path, "web_agent")
    seed_code(tmp_path)
    with pytest.raises(FileExistsError):
        tools.create_code("conftest.py", "replacement\n")
    assert tools.edit_code("conftest.py", "missing", "anything")["success"] is False
    assert (tmp_path / "backend/workspace/webtest/conftest.py").read_text(encoding="utf-8") == "old\n"


def test_paths_cannot_cross_module_or_access_secrets_and_symlinks(monkeypatch, tmp_path):
    configure(monkeypatch, tmp_path, "web_agent")
    seed_code(tmp_path)
    other = tmp_path / "deeptutor/testlab_backend/services/user_service.py"
    other.write_text("private = 'unchanged'\n", encoding="utf-8")
    secret = tmp_path / "backend/workspace/webtest/.env"
    secret.write_text("not accessible", encoding="utf-8")
    with pytest.raises(ValueError):
        tools._resolve("../services/user_service.py")
    with pytest.raises(ValueError):
        tools._resolve(".env")
    with pytest.raises((OSError, ValueError)):
        tools._resolve("user_service.py")
    import subprocess
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.py").write_text("unchanged\n", encoding="utf-8")
    linked = tmp_path / "backend/workspace/webtest/link"
    quoted_link = str(linked).replace("'", "''")
    quoted_outside = str(outside).replace("'", "''")
    subprocess.run(
        [
            "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
            f"New-Item -ItemType Junction -Path '{quoted_link}' -Target '{quoted_outside}' | Out-Null",
        ],
        check=True, capture_output=True, text=True,
    )
    with pytest.raises(ValueError):
        tools._resolve("link/secret.py", create=True)


def test_agent_cannot_self_escalate_by_changing_slug(monkeypatch, tmp_path):
    configure(monkeypatch, tmp_path, "web_agent")
    seed_code(tmp_path)
    monkeypatch.delenv("TESTLAB_ENABLE_CODE_EDIT")
    with pytest.raises(ValueError, match="未获项目代码编辑授权"):
        tools.read_code("conftest.py")
    monkeypatch.setenv("TESTLAB_ENABLE_CODE_EDIT", "1")
    monkeypatch.setenv("TESTLAB_AGENT_SLUG", "api_agent")
    with pytest.raises((OSError, ValueError)):
        tools._resolve("conftest.py")


@pytest.mark.asyncio
@pytest.mark.parametrize("agent", list(_ORIGINAL_MODULES))
async def test_every_agent_runtime_binds_its_own_code_bridge(monkeypatch, tmp_path, agent):
    from deeptutor.testlab_backend.agents.web_mcp import dsh_assets

    monkeypatch.setattr(dsh_assets, "RUNTIME_ROOT", tmp_path / "runtime")

    assets = dsh_assets.DshAgentAssets(
        agent_slug=agent, prompt_base_file=None, prompt_loader=lambda: "Test prompt",
        biz_mcp_url=None, inherit_mcp_bindings=False, enable_playwright_mcp=False,
    )
    prepared = await dsh_assets.prepare_runtime_config(assets, False, {}, "code-scope")
    platform = next(server for server in prepared.servers if server["name"] == "testlab_platform")
    assert platform["_runtime_env"]["TESTLAB_ENABLE_CODE_EDIT"] == "1"
    assert platform["_runtime_env"]["TESTLAB_AGENT_SLUG"] == agent

    prompt = dsh_assets.build_derived_prompt(assets, "code-scope")
    assert "code_edit_scope" in prompt
    patch = await dsh_assets.render_patch_yml_for_assets(
        assets, "code-scope", prepared=prepared,
    )
    content = patch.read_text(encoding="utf-8")
    assert "id: tool-edit_file\n  disabled: true" in content
    assert "id: tool-bash\n  disabled: true" in content
    assert "mode: read-only" in content
    assert "serverName: testlab_platform" in content
