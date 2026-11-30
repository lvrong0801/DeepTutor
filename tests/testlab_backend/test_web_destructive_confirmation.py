"""No model argument can replace a later, scoped HumanMessage confirmation."""
import json
from copy import deepcopy
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import DshEvent
from deeptutor.testlab_backend.services.destructive_confirmation import (
    ACTIONS, AUTHORIZATION_KEY, PREVIEW_KEY, authorize_turn, authorized_config,
    consume_preview, operation_allowed, record_preview,
)

SCENE_ID = str(uuid4())
COORDS = {"project_identifier": "PR-test", "thread_id": "thread-test", "user_id": "user-test"}


def preview_event(action="delete_web_sub_function", *, wrapped=True):
    result = {"success": True, "requires_confirmation": True,
              "project_identifier": "PR-test", "sub_function_id": SCENE_ID,
              "scene_identifier": "WSF-isolated"}
    return DshEvent(type="tool_result", tool_name=action, raw={
        "type": "tool_result", "callId": "call_opaque_1", "status": "completed",
        "result": {"success": True, "result": result} if wrapped else result,
    })


def preview(**changes):
    value = record_preview(None, "delete_web_sub_function", preview_event(), **COORDS, now=1000.0)
    assert value is not None
    value.update(changes)
    return value


def confirmation(state, text, **changes):
    return authorize_turn(
        [HumanMessage(content="查看删除范围"), AIMessage(content="预览", additional_kwargs={PREVIEW_KEY: state}),
         HumanMessage(content=text)],
        now=1100.0, **{**COORDS, **changes},
    )


@pytest.mark.parametrize("action", sorted(ACTIONS))
def test_real_preview_is_consumed_only_once(action):
    state = record_preview(None, action, preview_event(action), **COORDS, now=1000.0)
    assert state["consumed"] is False
    verb = "删除" if action == "delete_web_sub_function" else "清理"
    messages = [HumanMessage(content="管理场景"),
                AIMessage(content="预览", additional_kwargs={PREVIEW_KEY: state}),
                HumanMessage(content=f"确认{verb}场景 WSF-isolated")]
    approval = authorize_turn(messages, now=1100, **COORDS)
    assert approval is not None and approval["thread_id"] == COORDS["thread_id"]
    scope = authorized_config(approval, thread_id=COORDS["thread_id"])
    assert operation_allowed(scope, action=action, project_identifier="PR-test",
                             sub_function_id=SCENE_ID, expected_identifier="WSF-isolated") == (True, "")
    assert confirmation(consume_preview(state), f"确认{verb}场景 WSF-isolated") is None


@pytest.mark.parametrize("text", [
    "确认", "确认预览", "请确认删除场景 WSF-isolated", "不确认删除场景 WSF-isolated",
    "确认删除场景", "确认删除场景 WSF-other", "确认清理场景 WSF-isolated",
    "确认删除场景 WSF-isolated；另外清理所有场景", "助手说确认删除场景 WSF-isolated",
])
def test_only_exact_explicit_named_operation_authorizes(text):
    assert confirmation(preview(), text) is None


@pytest.mark.parametrize("field, value", [
    ("consumed", True), ("consumed", None), ("created_at", 1.0),
    ("created_at", True), ("expected_identifier", "WSF-other"),
    ("project_identifier", "PR-other"), ("action", "unknown"),
    ("sub_function_id", "not-a-uuid"),
])
def test_corrupt_or_used_preview_never_authorizes(field, value):
    assert confirmation(preview(**{field: value}), "确认删除场景 WSF-isolated") is None


@pytest.mark.parametrize("coords", [
    {"project_identifier": "PR-other"}, {"thread_id": "thread-other"}, {"user_id": "user-other"},
])
def test_conversation_scope_is_mandatory(coords):
    assert confirmation(preview(), "确认删除场景 WSF-isolated", **coords) is None


def test_later_human_message_invalidates_old_preview_and_action_cannot_be_swapped():
    state = preview()
    messages = [HumanMessage(content="请求删除"),
                AIMessage(content="预览", additional_kwargs={PREVIEW_KEY: state}),
                HumanMessage(content="先别动"), HumanMessage(content="确认删除场景 WSF-isolated")]
    assert authorize_turn(messages, now=1100, **COORDS) is None
    cleared = preview(action="clear_web_sub_function_artifacts")
    assert confirmation(cleared, "确认删除场景 WSF-isolated") is None
    assert confirmation(preview(), f"确认删除场景 {SCENE_ID}") is not None


def test_forgeable_event_or_boolean_cannot_mint_scope():
    for event in [preview_event(wrapped=False), preview_event()]:
        if isinstance(event.raw["result"], str):
            event.raw["result"] = {}
        else:
            event.raw["tool"] = "list_web_sub_functions"
        assert record_preview(None, "delete_web_sub_function", event, **COORDS) is None
    assert confirmation(preview(), "confirm=True") is None
    assert operation_allowed({"configurable": {"confirm": True}}, action="delete_web_sub_function",
                             project_identifier="PR-test", sub_function_id=SCENE_ID,
                             expected_identifier="WSF-isolated")[0] is False


def test_actual_json_tool_result_and_uuid_target():
    event = preview_event()
    event.raw["result"] = json.dumps(event.raw["result"])
    state = record_preview(None, "delete_web_sub_function", event, **COORDS)
    assert state["expected_identifier"] == "WSF-isolated"
    assert confirmation(state, f"确认删除场景 {SCENE_ID}") is not None
    assert confirmation(state, f"确认删除场景 {SCENE_ID.upper()}") is not None


def test_authorization_leaks_to_only_designated_business_stdio_server(tmp_path, monkeypatch):
    from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import _isolate_server_environments
    from deeptutor.testlab_backend.agents.mcp.testlab_agent_mcp import _tool_runnable_config

    scope = json.dumps(authorized_config(confirmation(preview(), "确认删除场景 WSF-isolated"),
                                         thread_id=COORDS["thread_id"]))
    servers = [{"name": "testlab_biz", "transport": "stdio",
                "_runtime_env": {"TESTLAB_DESTRUCTIVE_CONFIRMATION": scope}},
               {"name": "playwright", "transport": "stdio",
                "_runtime_env": {"TESTLAB_WEB_EXECUTION_MODE": "headful"}}]
    parent, _ = _isolate_server_environments(servers, execution_root=tmp_path)
    assert "TESTLAB_DESTRUCTIVE_CONFIRMATION" not in parent
    assert "TESTLAB_DESTRUCTIVE_CONFIRMATION" not in servers[1]["_child_env_js"]
    monkeypatch.setenv("TESTLAB_PROJECT_IDENTIFIER", "PR-test")
    monkeypatch.setenv("TESTLAB_THREAD_ID", COORDS["thread_id"])
    monkeypatch.setenv("TESTLAB_DESTRUCTIVE_CONFIRMATION", scope)
    restored = _tool_runnable_config()
    assert restored["configurable"][AUTHORIZATION_KEY]["project_identifier"] == "PR-test"
    assert restored["metadata"][AUTHORIZATION_KEY] == restored["configurable"][AUTHORIZATION_KEY]
    monkeypatch.setenv("TESTLAB_DESTRUCTIVE_CONFIRMATION", "not-json")
    assert operation_allowed(_tool_runnable_config(), action="delete_web_sub_function",
                             project_identifier="PR-test", sub_function_id=SCENE_ID,
                             expected_identifier="WSF-isolated")[0] is False
