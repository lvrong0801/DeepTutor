"""web_agent 的 dsh 驱动 Pregel 工厂.

当 env WEB_AGENT_RUNTIME=dsh 时, agent = make_dsh_agent (asynccontextmanager).
对外仍然 yield 一个 Pregel 实例, langgraph-api 完全无感知:
  - POST /threads/.../runs 走 langgraph_api 入口
  - langgraph_api 拿到我们返回的 Pregel, 调 .astream() / .ainvoke()
  - 我们的 Pregel 唯一 node "dsh_runner" 在跑前 spawn dsh headless CLI
  - dsh stdout 的 newline-delimited JSON events 被翻译成 langgraph messages stream

thread_id -> dsh session_id 映射存 data/dsh_runtime/<thread_id>/session.json，
进程缓存只作加速；session JSONL 由 dsh 的 session-persistence-jsonl 负责。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Optional

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.pregel import Pregel

from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import (
    DshConfig,
    DshEvent,
    DshWebAgentExecutor,
)
from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import (
    DshAgentAssets,
    build_runtime_env_for_assets,
    cleanup_browser_secret_files,
    _BROWSER_SECRET_VALUES,
    render_patch_yml_for_assets,
    resolve_bound_mcp_assets,
    prepare_runtime_config,
    scope_memory_workspace,
)

logger = logging.getLogger(__name__)

# thread_id -> dsh session_id 内存级映射(单进程内)
_thread_to_session: dict[str, str] = {}


def _session_file(thread_id: str) -> _Path:
    directory = runtime_dir_for(thread_id)
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "session.json"


def _get_session_id(thread_id: str) -> Optional[str]:
    if session := _thread_to_session.get(thread_id):
        return session
    try:
        session = json.loads(_session_file(thread_id).read_text(encoding="utf-8"))["session_id"]
        _thread_to_session[thread_id] = session
        return session
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _save_session_id(thread_id: str, session_id: str) -> None:
    _thread_to_session[thread_id] = session_id
    target = _session_file(thread_id)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps({"session_id": session_id}), encoding="utf-8")
    temporary.replace(target)


# ===================================================================== 资产装配
# web_agent 一次性 DshAgentAssets 单例(模块级);切 chat/api/... 时新增对应实例即可

from pathlib import Path as _Path  # noqa: E402

from deeptutor.testlab_backend.config.settings import settings as _settings  # noqa: E402

_REPO_ROOT = _Path(__file__).resolve().parents[4]


def runtime_dir_for(thread_id: str) -> _Path:
    """One home for the generated patch, preloader and session mapping."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", thread_id) or ".." in thread_id:
        raise ValueError("thread_id 必须是安全的单段标识，拒绝拼接会话目录")
    return _REPO_ROOT / "data" / "dsh_runtime" / thread_id


_WEB_AGENT_ASSETS: DshAgentAssets | None = None


def _original_web_system_prompt() -> str:
    """仅在实际生成 dsh prompt 时导入，绕开 agent.py 对本模块的切换依赖。"""
    from deeptutor.testlab_backend.agents.web_mcp.agent import SYSTEM_PROMPT

    return SYSTEM_PROMPT


def _get_web_agent_assets() -> DshAgentAssets:
    """静态资产进程内复用；MCP 动态绑定必须每个 run 重新解析。"""
    global _WEB_AGENT_ASSETS
    if _WEB_AGENT_ASSETS is None:
        _WEB_AGENT_ASSETS = DshAgentAssets(
            agent_slug="web_agent",
            prompt_base_file=None,
            prompt_loader=_original_web_system_prompt,
            biz_mcp_url="http://127.0.0.1:8007/mcp",
            biz_mcp_server_name="testlab_biz",
            skills_dirs=[_REPO_ROOT / ".claude" / "skills" / "web_mcp"],
            memory_label="Web 自动化测试助手",
            memory_ws_root=_Path(_settings.web_mcp_workspace_root).resolve(),
            inherit_mcp_bindings=True,
            enable_playwright_mcp=False,
            enable_tool_guards=True,
            shared_cli_apps=True,
        )
    return _WEB_AGENT_ASSETS


