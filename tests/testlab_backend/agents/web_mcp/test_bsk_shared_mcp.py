import io
import json
import asyncio
import os
import queue
import sys
import threading
from unittest.mock import Mock, patch
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from deeptutor.runtime.source_python import source_python
from scripts.bsk_shared_mcp import (
    ProxyState, bind_inspect_arguments, bind_session_start, session_instance,
    supported_tool_catalog, bind_after_browser_activation,
    resolve_private_aliases, redact_private_result,
)


def test_private_dataset_aliases_resolve_only_for_native_bsk_fill(monkeypatch, tmp_path):
    source = tmp_path / "private.env"
    source.write_text(
        'TESTLAB_DATA_USERNAME="fixture-user"\nTESTLAB_DATA_PASSWORD="fixture-secret"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("PLAYWRIGHT_MCP_SECRETS_FILE", str(source))
    state = ProxyState("verified")
    request = {"method": "tools/call", "params": {"name": "bsk_interact", "arguments": {
        "action": "fill", "session": "task", "context": "ctx",
        "params": {"ref": "@e8", "value": "TESTLAB_DATA_PASSWORD"},
    }}}
    resolved = resolve_private_aliases(request, state)
    assert resolved["params"]["arguments"]["params"]["value"] == "fixture-secret"
    assert request["params"]["arguments"]["params"]["value"] == "TESTLAB_DATA_PASSWORD"
    assert "fixture-secret" not in json.dumps(redact_private_result({
        "result": {"content": [{"text": "native form echo: fixture-secret"}]},
    }, state))


def test_private_aliases_cannot_be_sent_in_urls_or_other_actions():
    state = ProxyState("verified")
    state.private_aliases = {"TESTLAB_DATA_PASSWORD": "fixture-secret"}
    for action in ("click", "navigate", "evaluate"):
        request = {"method": "tools/call", "params": {"name": "bsk_interact", "arguments": {
            "action": action, "value": "TESTLAB_DATA_PASSWORD",
        }}}
        with pytest.raises(ValueError, match="受保护数据集别名"):
            resolve_private_aliases(request, state)


def test_invalid_alias_does_not_destroy_verified_session_or_consume_stop():
    from scripts import bsk_shared_mcp as proxy
    state = ProxyState("verified")
    state.started = True
    state.session_id = "mhig"
    state.private_aliases = {}
    calls = [
        {"jsonrpc": "2.0", "id": 101, "method": "tools/call", "params": {
            "name": "bsk_interact", "arguments": {"action": "fill", "session": "mhig",
                "params": {"ref": "@e2", "value": "TESTLAB_DATA_USERNAME"}},
        }},
        {"jsonrpc": "2.0", "id": 102, "method": "tools/call", "params": {
            "name": "bsk_session", "arguments": {"action": "stop", "session": "mhig"},
        }},
    ]
    inbound = b"".join((json.dumps(call) + "\n").encode("utf-8") for call in calls)
    class CaptureBuffer(io.BytesIO):
        def close(self):
            pass  # Preserve forwarded native bytes after normal proxy close.

    native, output, errors = CaptureBuffer(), io.BytesIO(), queue.Queue()
    with patch.object(proxy.sys, "stdin", Mock(buffer=io.BytesIO(inbound))), \
            patch.object(proxy.sys, "stdout", Mock(buffer=output)), \
            patch.object(proxy, "cleanup_task_session", Mock()):
        proxy.client_to_server(native, state, threading.Lock(), errors)
    response = json.loads(output.getvalue())
    assert response["id"] == 101 and response["result"]["isError"] is True
    native_call = json.loads(native.getvalue())
    assert native_call["id"] == 102
    assert native_call["params"]["arguments"] == {"action": "stop", "session": "mhig"}
    assert state.broken is False
    assert state.stop_requested is True
    assert errors.empty()


def test_browser_tools_without_a_dataset_do_not_read_private_files(monkeypatch):
    monkeypatch.setattr("scripts.bsk_shared_mcp._private_aliases", Mock(
        side_effect=AssertionError("no selected dataset means no secret file"),
    ))
    request = {"method": "tools/call", "params": {
        "name": "bsk_inspect", "arguments": {"action": "observe", "session": "task"},
    }}
    assert resolve_private_aliases(request, ProxyState("verified")) == request


def test_only_new_sessions_receive_operator_bound_instance():
    request = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
        "name": "bsk_session", "arguments": {"action": "start"},
    }}
    result = bind_session_start(request, "verified-test-instance")
    assert result["params"]["arguments"]["browser"] == "verified-test-instance"
    assert request["params"]["arguments"] == {"action": "start"}
    assert bind_session_start({"method": "tools/list"}, "verified-test-instance")["method"] == "tools/list"
    with pytest.raises(ValueError, match="不属于共享测试"):
        bind_session_start(request | {"params": {
            "name": "bsk_session", "arguments": {"action": "start", "browser": "another-profile"},
        }}, "verified-test-instance")


