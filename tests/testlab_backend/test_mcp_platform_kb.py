from types import SimpleNamespace

import pytest

from deeptutor.testlab_backend.api.v2 import mcp_servers
from deeptutor.testlab_backend.services import mcp_launcher


class _Tools:
    PLATFORM_KB_TOOLS = {"rag": [SimpleNamespace(name="rag_kb_query")]}


class _Scalar:
    def scalar_one_or_none(self):
        return SimpleNamespace(slug="rag")


class _Database:
    async def execute(self, _query):
        return _Scalar()

    async def commit(self):
        pytest.fail("native capability must not touch the legacy FastMCP test record")


@pytest.mark.asyncio
async def test_rag_test_is_native_not_retired_8008_connection(monkeypatch):
    monkeypatch.setattr(mcp_servers, "_runtime_plugins", lambda: _Tools())

    result = await mcp_servers.test_server(_Database(), "user", "server")

    assert result == {
        "ok": True, "tools_count": 1, "error": None, "capability": "platform_kb",
    }


def test_rag_is_not_manageable_even_with_stale_db_command():
    row = SimpleNamespace(
        slug="rag", command="{python}", transport="streamable_http",
        url="http://127.0.0.1:8008/mcp",
    )
    assert mcp_launcher.manageable(row) is False
    assert mcp_launcher.process_alive(row) is None
    with pytest.raises(ValueError, match="无法从平台启动"):
        mcp_launcher.start_server(row)


def test_rag_api_marks_platform_capability_and_does_not_launch():
    row = SimpleNamespace(
        id="id", slug="rag", name="KB", description="", transport="streamable_http",
        command="retired", args=[], env={}, url="http://127.0.0.1:8008/mcp",
        headers={}, enabled=True, tool_timeout_seconds=30,
        last_test_ok=True, last_test_tools=1, last_test_error=None,
        created_at=None, updated_at=None,
    )
    result = mcp_servers._out(row, [])
    assert result["capability"] == "platform_kb"
    assert result["process_alive"] is None