def _run_context(config: Optional[RunnableConfig]) -> tuple[dict[str, str], dict[str, str]]:
    """同时兼容 LangServe metadata 与 create_agent context 所在的 configurable。"""
    try:
        cfg = dict(config or {})
    except Exception:
        cfg = {}
    merged = dict(cfg.get("configurable") or {})
    merged.update(_config_metadata(config))
    context = {
        "project_identifier": str(merged.get("project_identifier") or ""),
        "folder_id": str(merged.get("folder_id") or ""),
        "user_id": str(merged.get("user_id") or merged.get("current_user_id") or ""),
        "project_id": str(merged.get("project_id") or ""),
        "kb_name": str(merged.get("kb_name") or ""),
        "template_type": str(merged.get("template_type") or ""),
        "enable_rag": str(merged.get("enable_rag", "")),
        "browser_auth_dataset": str(merged.get("browser_auth_dataset") or ""),
        "browser_auth_row": str(merged.get("browser_auth_row", "0")),
        "sub_function_id": str(merged.get("sub_function_id") or ""),
        "web_execution_mode": str(merged.get("web_execution_mode") or ""),
    }
    override = {key: str(merged[key]).strip() for key in
                ("llm_model", "llm_api_base", "llm_api_key") if merged.get(key)}
    if len(override) != 3:
        override = {}
    return context, override


def _extract_latest_user_text(state: MessagesState) -> str:
    """从 messages 取最近一条 HumanMessage 的 text."""
    msgs = state.get("messages") or []
    for m in reversed(msgs):
        if isinstance(m, HumanMessage):
            if isinstance(m.content, str):
                return m.content
            if isinstance(m.content, list):
                # multi-part content
                parts: list[str] = []
                for p in m.content:
                    if isinstance(p, dict) and p.get("type") == "text":
                        parts.append(str(p.get("text") or ""))
                    elif isinstance(p, str):
                        parts.append(p)
                return "\n".join(parts)
    return ""


def _extract_thread_id(state: MessagesState, config: Optional[RunnableConfig]) -> str:
    """从 RunnableConfig 的 configurable.thread_id / metadata.thread_id 拿 thread_id.

    langgraph node 收到的 config 是 RunnableConfig(近似 dict,但可能是
    TypedDict / Mapping 子类,不能假设是普通 dict);统一用 getattr-style + dict-style 双访问.
    """
    if config is not None:
        # langgraph RunnableConfig 实际是 dict-like TypedDict;
        # 但某些入口可能将其包装,所以先 dict() 展开,再按 key 取
        try:
            cfg_dict = dict(config) if not isinstance(config, dict) else config
        except Exception:
            cfg_dict = {}
        cfg = cfg_dict.get("configurable") or {}
        if isinstance(cfg, dict):
            tid = cfg.get("thread_id")
            if tid:
                return str(tid)
            tid = cfg.get("checkpoint_id")
            if tid:
                return str(tid)
        md = cfg_dict.get("metadata") or {}
        if isinstance(md, dict):
            tid = md.get("thread_id")
            if tid:
                return str(tid)
    # fallback: state 顶层 metadata (罕见)
    if isinstance(state, dict):
        md = state.get("metadata") or {}
        if isinstance(md, dict) and md.get("thread_id"):
            return str(md["thread_id"])
    return "no-thread-id"


def _config_metadata(config: Optional[RunnableConfig]) -> dict:
    """安全从 RunnableConfig 提取 metadata dict."""
    if config is None:
        return {}
    try:
        cfg_dict = dict(config) if not isinstance(config, dict) else config
    except Exception:
        return {}
    md = cfg_dict.get("metadata") or {}
    return dict(md) if isinstance(md, dict) else {}


