import asyncio
from pathlib import Path

import pytest
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from deeptutor.testlab_backend.agents.mcp import testlab_agent_mcp as business
from deeptutor.testlab_backend.agents.mcp import testlab_platform_mcp as platform


def test_web_instructions_reach_the_actual_initialize_server_config():
    from deeptutor.testlab_backend.agents.mcp import testlab_biz_mcp

    instructions = testlab_biz_mcp.mcp._mcp_server.instructions
    assert "mcp:testlab_biz" in instructions
    assert instructions == testlab_biz_mcp.mcp._instructions
    assert "DeepTutor agent business tools via fastmcp." in instructions


def test_generic_instructions_reach_the_actual_initialize_server_config(monkeypatch):
    from deeptutor.testlab_backend.agents.mcp import testlab_agent_mcp as generic

    monkeypatch.setattr(generic, "load_agent_tools", lambda slug: {})
    monkeypatch.setenv("TESTLAB_BIZ_MCP_SERVER_NAME", "testlab_biz")
    monkeypatch.setattr(generic, "parse_args", lambda: type("Args", (), {
        "agent": "api", "host": "127.0.0.1", "port": 8011, "transport": "stdio",
    })())
    monkeypatch.setattr(generic.mcp, "run", lambda: None)
    generic.main()
    assert "mcp:testlab_biz" in generic.mcp._mcp_server.instructions
    assert generic.mcp._mcp_server.instructions == generic.mcp._instructions


class TwoFields(BaseModel):
    count: int = 1
    labels: list[str] = Field(default_factory=list)
    project_identifier: str = ""
    enabled: bool = False


class StubTool(BaseTool):
    name: str = "stub"
    description: str = "capture config"
    args_schema: type[BaseModel] = TwoFields
    captured: dict = {}

    def _run(self, count=1, labels=None, config=None):
        raise AssertionError("offline test expects the async tool bridge")

    async def _arun(self, count=1, labels=None, project_identifier="", enabled=False):
        from langgraph.config import get_config

        self.captured = {
            "count": count, "labels": labels, "project_identifier": project_identifier,
            "enabled": enabled, "config": get_config(),
        }
        return self.captured


def test_business_bridge_passes_run_context_to_original_tool(monkeypatch):
    monkeypatch.setenv("TESTLAB_PROJECT_ID", "project-uuid")
    monkeypatch.setenv("TESTLAB_PROJECT_IDENTIFIER", "PR-1")
    monkeypatch.setenv("TESTLAB_FOLDER_ID", "folder-1")
    monkeypatch.setenv("TESTLAB_USER_ID", "user-uuid")
    monkeypatch.setenv("TESTLAB_THREAD_ID", "thread-1")
    tool = StubTool()
    business._register_langchain_tool(tool, "stub")
    async def invoke_registered():
        registered = await business.mcp.get_tool("stub")
        assert registered is not None
        assert registered.name == "stub"
        assert registered.parameters["properties"]["count"]["type"] == "integer"
        assert registered.parameters["properties"]["labels"]["type"] == "array"
        # 通过 FastMCP 的实际参数适配器、动态桥接和超时控制执行。
        return await registered.run({
            "count": 2, "labels": ["a"], "enabled": True,
            "project_identifier": "PR-explicit",
        })

    result = asyncio.run(invoke_registered())
    import json

    payload = json.loads(result.content[0].text)["result"]
    assert payload["labels"] == ["a"]
    assert payload["project_identifier"] == "PR-explicit"
    assert payload["enabled"] is True
    assert payload["config"]["configurable"]["project_identifier"] == "PR-1"
    assert payload["config"]["metadata"]["thread_id"] == "thread-1"


def test_suite_bridge_tracks_requested_execution_and_report_deadline(monkeypatch):
    monkeypatch.delenv("BIZ_TOOL_TIMEOUT_RUN_WEBTEST_SUITE_S", raising=False)
    assert business._tool_timeout_s("run_webtest_suite") == 2040
    assert business._tool_timeout_s("run_webtest_suite", {}) == 2040
    assert business._tool_timeout_s("run_webtest_suite", {"timeout": 1800}) == 2040
    assert business._tool_timeout_s("run_webtest_suite", {"timeout": 60}) == 300
    assert business._tool_timeout_s("find_web_test") == 60