def test_inspect_catalog_matches_cli_and_cached_timeout_is_only_stripped():
    response = {"jsonrpc": "2.0", "id": 3, "result": {"tools": [{
        "name": "bsk_inspect", "inputSchema": {"properties": {
            "action": {"type": "string"}, "timeout_ms": {"type": "integer"},
        }},
    }, {"name": "bsk_page", "inputSchema": {"properties": {"timeout_ms": {"type": "integer"}}}}]}}
    result = supported_tool_catalog(response)
    inspect, page = result["result"]["tools"]
    assert "timeout_ms" not in inspect["inputSchema"]["properties"]
    assert "timeout_ms" in page["inputSchema"]["properties"]
    request = {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {
        "name": "bsk_inspect", "arguments": {
            "action": "observe", "session": "read-only", "timeout_ms": 10000,
        },
    }}
    bound = bind_inspect_arguments(request)
    assert bound["params"]["arguments"] == {"action": "observe", "session": "read-only"}
    assert "timeout_ms" in request["params"]["arguments"]


@pytest.mark.asyncio
async def test_native_bsk_mcp_initialize_tool_discovery():
    """Establish the real CLI framing baseline without starting a browser session."""
    environment = {key: value for key, value in os.environ.items() if key in {
        "SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "COMSPEC", "USERPROFILE", "HOME",
        "BSK_HOME", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP", "PROGRAMDATA",
    }}
    environment.update({"PYTHONIOENCODING": "utf-8", "BSK_AUTO_START": "0"})
    parameters = StdioServerParameters(command="bsk", args=["mcp"], env=environment)
    async with stdio_client(parameters) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await asyncio.wait_for(session.initialize(), timeout=15)
            listed = await asyncio.wait_for(session.list_tools(), timeout=15)
            names = {tool.name for tool in listed.tools}
            for tool in listed.tools:
                if tool.name == "bsk_session":
                    print("NATIVE_BSK_SESSION_SCHEMA", tool.model_dump_json(indent=2))


@pytest.mark.asyncio
async def test_bsk_mcp_initialize_tool_discovery_and_new_session_binding():
    """Real CLI MCP handshake only; no navigation, cookies, forms or daemon restart."""
    root = Path(__file__).resolve().parents[4]
    script = root / "scripts" / "bsk_shared_mcp.py"
    python, dependency_dirs = source_python(root)
    environment = {key: value for key, value in os.environ.items() if key in {
        "SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "COMSPEC", "USERPROFILE", "HOME",
        "BSK_HOME", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP", "PROGRAMDATA",
    }}
    environment.update({
        "PYTHONIOENCODING": "utf-8", "BSK_AUTO_START": "0", "PYTHONUNBUFFERED": "1",
        "TESTLAB_WEB_BSK_INSTANCE_ID": "handshake-profile-not-selected",
    })
    if dependency_dirs:
        arguments = ["-m", "deeptutor.runtime.source_python", str(script), "--bsk", "bsk"]
        environment["DEEPTUTOR_SOURCE_ROOT"] = str(root)
    else:
        arguments = [str(script), "--bsk", "bsk"]
    parameters = StdioServerParameters(
        command=str(python), args=arguments, cwd=str(root), env=environment,
    )
    async with stdio_client(parameters) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await asyncio.wait_for(session.initialize(), timeout=25)
            listed = await asyncio.wait_for(session.list_tools(), timeout=25)
            names = {tool.name for tool in listed.tools}
            print("BSK_SESSION_TOOLS", sorted(name for name in names if "session" in name))
            assert "bsk_session" in names
            inspect = next(tool for tool in names if tool == "bsk_inspect")
            inspect_schema = next(tool.inputSchema for tool in listed.tools
                                  if tool.name == inspect)
            assert "timeout_ms" not in inspect_schema["properties"]


