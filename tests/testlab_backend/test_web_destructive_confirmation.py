"""No model argument can replace a later, scoped HumanMessage confirmation."""
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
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


def preview_event(action="delete_web_sub_function", *, wrapped=True, public_name=None):
    result = {"success": True, "requires_confirmation": True,
              "project_identifier": "PR-test", "sub_function_id": SCENE_ID,
              "scene_identifier": "WSF-isolated"}
    return DshEvent(type="tool_result", tool_name=public_name or action, tool_name_correlated=True, raw={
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
def test_real_preview_is_consumed_only_once(action, monkeypatch):
    state = record_preview(None, action, preview_event(action), **COORDS, now=1000.0)
    assert state["consumed"] is False
    verb = "删除" if action == "delete_web_sub_function" else "清理"
    messages = [HumanMessage(content="管理场景"),
                AIMessage(content="预览", additional_kwargs={PREVIEW_KEY: state}),
                HumanMessage(content=f"确认{verb}场景 WSF-isolated")]
    approval = authorize_turn(messages, now=1100, **COORDS)
    assert approval is not None and approval["thread_id"] == COORDS["thread_id"]
    scope = authorized_config(approval, thread_id=COORDS["thread_id"])
    config = {"configurable": {**scope, "thread_id": COORDS["thread_id"]}}
    monkeypatch.setenv("TESTLAB_THREAD_ID", COORDS["thread_id"])
    assert operation_allowed(config, action=action, project_identifier="PR-test",
                             sub_function_id=SCENE_ID, expected_identifier="WSF-isolated") == (True, "")
    consumed = consume_preview(approval)
    assert consumed["user_id"] == COORDS["user_id"] and consumed["created_at"] == 1000.0
    assert confirmation(consume_preview(state), f"确认{verb}场景 WSF-isolated") is None


def test_verified_public_dsh_name_produces_canonical_preview():
    public_name = "mcp__testlab_biz__delete_web_sub_function"
    state = record_preview(
        None, public_name, preview_event(public_name=public_name),
        **COORDS, now=1000.0,
    )
    assert state["action"] == "delete_web_sub_function"
    assert confirmation(state, "确认删除场景 WSF-isolated") is not None
    # A legitimate same-session tool may have an arbitrary registered prefix;
    # only the actual business DSH public spelling is mapped here.
    other_server = "mcp__other_business__delete_web_sub_function"
    assert record_preview(None, other_server, preview_event(
        public_name=other_server,
    ), **COORDS, now=1000.0) is None


@pytest.mark.parametrize("text", [
    "确认", "确认预览", "请确认删除场景 WSF-isolated", "不确认删除场景 WSF-isolated",
    "确认删除场景", "确认删除场景 WSF-other", "确认清理场景 WSF-isolated",
    "确认删除场景 WSF-isolated；另外清理所有场景", "助手说确认删除场景 WSF-isolated",
])
def test_only_exact_explicit_named_operation_authorizes(text):
    assert confirmation(preview(), text) is None


def test_explicit_uuid_not_beginning_with_digit_can_be_confirmed():
    target = "abcdefab-cdef-4abc-8def-abcdefabcdef"
    state = preview(sub_function_id=target)
    assert confirmation(state, f"确认删除场景 {target}") is not None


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
            # A tool/result dictionary is not the executor's own event and
            # provenance. A forged tool_name_correlated field cannot change it.
            event = dict(event.raw, tool_name="delete_web_sub_function",
                         tool_name_correlated=True)
        assert record_preview(None, "delete_web_sub_function", event, **COORDS) is None
    uncorrelated = preview_event()
    uncorrelated.tool_name_correlated = False
    assert record_preview(None, "delete_web_sub_function", uncorrelated, **COORDS) is None
    assert confirmation(preview(), "confirm=True") is None
    assert operation_allowed({"configurable": {"confirm": True}}, action="delete_web_sub_function",
                             project_identifier="PR-test", sub_function_id=SCENE_ID,
                             expected_identifier="WSF-isolated")[0] is False


def test_actual_json_tool_result_and_uuid_target():
    event = preview_event()
    event.raw["result"] = json.dumps(event.raw["result"])
    state = record_preview(None, "delete_web_sub_function", event, **COORDS, now=1000.0)
    assert state["expected_identifier"] == "WSF-isolated"
    assert confirmation(state, f"确认删除场景 {SCENE_ID}") is not None
    assert confirmation(state, f"确认删除场景 {SCENE_ID.upper()}") is not None


@pytest.mark.asyncio
async def test_confirmed_graph_uses_one_scope_and_returns_consumed_checkpoint(
    monkeypatch, tmp_path,
):
    from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_graph as driver
    approval = confirmation(preview(), "确认删除场景 WSF-isolated")
    expected_scope = json.loads(json.dumps(authorized_config(
        approval, thread_id=COORDS["thread_id"],
    )))
    original_authorize = driver.authorize_turn
    monkeypatch.setattr(driver, "authorize_turn", lambda *args, **kwargs: original_authorize(
        *args, **kwargs, now=1100.0,
    ))
    public_name = "mcp__testlab_biz__delete_web_sub_function"
    serialized = None
    contexts = {}
    monkeypatch.setattr(driver, "runtime_dir_for", lambda _thread: tmp_path)
    monkeypatch.setattr(driver, "resolve_bound_mcp_assets", AsyncMock(return_value=([], False)))
    monkeypatch.setattr(driver, "scope_memory_workspace", AsyncMock(
        side_effect=lambda assets, _context: assets,
    ))

    def capture_binding(label, context):
        contexts[label] = context["TESTLAB_DESTRUCTIVE_CONFIRMATION"]
        assert contexts[label] == serialized


    class FakeExecutor:
        def __init__(self, _config):
            pass

        def protect_browser_secrets(self, _values):
            pass

        async def stream_chat(self, *_args, **kwargs):
            assert kwargs["extra_env"]["TESTLAB_DESTRUCTIVE_CONFIRMATION"] == serialized
            yield preview_event(action=public_name, public_name=public_name)
            yield DshEvent(type="final", text="隔离执行完成", raw={"reason": {"kind": "completed"}})

    monkeypatch.setattr(driver, "DshWebAgentExecutor", FakeExecutor)
    monkeypatch.setattr(driver, "_get_session_id", lambda _thread: "test-session")
    monkeypatch.setattr(driver, "_session_cwd", lambda _thread: tmp_path)
    monkeypatch.setattr(driver, "_save_session_id", lambda *_args: None)
    monkeypatch.setattr(driver, "cleanup_browser_secret_files", lambda *_args: None)
    monkeypatch.setattr(driver, "begin_dsh_capture", AsyncMock(return_value=SimpleNamespace(observe=Mock())))
    monkeypatch.setattr(driver, "finish_dsh_capture", AsyncMock())
    monkeypatch.setattr(
        "deeptutor.testlab_backend.agents.web_mcp.browser_auth.apply_browser_auth_context",
        AsyncMock(side_effect=AssertionError("无凭据夹具不得读取浏览器身份")),
    )
    messages = [
        HumanMessage(content="请求破坏性预演"),
        AIMessage(content="预演", additional_kwargs={PREVIEW_KEY: preview()}),
        HumanMessage(content="确认删除场景 WSF-isolated"),
    ]
    config = {"configurable": {
        **COORDS, "web_execution_mode": "headless", "enable_rag": "0",
    }}
    # Capture the graph's exact private binding in preparation, without writing
    # skills or starting the real subprocess. The real graph wiring stays intact.
    async def capture_prepare(_assets, _enable_rag, context, *_args, **kwargs):
        nonlocal serialized
        assert "run_control" in kwargs
        serialized = context["TESTLAB_DESTRUCTIVE_CONFIRMATION"]
        assert json.loads(serialized) == expected_scope
        return SimpleNamespace(
            execution_root=tmp_path / "execution",
            execution_id="isolated-confirmation-run", learning_active=False,
            skills_dirs=[], __dict__={},
        )
    monkeypatch.setattr(driver, "prepare_runtime_config", capture_prepare)

    async def capture_render(*_args, **kwargs):
        capture_binding("render", kwargs["runtime_context"])
        patch = tmp_path / "execution" / "patch.yml"
        patch.parent.mkdir()
        return patch
    monkeypatch.setattr(driver, "render_patch_yml_for_assets", capture_render)

    async def capture_env(*_args, **kwargs):
        capture_binding("env", kwargs["runtime_context"])
        return {"TESTLAB_DESTRUCTIVE_CONFIRMATION": serialized}
    monkeypatch.setattr(driver, "build_runtime_env_for_assets", capture_env)
    result = await driver._dsh_runner_node({"messages": messages}, config)
    assert contexts == {"render": serialized, "env": serialized}
    persisted = result["messages"][0].additional_kwargs[PREVIEW_KEY]
    assert persisted["consumed"] is True
    assert persisted["created_at"] == 1000.0 and persisted["user_id"] == COORDS["user_id"]
    assert confirmation(persisted, "确认删除场景 WSF-isolated") is None
    assert result["messages"][0].content == "隔离执行完成"


@pytest.mark.asyncio
async def test_graph_preview_handles_actual_dsh_public_tool_name(monkeypatch, tmp_path):
    from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_graph as driver

    # A no-confirmation graph turn is independently checked with the same
    # public event shape captured from DSH and no real tools or model process.
    public_name = "mcp__testlab_biz__delete_web_sub_function"
    monkeypatch.setattr(driver, "runtime_dir_for", lambda _thread: tmp_path)
    monkeypatch.setattr(driver, "resolve_bound_mcp_assets", AsyncMock(return_value=([], False)))
    monkeypatch.setattr(driver, "scope_memory_workspace", AsyncMock(side_effect=lambda assets, _context: assets))
    monkeypatch.setattr(driver, "prepare_runtime_config", AsyncMock(return_value=SimpleNamespace(
        execution_root=tmp_path / "execution", execution_id="isolated-preview-run",
        learning_active=False, skills_dirs=[], __dict__={},
    )))

    async def render(*_args, **_kwargs):
        patch = tmp_path / "execution" / "patch.yml"
        patch.parent.mkdir()
        return patch
    monkeypatch.setattr(driver, "render_patch_yml_for_assets", render)
    monkeypatch.setattr(driver, "build_runtime_env_for_assets", AsyncMock(return_value={}))

    class FakeExecutor:
        def __init__(self, _config):
            pass

        def protect_browser_secrets(self, _values):
            pass

        async def stream_chat(self, *_args, **_kwargs):
            yield preview_event(public_name=public_name)
            yield DshEvent(type="final", text="仅生成隔离预演", raw={"type": "final"})

    monkeypatch.setattr(driver, "DshWebAgentExecutor", FakeExecutor)
    monkeypatch.setattr(driver, "_get_session_id", lambda _thread: "test-session")
    monkeypatch.setattr(driver, "_session_cwd", lambda _thread: tmp_path)
    monkeypatch.setattr(driver, "_save_session_id", lambda *_args: None)
    monkeypatch.setattr(driver, "cleanup_browser_secret_files", lambda *_args: None)
    monkeypatch.setattr(driver, "begin_dsh_capture", AsyncMock(return_value=SimpleNamespace(observe=Mock())))
    monkeypatch.setattr(driver, "authorize_turn", Mock(return_value=None))
    result = await driver._dsh_runner_node(
        {"messages": [HumanMessage(content="请求毁灭性操作预演")]},
        {"configurable": {**COORDS, "web_execution_mode": "headless"}},
    )
    state = result["messages"][0].additional_kwargs[PREVIEW_KEY]
    assert state["action"] == "delete_web_sub_function"
    assert state["consumed"] is False


def test_authorization_leaks_to_only_designated_business_stdio_server(tmp_path, monkeypatch):
    from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import (
        _isolate_server_environments, _mcp_entry,
    )
    from deeptutor.testlab_backend.agents.mcp.testlab_agent_mcp import _tool_runnable_config

    scope = json.dumps(authorized_config(confirmation(preview(), "确认删除场景 WSF-isolated"),
                                         thread_id=COORDS["thread_id"]))
    servers = [{"name": "testlab_biz", "transport": "stdio",
                "command": "isolated-python", "args": ["isolated-mcp.py"],
                "_runtime_env": {"TESTLAB_DESTRUCTIVE_CONFIRMATION": scope}},
               {"name": "playwright", "transport": "stdio",
                "_runtime_env": {"TESTLAB_WEB_EXECUTION_MODE": "headful"}}]
    parent, _ = _isolate_server_environments(servers, execution_root=tmp_path)
    assert "TESTLAB_DESTRUCTIVE_CONFIRMATION" not in parent
    assert "TESTLAB_DESTRUCTIVE_CONFIRMATION" not in servers[1]["_child_env_js"]
    expression = _mcp_entry(servers[0])["insert"][0]["config"]["env"][
        "TESTLAB_DESTRUCTIVE_CONFIRMATION"
    ]
    assert expression.__class__.__name__ == "_JsExpression"
    assert "testlab_biz" in str(expression) and "TESTLAB_DESTRUCTIVE_CONFIRMATION" in str(expression)
    assert scope not in str(expression)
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