def memory_file(tmp_path, monkeypatch):
    target = tmp_path / "memories" / "AGENTS.md"
    target.parent.mkdir()
    target.write_text("prefix\nstable rule\nsuffix\n", encoding="utf-8")
    monkeypatch.setenv("TESTLAB_MEMORY_FILE", str(target))
    monkeypatch.setenv("TESTLAB_WORKSPACE_ROOT", str(tmp_path))
    return target


def test_controlled_memory_unique_edit_and_reload(tmp_path, monkeypatch):
    target = memory_file(tmp_path, monkeypatch)
    assert platform._controlled_memory_path("/memories/AGENTS.md") == target
    result = platform.edit_controlled_memory(target, "stable rule", "new rule")
    assert result == {"success": True, "updated": True, "path": "/memories/AGENTS.md", "message": "长期记忆已保存，下一次会话会携带最新内容"}
    assert target.read_text(encoding="utf-8") == "prefix\nnew rule\nsuffix\n"
    assert platform.edit_controlled_memory(target, "suffix", "suffix")["updated"] is False
    old = target.read_text(encoding="utf-8")
    assert platform.edit_controlled_memory(target, "missing", "bad")["success"] is False
    assert target.read_text(encoding="utf-8") == old


def test_controlled_memory_rejects_ambiguity_outside_config_and_size(tmp_path, monkeypatch):
    target = memory_file(tmp_path, monkeypatch)
    monkeypatch.setattr(platform, "_MAX_MEMORY_BYTES", 10)
    with pytest.raises(ValueError, match="200 KB"):
        platform.edit_controlled_memory(target, "stable rule", "oversize memory")
    assert "stable rule" in target.read_text(encoding="utf-8")
    monkeypatch.setattr(platform, "_MAX_MEMORY_BYTES", 200_000)
    target.write_text("repeat repeat", encoding="utf-8")
    assert platform.edit_controlled_memory(target, "repeat", "x")["success"] is False
    for path in ("../../AGENTS.md", "C:\\AGENTS.md", "/memories/other.md", "/memories/AGENTS.md/other"):
        result = asyncio.run(platform.edit_file(path, "x", "y"))
        assert result["success"] is False


def test_controlled_memory_rejects_file_and_parent_symlinks(tmp_path, monkeypatch):
    target = memory_file(tmp_path, monkeypatch)
    try:
        target.symlink_to(tmp_path / "outside.md")
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"host cannot create file symlinks: {exc}")
    with pytest.raises(FileNotFoundError):
        platform._controlled_memory_path("/memories/AGENTS.md")
    target.unlink()
    real = tmp_path / "actual" / "memories"
    real.mkdir(parents=True)
    (real / "AGENTS.md").write_text("safe", encoding="utf-8")
    try:
        tmp_path.joinpath("memories").symlink_to(real, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"host cannot create directory symlinks: {exc}")
    with pytest.raises(FileNotFoundError):
        platform._controlled_memory_path("/memories/AGENTS.md")


def test_controlled_memory_symlink_guards_even_when_host_cannot_create_them(tmp_path, monkeypatch):
    target = memory_file(tmp_path, monkeypatch)
    base_is_symlink = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda path: path == target or base_is_symlink(path))
    with pytest.raises(FileNotFoundError):
        platform._controlled_memory_path("/memories/AGENTS.md")
    monkeypatch.setattr(Path, "is_symlink", lambda path: path == target.parent or base_is_symlink(path))
    with pytest.raises(FileNotFoundError):
        platform._controlled_memory_path("/memories/AGENTS.md")


@pytest.mark.parametrize("enabled", [False, True])
def test_platform_health_requires_a_declared_memory_file(monkeypatch, enabled):
    monkeypatch.delenv("TESTLAB_MEMORY_FILE", raising=False)
    monkeypatch.setenv("TESTLAB_ENABLE_RAG", "1" if enabled else "0")
    with pytest.raises(RuntimeError, match="not configured"):
        asyncio.run(platform.testlab_platform_health())