def test_browser_start_failure_returns_tool_error_without_closing_mcp():
    from scripts import bsk_shared_mcp
    request = (b'{"jsonrpc":"2.0","id":17,"method":"tools/call","params":'
               b'{"name":"bsk_page","arguments":{"action":"navigate"}}}\n')
    stdout = io.BytesIO()
    errors = queue.Queue()
    with patch.object(bsk_shared_mcp.sys, "stdin", Mock(buffer=io.BytesIO(request))), \
            patch.object(bsk_shared_mcp.sys, "stdout", Mock(buffer=stdout)):
        bsk_shared_mcp.client_to_server(
            io.BytesIO(), ProxyState("verified-test-instance"), threading.Lock(), errors,
            Mock(activate=Mock(side_effect=RuntimeError("browser start unavailable"))),
        )
    assert errors.empty()
    assert b'"id":17' in stdout.getvalue()
    assert b'browser start unavailable' in stdout.getvalue()
    assert b'"isError":true' in stdout.getvalue()


def test_wrong_start_instance_cannot_authorize_following_tool_calls():
    state = ProxyState("verified-test-instance")
    state.begin_start({"id": 7, "method": "tools/call", "params": {
        "name": "bsk_session", "arguments": {"action": "start"},
    }})
    result = state.verify_start(7, {"jsonrpc": "2.0", "id": 7, "result": {
        "content": [{"type": "text", "text": '{"session_id":"task-session","browser_instance_id":"another-profile"}'}],
    }})
    assert result["result"]["isError"] is True
    assert "实际会话不属于" in result["result"]["content"][0]["text"]
    assert state.broken
    with pytest.raises(ValueError, match="已拒绝"):
        state.begin_start({"id": 8})


def test_failed_start_preserves_upstream_error_without_accepting_an_instance():
    response = {"result": {"isError": True, "content": [
        {"type": "text", "text": "Browser instance is not accepting sessions"},
    ]}}
    with pytest.raises(ValueError, match="not accepting sessions"):
        session_instance(response)


def test_instance_is_resolved_only_after_lazy_activation(monkeypatch):
    state = ProxyState("")
    with patch("deeptutor.testlab_backend.agents.web_mcp.shared_browser.browser_allocation", return_value={
        "TESTLAB_WEB_BSK_INSTANCE_ID": "actually-loaded-instance",
    }) as allocation:
        bind_after_browser_activation(Mock(), state)
    assert state.instance_id == "actually-loaded-instance"
    allocation.assert_called_once_with()
    bind_after_browser_activation(Mock(), state)
    allocation.assert_called_once_with()


def test_verified_start_tracks_real_session_and_rejects_another_session():
    state = ProxyState("verified-test-instance")
    state.begin_start({"id": 31})
    response = state.verify_start(31, {"jsonrpc": "2.0", "id": 31, "result": {
        "content": [{"type": "text", "text": '{"session_id":"task-session-31","browser_instance_id":"verified-test-instance"}'}],
    }})
    assert response["result"].get("isError") is not True
    assert state.session_id == "task-session-31"
    request = {"jsonrpc": "2.0", "id": 32, "method": "tools/call", "params": {
        "name": "bsk_interact", "arguments": {
            "action": "fill", "session": "task-session-31",
            "context": "fresh-context", "params": {"ref": "@e3", "value": "public text"},
        },
    }}
    from scripts.bsk_shared_mcp import bind_session_usage
    assert bind_session_usage(request, state) == request
    for wrong in ("another-session", None):
        with pytest.raises(ValueError, match="session_id|任务会话"):
            bind_session_usage(request | {"params": {
                "name": "bsk_interact", "arguments": {
                    **request["params"]["arguments"], "session": wrong,
                },
            }}, state)