async def _dsh_runner_node(state: MessagesState, config: RunnableConfig) -> dict:
    """Pregel 唯一 node: spawn dsh headless 跑当前用户消息, 返回 AIMessage delta.

    langgraph graph 约定 node 返回值 merge 到 state, MessagesState 默认 reducer
    会把 "messages": [...]  append 到现有 messages 列表.
    """
    thread_id = _extract_thread_id(state, config)
    user_text = _extract_latest_user_text(state)
    if not user_text:
        return {"messages": [AIMessage(content="(空输入,dsh 未执行)")]}

    # 运行时参数进入模型可见 prompt；模型覆盖凭据只进子进程 env。
    context, model_override = _run_context(config)
    project_identifier = context["project_identifier"]
    user_id = context["user_id"]
    session_id = _get_session_id(thread_id)
    prepared = None
    runtime_dir = runtime_dir_for(thread_id)
    if context.get("web_execution_mode") == "headful":
        if not context.get("project_identifier"):
            raise ValueError("可见 Web 测试缺少 project_identifier，拒绝读取其他项目的数据")
        from deeptutor.testlab_backend.agents.web_mcp.browser_auth import apply_browser_auth_context
        from deeptutor.testlab_backend.agents.web_mcp.shared_browser import browser_allocation

        # General Web chat may be a question or a public-site exploration.
        # Only explicit scene/dataset declarations opt into account lookup.
        context.update(
            await apply_browser_auth_context(context, required=False),
            **browser_allocation(),
        )
    try:
        assets, enable_rag = await resolve_bound_mcp_assets(
            _get_web_agent_assets(), runtime_context=context,
        )
        # Web 原生中间件没有 RAG 开关：绑定知识库即维持其默认启用行为。
        enable_rag = context.get("enable_rag", "").strip().lower() not in ("0", "false", "no") and enable_rag
        assets = await scope_memory_workspace(assets, context)
        prepared = await prepare_runtime_config(assets, enable_rag, context, thread_id)
        patch = await render_patch_yml_for_assets(
            assets, thread_id=thread_id, project_id=project_identifier, user_id=user_id,
            runtime_context=context, model_override=model_override, enable_rag=enable_rag,
            prepared=prepared,
        )
        if patch.parent != runtime_dir:
            raise RuntimeError("dsh patch、session 与执行工作区必须属于同一运行目录")
        cfg = DshConfig(dsh_patch=patch, cwd=runtime_dir, preload_script=runtime_dir / "mcp-env.cjs")
        executor = DshWebAgentExecutor(cfg)
        executor.protect_browser_secrets(prepared.__dict__.get(_BROWSER_SECRET_VALUES, ()))
        extra_env = await build_runtime_env_for_assets(
            assets, thread_id, project_identifier, user_id,
            runtime_context=context, model_override=model_override, enable_rag=enable_rag,
            prepared=prepared,
        )
    except BaseException:
        # Preparation failed before any executor/browser child could start.
        cleanup_browser_secret_files(runtime_dir, prepared)
        raise

    # 聚合 dsh stream 为一段 final_text(注: langgraph chunk 流由外层 Pregel stream 协议处理)
    texts: list[str] = []
    thinkings: list[str] = []
    tool_calls: list[tuple[str, dict]] = []
    diagnostics: list[str] = []
    final_text = ""
    error_msg: Optional[str] = None

    logger.info(
        "[dsh-driver] thread=%s session=%s project=%s user=%s task=%s...",
        thread_id, session_id, project_identifier, user_id, user_text[:80],
    )

    # ========================================================================
    # 实时 dsh_progress: 把每个 DshEvent 推到 langgraph "custom" stream channel,
    # 前端 useStream.onCustomEvent 订阅 (SDK 检测到 callback 自动 include custom mode)。
    # 不写 messages channel,不影响最终 PG state / dsh_meta,纯粹为 UI 即时反馈。
    try:
        from langgraph.config import get_stream_writer
        writer = get_stream_writer()
    except Exception:
        writer = None  # unit test / no runtime context

    def _emit(kind: str, payload: dict) -> None:
        if writer is None:
            return
        try:
            writer({
                "channel": "dsh_progress",
                "kind": kind,
                "agent_slug": "web_agent",
                "thread_id": thread_id,
                **payload,
            })
        except Exception:
            logger.debug("[dsh-driver] stream_writer failed", exc_info=True)

    _emit("turn_start", {
        "session_id": session_id,
        "user_text_preview": user_text[:120],
    })

    try:
        from deeptutor.testlab_backend.agents.web_mcp.shared_browser import shared_browser_lock
        async with shared_browser_lock(context):
            async for ev in executor.stream_chat(user_text, session_id=session_id, extra_env=extra_env):
                if ev.session_id:
                    _save_session_id(thread_id, ev.session_id)
                if ev.type == "text" and ev.text:
                    texts.append(ev.text)
                    _emit("text", {"text": ev.text[:400]})
                elif ev.type == "thinking" and ev.text:
                    thinkings.append(ev.text)
                    _emit("thinking", {"text": ev.text[:400]})
                elif ev.type == "tool_call" and ev.tool_name:
                    tool_calls.append((ev.tool_name, ev.raw))
                    _emit("tool_call", {
                        "tool_name": ev.tool_name,
                        "callId": ev.raw.get("callId"),
                        "input_preview": str(ev.raw.get("input"))[:300] if ev.raw.get("input") is not None else None,
                    })
                elif ev.type == "tool_result":
                    _emit("tool_result", {
                        "tool_name": ev.tool_name,
                        "callId": ev.raw.get("callId"),
                        "status": ev.raw.get("status"),
                        "result_preview": str(ev.raw.get("result"))[:300] if ev.raw.get("result") is not None else None,
                    })
                elif ev.type == "final" and ev.text:
                    final_text = ev.text
                    _emit("final", {"text": ev.text[:400]})
                elif ev.type == "diagnostic":
                    if ev.text:
                        diagnostics.append(ev.text)
                    _emit("diagnostic", {"text": ev.text or ""})
                elif ev.type == "error":
                    error_msg = ev.error or "unknown"
                    _emit("error", {"error": error_msg})
    finally:
        # stream_chat has already awaited its owned process cleanup before this
        # boundary is reached, including generator cancellation. Keep reports,
        # session JSONL and other historical evidence untouched.
        cleanup_browser_secret_files(runtime_dir, prepared)

    final_session_id = _get_session_id(thread_id)
    _emit("turn_end", {
        "session_id": final_session_id,
        "text_segments": len(texts),
        "tool_calls": len(tool_calls),
        "error": error_msg,
    })

    logger.info(
        "[dsh-driver] thread=%s done: session=%s->%sTextsThink=%d tool=%d err=%s",
        thread_id, session_id, final_session_id,
        len(texts), len(tool_calls), error_msg,
    )

    # 拼接最终 AI 消息: 简单约定 - final_text 优先,否则合并 text segments
    body = final_text or "\n".join(texts) or "(dsh 未产生文本输出)"
    if error_msg and not final_text:
        body = f"dsh 执行错误: {error_msg}\n\n" + body

    # 把工具调用 / thinking 摘要挂到 additional_kwargs, 便于前端/诊断消费
    meta = {
        "dsh_session_id": final_session_id,
        "dsh_tool_call_count": len(tool_calls),
        "dsh_tool_calls": [
            {"name": name, "callId": raw.get("callId")}
            for name, raw in tool_calls
        ],
        "dsh_thinking_segments": len(thinkings),
        "dsh_error": error_msg,
        # Retain bounded diagnostics for security/startup acceptance; dsh can
        # exit 0 with a model answer even when every MCP plugin is inactive.
        "dsh_diagnostics": diagnostics[-20:],
        "agent_slug": "web_agent",
    }

    return {
        "messages": [
            AIMessage(content=body, additional_kwargs={"dsh_meta": meta}),
        ]
    }


def _build_pregel() -> Pregel:
    """组装一个真 Pregel,内部只一个 dsh_runner node."""
    builder: StateGraph = StateGraph(MessagesState)
    builder.add_node("dsh_runner", _dsh_runner_node)
    builder.add_edge(START, "dsh_runner")
    builder.add_edge("dsh_runner", END)
    return builder.compile()


@asynccontextmanager
async def make_dsh_agent() -> AsyncIterator[Pregel]:
    """asynccontextmanager 工厂, 对齐 agent.py 的 make_agent 语义.

    langgraph_api 期望: graph = await anext(make_agent()) ; 退出时清理.
    """
    pregel = _build_pregel()
    logger.info("[dsh-driver] web_agent in dsh runtime mode (single-node Pregel)")
    try:
        yield pregel
    finally:
        # 进程级: 清内存映射; dsh 子进程在每次 run 完都会回归 wait
        _thread_to_session.clear()
        logger.info("[dsh-driver] make_dsh_agent shutdown")
