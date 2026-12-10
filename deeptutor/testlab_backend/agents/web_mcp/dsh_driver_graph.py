"""web_agent 的 dsh 驱动 Pregel 工厂.

当 env WEB_AGENT_RUNTIME=dsh 时, agent = make_dsh_agent (asynccontextmanager).
对外仍然 yield 一个 Pregel 实例, langgraph-api 完全无感知:
  - POST /threads/.../runs 走 langgraph_api 入口
  - langgraph_api 拿到我们返回的 Pregel, 调 .astream() / .ainvoke()
  - 我们的 Pregel 唯一 node "dsh_runner" 在跑前 spawn dsh headless CLI
  - dsh stdout 的 newline-delimited JSON events 被翻译成 langgraph messages stream

thread_id -> (dsh session_id, 会话 cwd) 映射存
`data/dsh_runtime/<thread_id>/session.json`，进程缓存只作加速。
session JSONL 由 DSH 的 session-persistence-jsonl 按各自 DSH_HOME 负责。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any, AsyncIterator, Optional
from uuid import UUID

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.pregel import Pregel

from deeptutor.testlab_backend.agents.web_mcp.browser_execution import execution_config
from deeptutor.testlab_backend.agents.web_mcp.llm_override import (
    resolve_model_selection_override,
)
from deeptutor.testlab_backend.services.destructive_confirmation import (
    authorize_turn, authorized_config, confirmation_metadata, consume_preview, record_preview,
)

from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import (
    DshConfig,
    DshEvent,
    DshWebAgentExecutor,
    begin_dsh_capture,
    dsh_session_home,
    finish_dsh_capture,
    load_dsh_session,
    save_dsh_session,
    skill_manifest_sha256,
)
from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import (
    DshAgentAssets,
    DshRunControl,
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


def _web_run_reference(value: Any, depth: int = 0) -> str | None:
    """Find a submitted Web run only in structured business-result envelopes."""
    if depth > 6 or not isinstance(value, dict):
        return None
    run_id = value.get("run_id")
    identifier = value.get("identifier")
    if isinstance(run_id, str) and isinstance(identifier, str) and identifier.startswith("WTR-"):
        try:
            UUID(run_id)
        except ValueError:
            pass
        else:
            return run_id
    for key in ("business_result", "result", "data", "structuredContent"):
        reference = _web_run_reference(value.get(key), depth + 1)
        if reference:
            return reference
    # FastMCP serializes dictionary results into text content on the wire. Parse
    # only complete JSON text blocks; arbitrary model prose is never a run record.
    content = value.get("content")
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "text":
                continue
            text = block.get("text")
            if not isinstance(text, str):
                continue
            try:
                decoded = json.loads(text)
            except (json.JSONDecodeError, TypeError):
                continue
            reference = _web_run_reference(decoded, depth + 1)
            if reference:
                return reference
    return None


def _format_dsh_handoff(
    error: str, tool_calls: list[tuple[str, dict]], run_status: dict | None,
) -> str:
    """An interrupted turn gets a useful handoff, not a generic transport error."""
    last_tool = tool_calls[-1][0] if tool_calls else "本轮业务处理"
    lines = [
        "### 本轮未完成：执行链已中止",
        "- **已完成/已执行到的步骤**：" + (
            "；".join(str(step) for step in run_status.get("completed_steps") or [])
            if run_status and run_status.get("completed_steps") else f"最后调用到 `{last_tool}`"
        ),
        "- **当前步骤**：" + str(
            (run_status or {}).get("current_step") or last_tool
        ),
        "- **遇到的问题**：" + error[-4000:],
    ]
    if run_status:
        lines.append(
            "- **后台运行核对**："
            f"`{run_status.get('identifier')}` / `{run_status.get('run_id')}`，"
            f"数据库状态为 `{run_status.get('status')}`；"
            "提交执行不代表测试通过。"
        )
    lines.append("- **下一步**：" + str(
        (run_status or {}).get("next_step")
        or "根据最后一次真实工具结果修复上述问题后，从该步骤继续；不得把未执行的部分报成完成。"
    ))
    return "\n".join(lines)


async def _read_interrupted_web_status(tool_results: list[dict]) -> dict | None:
    submitted_by = {
        "run_webtest_suite", "web__run_webtest_suite",
        "mcp__testlab_biz__run_webtest_suite",
    }
    run_id = next((reference for item in reversed(tool_results)
                   if item.get("tool_name") in submitted_by
                   and (reference := _web_run_reference(item.get("result"))) is not None), None)
    if run_id is None:
        return None
    from deeptutor.testlab_backend.agents.web_mcp.tools.execution_tools import get_test_execution_status
    try:
        return await get_test_execution_status.coroutine(run_id, wait_seconds=0)
    except Exception as exc:  # Preserve the original watchdog error as primary evidence.
        logger.warning("[dsh-driver] interrupted run status lookup failed: %s", exc)
        return None


def dsh_session_cwd(thread_id: str) -> _Path:
    """Stable cwd for new sessions; every turn still owns its execution files."""
    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import dsh_session_cwd as session_cwd
    return session_cwd(runtime_dir_for(thread_id), "web_agent")


def _session_file(thread_id: str) -> _Path:
    directory = runtime_dir_for(thread_id)
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "session.json"


def _get_session_id(thread_id: str) -> Optional[str]:
    # Cwd deliberately comes from the validated mapping, not request metadata.
    session = load_dsh_session(runtime_dir_for(thread_id), "web_agent").session_id
    if session:
        _thread_to_session[thread_id] = session
    return session


def _session_cwd(thread_id: str) -> _Path:
    return load_dsh_session(runtime_dir_for(thread_id), "web_agent").cwd


def _save_session_id(thread_id: str, session_id: str, cwd: Optional[_Path] = None) -> None:
    state = save_dsh_session(runtime_dir_for(thread_id), "web_agent", session_id, cwd)
    _thread_to_session[thread_id] = state.session_id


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
    """仅载入能力 profile，不创建模型或旧执行后端。"""
    from deeptutor.testlab_backend.agents.web_mcp.profile import SYSTEM_PROMPT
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
            skills_dirs=[
                _REPO_ROOT / ".claude" / "skills" / "web_mcp",
                # Reuse the actual BrowserSkill procedures, including references.
                # No other agent inherits this browser-specific source.
                _REPO_ROOT / ".workbuddy" / "skills" / "browser-skill",
            ],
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
    for key, value in _config_metadata(config).items():
        if value not in (None, "") or key not in merged:
            merged[key] = value
    normalized = execution_config({"configurable": merged})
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
        "web_execution_mode": str(normalized.get("web_execution_mode") or ""),
    }
    # 对话里选中的模型只以 profile/model 两个 id 到达服务端；网关与密钥在这里解析，
    # 凭据永远不下发浏览器（llm_override 缺参时明确报错，不静默退回默认模型）。
    return context, resolve_model_selection_override(merged)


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


async def _dsh_runner_node(
    state: MessagesState, config: RunnableConfig,
    run_control: Optional[DshRunControl] = None,
) -> dict:
    """Pregel 唯一 node: spawn dsh headless 跑当前用户消息, 返回 AIMessage delta.

    langgraph graph 约定 node 返回值 merge 到 state, MessagesState 默认 reducer
    会把 "messages": [...]  append 到现有 messages 列表.
    """
    control = run_control or DshRunControl()
    if not isinstance(control, DshRunControl):
        raise TypeError("dsh run_control 必须由可信后端构造")
    thread_id = _extract_thread_id(state, config)
    user_text = _extract_latest_user_text(state)
    if not user_text:
        return {"messages": [AIMessage(content="(空输入,dsh 未执行)")]}

    # 运行时参数进入模型可见 prompt；模型覆盖凭据只进子进程 env。
    context, model_override = _run_context(config)
    authorization = authorize_turn(
        list(state.get("messages") or []), project_identifier=context["project_identifier"],
        thread_id=thread_id, user_id=context["user_id"],
    )
    project_identifier = context["project_identifier"]
    user_id = context["user_id"]
    session_id = _get_session_id(thread_id)
    prepared = None
    runtime_dir = runtime_dir_for(thread_id)
    if context.get("web_execution_mode") == "headful":
        if not context.get("project_identifier"):
            raise ValueError("可见 Web 测试缺少 project_identifier，拒绝读取其他项目的数据")
        # Ordinary text and runtime preparation must not allocate browser
        # identities or read credentials. Only an actual browser-tool proxy does.
        context["web_execution_mode"] = "headful"
    # No Chrome at chat/runtime preparation. Browser tool proxies acquire it lazily.
    async def prepare_runtime():
        nonlocal context, prepared
        if context.get("sub_function_id") or context.get("browser_auth_dataset"):
            from deeptutor.testlab_backend.agents.web_mcp.browser_auth import apply_browser_auth_context
            context = await apply_browser_auth_context(context, required=False)
        assets, enable_rag = await resolve_bound_mcp_assets(
            _get_web_agent_assets(), runtime_context=context, run_control=control,
        )
        # Web 原生中间件没有 RAG 开关：绑定知识库即维持其默认启用行为。
        enable_rag = context.get("enable_rag", "").strip().lower() not in ("0", "false", "no") and enable_rag
        assets = await scope_memory_workspace(assets, context)
        if control.workspace_root is not None:
            assets = replace(
                assets, memory_ws_root=control.workspace_root,
                workspace_ws_root=control.workspace_root,
            )
        if authorization:
            context = {
                **context,
                "TESTLAB_DESTRUCTIVE_CONFIRMATION": json.dumps(
                    authorized_config(authorization, thread_id=thread_id), ensure_ascii=False,
                ),
            }
        prepared = await prepare_runtime_config(
            assets, enable_rag, context, thread_id, run_control=control,
        )
        patch = await render_patch_yml_for_assets(
            assets, thread_id=thread_id, project_id=project_identifier, user_id=user_id,
            # The spoken/prepared authorization and the child binding must be
            # the same one-run scope. Plain context would issue an empty value.
            runtime_context=context, model_override=model_override, enable_rag=enable_rag,
            prepared=prepared,
        )
        execution_dir = prepared.execution_root or patch.parent
        if patch.parent != execution_dir:
            raise RuntimeError("dsh patch 与 execution 工作区必须属于同一运行目录")
        from deeptutor.testlab_backend.provider.host_integration import (
            TestcaseHostSettings, install_web_guard_preload,
        )
        node_bin = TestcaseHostSettings.from_environment().node_bin
        install_web_guard_preload(execution_dir / "mcp-env.cjs", node_bin=node_bin)
        cfg = DshConfig(
            dsh_patch=patch, cwd=_session_cwd(thread_id),
            preload_script=execution_dir / "mcp-env.cjs",
            dsh_home=control.session_home or dsh_session_home("web_agent"),
            node_bin=node_bin,
        )
        executor = DshWebAgentExecutor(cfg)
        executor.protect_browser_secrets(prepared.__dict__.get(_BROWSER_SECRET_VALUES, ()))
        extra_env = await build_runtime_env_for_assets(
            assets, thread_id, project_identifier, user_id,
            runtime_context=context, model_override=model_override, enable_rag=enable_rag,
            prepared=prepared,
        )
        return prepared, executor, extra_env, execution_dir

    try:
        prepared, executor, extra_env, execution_dir = await prepare_runtime()
    except BaseException:
        cleanup_browser_secret_files(runtime_dir, prepared)
        raise

    try:
        capture = await begin_dsh_capture(
            agent="web_agent", thread_id=thread_id, execution_id=prepared.execution_id,
            artifact_dir=execution_dir / "learning",
            origin=control.origin, learning_active=prepared.learning_active,
            skill_manifest_sha256=skill_manifest_sha256(prepared.skills_dirs),
        )
    except BaseException:
        # A capture that never began cannot use the stream finally below.
        cleanup_browser_secret_files(runtime_dir, prepared)
        raise
    # 聚合 dsh stream 为一段 final_text(注: langgraph chunk 流由外层 Pregel stream 协议处理)
    texts: list[str] = []
    thinkings: list[str] = []
    tool_calls: list[tuple[str, dict]] = []
    tool_results: list[dict[str, Any]] = []
    diagnostics: list[str] = []
    final_text = ""
    errors: list[str] = []
    error_msg: Optional[str] = None
    dsh_terminal_reason: Optional[dict[str, Any]] = None
    pending_preview: dict[str, Any] | None = None
    preview_attempted = False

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

    capture_outcome = "completed"
    capture_error: Optional[str] = None
    try:
        from deeptutor.testlab_backend.agents.web_mcp.shared_browser import shared_browser_lock
        async with shared_browser_lock(context):
            async for ev in executor.stream_chat(user_text, session_id=session_id, extra_env=extra_env):
                capture.observe(ev)
                if ev.type == "status" and ev.raw.get("phase") == "turn_start":
                    dsh_terminal_reason = None
                elif ev.type == "status" and ev.raw.get("phase") == "turn_end":
                    dsh_terminal_reason = (
                        dict(ev.raw["reason"]) if isinstance(ev.raw.get("reason"), dict) else None
                    )
                elif ev.type == "final" and isinstance(ev.raw.get("reason"), dict):
                    dsh_terminal_reason = dict(ev.raw["reason"])
                if ev.type == "session":
                    # Capture receives a redacted raw event; never persist the
                    # redaction marker as the actual immutable session cwd.
                    _save_session_id(thread_id, ev.session_id, ev.raw.get("cwd"))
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
                    tool_results.append({
                        "callId": ev.raw.get("callId"), "tool_name": ev.tool_name,
                        "result": ev.raw.get("result"),
                    })
                    tool_results = tool_results[-100:]
                    if authorization and ev.tool_name in {
                        authorization["action"], f"mcp__testlab_biz__{authorization['action']}",
                    }:
                        preview_attempted = True
                    if not authorization:
                        pending_preview = record_preview(
                            pending_preview, ev.tool_name or "", ev,
                            thread_id=thread_id, user_id=user_id,
                            project_identifier=project_identifier,
                        )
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
                    message = ev.error or "unknown"
                    errors.append(message)
                    _emit("error", {"error": message})
        error_msg = "\n".join(errors) if errors else None
        if error_msg:
            capture_outcome = "error"
            capture_error = error_msg
    except asyncio.CancelledError:
        capture_outcome = "cancelled"
        raise
    except Exception as exc:
        capture_outcome = "error"
        error_msg = "\n".join([*errors, str(exc) or type(exc).__name__])
        capture_error = error_msg
        # Return the same structured handoff as a DSH error event. The original
        # exception remains in logs/capture; user cancellation is handled above.
        logger.exception("[dsh-driver] stream failed; returning structured handoff")
    finally:
        # stream_chat has already awaited its owned process cleanup before this
        # boundary is reached, including generator cancellation. Keep reports,
        # session JSONL and other historical evidence untouched. Auxiliary
        # cleanup must not replace the stream result, and shielding capture
        # preserves its one terminal record when the outer run is cancelled.
        cleanup_cancelled = False
        capture_finish_cancelled = False
        try:
            cleanup_browser_secret_files(runtime_dir, prepared)
        except asyncio.CancelledError:
            cleanup_cancelled = True
            logger.warning("[dsh-driver] Browser secret cleanup cancelled")
        except Exception:
            logger.exception("[dsh-driver] Browser secret cleanup failed")
        capture_finish = asyncio.create_task(finish_dsh_capture(
            capture, session_id=_get_session_id(thread_id) or "",
            outcome=capture_outcome, error=capture_error,
            user_input=user_text, final_text=final_text or "\n".join(texts),
            tool_calls=[{"name": name, **raw} for name, raw in tool_calls],
        ))
        while not capture_finish.done():
            try:
                await asyncio.shield(capture_finish)
            except asyncio.CancelledError:
                if capture_finish.done():
                    # A failed child releases its waiter too; inspect its result
                    # rather than misclassifying it as external cancellation.
                    break
                capture_finish_cancelled = True
                logger.warning("[dsh-driver] Capture finish wait cancelled")
            except Exception:
                break
        if capture_finish.done():
            try:
                capture_finish.result()
            except asyncio.CancelledError:
                capture_finish_cancelled = True
                logger.warning("[dsh-driver] Capture finish cancelled", exc_info=True)
            except Exception:
                logger.exception("[dsh-driver] Capture finish failed")
        if capture_outcome == "cancelled" or (
            (cleanup_cancelled or capture_finish_cancelled)
            and capture_outcome == "completed"
        ):
            raise asyncio.CancelledError()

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
    interrupted_run_status = None
    if error_msg:
        interrupted_run_status = await _read_interrupted_web_status(tool_results)
        body = _format_dsh_handoff(error_msg, tool_calls, interrupted_run_status)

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
        "dsh_interrupted_run_status": interrupted_run_status,
        "dsh_terminal_reason": dsh_terminal_reason,
        # Retain bounded diagnostics for security/startup acceptance; dsh can
        # exit 0 with a model answer even when every MCP plugin is inactive.
        "dsh_diagnostics": diagnostics[-20:],
        "execution_id": prepared.execution_id,
        "agent_slug": "web_agent",
    }
    # A single confirmed turn permits one attempted operation, including a
    # failure. Cancellation cannot return a usable pending preview: the DSH
    # subprocess may already have received the irrevocable operation.
    if authorization:
        pending_preview = consume_preview(authorization)
    approval_metadata = confirmation_metadata(pending_preview)

    return {
        "messages": [
            AIMessage(content=body, additional_kwargs={"dsh_meta": meta, **approval_metadata}),
        ]
    }


def _build_pregel(run_control: Optional[DshRunControl] = None) -> Pregel:
    """Assemble a Pregel whose node owns validated backend control."""
    control = run_control or DshRunControl()
    if not isinstance(control, DshRunControl):
        raise TypeError("dsh run_control 必须由可信后端构造")

    async def run(state: MessagesState, config: RunnableConfig) -> dict:
        return await _dsh_runner_node(state, config, run_control=control)

    builder: StateGraph = StateGraph(MessagesState)
    builder.add_node("dsh_runner", run)
    builder.add_edge(START, "dsh_runner")
    builder.add_edge("dsh_runner", END)
    return builder.compile()


def make_dsh_agent_for_backend(
    run_control: Optional[DshRunControl] = None,
):
    """Build a zero-argument graph factory with backend-owned run control.

    LangGraph API passes a request Config to any factory with a parameter.
    Keep that transport boundary separate from trusted evaluation controls.
    """
    control = run_control or DshRunControl()
    if not isinstance(control, DshRunControl):
        raise TypeError("dsh run_control 必须由可信后端构造")

    @asynccontextmanager
    async def _make() -> AsyncIterator[Pregel]:
        # The Loader gets a zero-argument factory, never a request Config here.
        pregel = _build_pregel(run_control=control)
        logger.info("[dsh-driver] web_agent in dsh runtime mode (single-node Pregel)")
        try:
            yield pregel
        finally:
            # 进程级: 清内存映射; dsh 子进程在每次 run 完都会回归 wait
            _thread_to_session.clear()
            logger.info("[dsh-driver] make_dsh_agent shutdown")

    return _make


# Production Loader contract: a zero-argument factory, not a Config factory.
make_dsh_agent = make_dsh_agent_for_backend()