def test_stop_uses_the_same_session_and_does_not_leave_it_available():
    state = ProxyState("verified-test-instance")
    state.started = True
    state.session_id = "task-session"
    state.begin_stop(41, "task-session")
    assert state.stop_requested is True
    response = {"jsonrpc": "2.0", "id": 41, "result": {
        "content": [{"type": "text", "text": '{"stopped":"task-session"}'}],
    }}
    assert state.complete_stop(41, response) is True
    assert state.stop_completed is True
    assert state.stop_responses.get_nowait()["completed"] is True
    with pytest.raises(ValueError, match="只能停止"):
        state.begin_stop(42, "task-session")


def test_cleanup_stops_only_verified_session_before_closing_native_input():
    from scripts.bsk_shared_mcp import cleanup_task_session
    state = ProxyState("verified-test-instance")
    state.started = True
    state.session_id = "task-session-51"
    native_input = SignalWrite()
    errors = queue.Queue()
    response = (json.dumps({"jsonrpc": "2.0", "id": "__testlab_proxy_cleanup__", "result": {
        "content": [{"type": "text", "text": json.dumps({"stopped": "task-session-51"})}],
    }}, ensure_ascii=False) + "\n").encode("utf-8")
    reader = threading.Thread(target=bsk_reader, args=(response, state, errors, native_input.written))
    reader.start()
    cleanup_task_session(native_input, state, errors)
    reader.join(timeout=2)
    sent = json.loads(native_input.getvalue())
    assert sent["params"]["name"] == "bsk_session"
    assert sent["params"]["arguments"] == {
        "action": "stop", "session": "task-session-51",
    }
    assert errors.empty()
    assert not reader.is_alive()


class SignalWrite(io.BytesIO):
    """The fake native peer replies only after it actually receives stop."""
    def __init__(self):
        super().__init__()
        self.written = threading.Event()

    def write(self, data):
        size = super().write(data)
        self.written.set()
        return size


def bsk_reader(
    response: bytes, state: ProxyState, errors: queue.Queue,
    ready: threading.Event | None = None,
):
    from scripts.bsk_shared_mcp import server_to_client
    if ready is not None:
        assert ready.wait(timeout=2), "必须先向原生端发送停止请求，才能模拟其回执"
    server_to_client(io.BytesIO(response), state, threading.Lock(), errors)


def test_cleanup_error_is_reported_without_a_second_stop_or_false_success():
    from scripts.bsk_shared_mcp import cleanup_task_session
    state = ProxyState("verified-test-instance")
    state.started = True
    state.session_id = "task-session-52"
    errors = queue.Queue()
    response = (json.dumps({"jsonrpc": "2.0", "id": "__testlab_proxy_cleanup__", "result": {
        "isError": True, "content": [{"type": "text", "text": "stop failed"}],
    }}) + "\n").encode("utf-8")
    native_input = SignalWrite()
    reader = threading.Thread(target=bsk_reader, args=(response, state, errors, native_input.written))
    reader.start()
    cleanup_task_session(native_input, state, errors)
    reader.join(timeout=2)
    assert "未宣称已释放" in str(errors.get_nowait())
    assert state.stop_completed is True


def test_cleanup_without_a_real_start_does_not_manufacture_a_stop():
    from scripts.bsk_shared_mcp import cleanup_task_session
    state = ProxyState("verified-test-instance")
    native_input = io.BytesIO()
    errors = queue.Queue()
    cleanup_task_session(native_input, state, errors)
    assert native_input.getvalue() == b""
    assert errors.empty()
