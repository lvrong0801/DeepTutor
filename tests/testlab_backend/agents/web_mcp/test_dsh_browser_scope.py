"""The default Web driver covers the complete task with its browser lease."""
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from langchain_core.messages import HumanMessage

from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_graph as driver, shared_browser


@pytest.mark.asyncio
async def test_dsh_run_uses_one_lease_for_tools_and_execution(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(driver, "runtime_dir_for", lambda _thread: tmp_path)
    monkeypatch.setattr(driver, "_run_context", lambda _config: ({
        "web_execution_mode": "headful", "project_identifier": "PR-1",
        "enable_rag": "0", "user_id": "test-user",
    }, {}))
    monkeypatch.setattr(
        "deeptutor.testlab_backend.agents.web_mcp.browser_auth.apply_browser_auth_context",
        AsyncMock(return_value={}),
    )
    monkeypatch.setattr(
        "deeptutor.testlab_backend.agents.web_mcp.shared_browser.browser_allocation",
        lambda: {
            "TESTLAB_WEB_CDP_ENDPOINT": "http://127.0.0.1:9222",
            "TESTLAB_WEB_BSK_INSTANCE_ID": "test-instance",
            "TESTLAB_WEB_BROWSER_PROFILE_DIR": str(tmp_path / "profile"),
            "TESTLAB_WEB_BROWSER_ROOT": str(tmp_path / "browser"),
        },
    )

    from scripts.browser_lazy_mcp import LazyBrowser
    monkeypatch.setattr(LazyBrowser, "activate", Mock(
        side_effect=AssertionError("工具目录与模型准备不应打开 Chrome"),
    ))
    monkeypatch.setattr(driver, "resolve_bound_mcp_assets", AsyncMock(return_value=([], False)))
    monkeypatch.setattr(driver, "scope_memory_workspace", AsyncMock(side_effect=lambda assets, _context: assets))
    monkeypatch.setattr(driver, "prepare_runtime_config", AsyncMock(side_effect=lambda *_args, **_kwargs: calls.append("prepare") or SimpleNamespace(execution_root=None, execution_id="test-execution", learning_active=False, skills_dirs=[])))
    monkeypatch.setattr(driver, "render_patch_yml_for_assets", AsyncMock(return_value=tmp_path / "patch.yml"))
    monkeypatch.setattr(driver, "build_runtime_env_for_assets", AsyncMock(return_value={}))
    executor = SimpleNamespace(protect_browser_secrets=Mock())

    async def stream_chat(*_args, **_kwargs):
        calls.append("model_tools_execute")
        yield SimpleNamespace(
            type="final", text="页面读取完成", session_id="test-session",
            error=None, raw={"reason": {"kind": "completed"}}, tool_name=None,
        )

    executor.stream_chat = stream_chat
    monkeypatch.setattr(driver, "DshWebAgentExecutor", lambda _config: executor)
    monkeypatch.setattr(driver, "_get_session_id", lambda _thread: "test-session")
    monkeypatch.setattr(driver, "_save_session_id", lambda *_args: None)
    monkeypatch.setattr(driver, "cleanup_browser_secret_files", lambda *_args: calls.append("secret_cleanup"))
    result = await driver._dsh_runner_node(
        {"messages": [HumanMessage(content="读取公开健康页面")]},
        {"configurable": {
            "thread_id": "private-test-thread", "web_execution_mode": "headful",
            "project_identifier": "PR-1",
        }},
    )
    assert result["messages"][0].content == "页面读取完成"
    assert "model_tools_execute" in calls, (
        calls, result["messages"][0].content, result["messages"][0].additional_kwargs,
    )
    assert calls.index("prepare") < calls.index("model_tools_execute") < calls.index("secret_cleanup")
    assert result["messages"][0].content == "页面读取完成"


@pytest.mark.asyncio
async def test_real_dsh_runner_resolves_scene_credentials_before_child_preparation(monkeypatch, tmp_path):
    calls = {}
    monkeypatch.setattr(driver, "runtime_dir_for", lambda _thread: tmp_path)
    monkeypatch.setattr(driver, "authorize_turn", Mock(return_value=None))
    selected = AsyncMock(side_effect=lambda context, required: context | {
        "browser_auth_dataset": "selected-dataset", "browser_auth_row": "0",
    })
    monkeypatch.setattr(
        "deeptutor.testlab_backend.agents.web_mcp.browser_auth.apply_browser_auth_context",
        selected,
    )
    assets = driver.DshAgentAssets(
        agent_slug="web_agent", prompt_base_file=Path(__file__),
        biz_mcp_url=None, inherit_mcp_bindings=False, skills_dirs=[],
    )
    monkeypatch.setattr(driver, "resolve_bound_mcp_assets", AsyncMock(return_value=(assets, False)))
    monkeypatch.setattr(driver, "scope_memory_workspace", AsyncMock(side_effect=lambda asset, _context: asset))

    async def stop_before_launch(*_args, **kwargs):
        calls.update(kwargs.get("runtime_context") or _args[2])
        raise RuntimeError("verified-before-model-launch")

    monkeypatch.setattr(driver, "prepare_runtime_config", stop_before_launch)
    with pytest.raises(RuntimeError, match="verified-before-model-launch"):
        await driver._dsh_runner_node(
            {"messages": [HumanMessage(content="新增模型广场案例")]},
            {"configurable": {
                "thread_id": "web-scene-test", "web_execution_mode": "headful",
                "project_identifier": "PR-1", "sub_function_id": "scene-uuid",
            }},
        )
    assert selected.await_count == 1
    assert selected.await_args.kwargs["required"] is False
    assert selected.await_args.args[0]["sub_function_id"] == "scene-uuid"
    assert calls["browser_auth_dataset"] == "selected-dataset"
