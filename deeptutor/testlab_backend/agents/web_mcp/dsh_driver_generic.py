"""通用 dsh driver Pregel 工厂 — 复用装配协议，不跨 agent 复用能力身份。

替代 web_mcp/dsh_driver_graph.py 的硬编码 web_agent assets 单例,改为按 agent_slug 参数化:

  from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import make_dsh_agent_for

  # 在 api/agent.py 尾部:
  if os.environ.get("API_AGENT_RUNTIME", "").lower() == "dsh":
      agent = make_dsh_agent_for("api")

每个 agent 注册自己的 DshAgentAssets,slug -> assets 一次性注册表(map).
不同 agent 的 fastmcp MCP server 端口不一样:web=8007, api=8011, perf=8012, security=8013, android=8014, testcase=8015.
"""

from __future__ import annotations

import json
import logging
import re
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import AsyncIterator, Optional

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.pregel import Pregel

from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import (
    DshConfig,
    DshWebAgentExecutor,
    dsh_session_home,
)
from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import (
    DshAgentAssets,
    build_runtime_env_for_assets,
    render_patch_yml_for_assets,
    resolve_bound_mcp_assets,
    prepare_runtime_config,
    scope_memory_workspace,
    _BROWSER_SECRET_VALUES,
    cleanup_browser_secret_files,
)
from deeptutor.testlab_backend.config.settings import settings

logger = logging.getLogger(__name__)

# thread_id -> dsh session_id 进程内映射(按 slug 分隔,不同 agent 不共享)
_thread_to_session_by_slug: dict[str, dict[str, str]] = {}


# ===================================================================== 资产注册表
# slug -> DshAgentAssets;lazy init,不 import 各自 agent.py 避免循环

_REPO_ROOT = Path(__file__).resolve().parents[4]

def _runtime_dir(thread_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", thread_id) or ".." in thread_id:
        raise ValueError("thread_id 必须是安全的单段标识，拒绝拼接会话目录")
    return _REPO_ROOT / "data" / "dsh_runtime" / thread_id


def _session_file(slug: str, thread_id: str) -> Path:
    if slug not in _ORIGINAL_MODULES:
        raise ValueError(f"未知 agent，拒绝使用其 dsh 会话: {slug!r}")
    filename = "session.json" if slug == "web_agent" else f"session-{slug}.json"
    return _runtime_dir(thread_id) / filename


def _get_session_id(slug: str, thread_id: str) -> Optional[str]:
    session = _thread_to_session_by_slug.setdefault(slug, {})
    if session_id := session.get(thread_id):
        return session_id
    try:
        document = json.loads(_session_file(slug, thread_id).read_text(encoding="utf-8"))
        session_id = document["session_id"]
        # 原 Web session.json 没有 slug 字段，只对 Web 做这一兼容。
        if document.get("agent_slug", slug) != slug:
            raise ValueError("会话映射属于另一个 agent")
        if isinstance(session_id, str) and session_id:
            session[thread_id] = session_id
            return session_id
    except (OSError, ValueError, KeyError, TypeError):
        logger.warning("[dsh-driver:%s] 无可用持久会话，将新建 session: thread=%s", slug, thread_id)
    return None


def _save_session_id(slug: str, thread_id: str, session_id: str) -> None:
    if not isinstance(session_id, str) or not session_id:
        raise ValueError("dsh session_id 必须是非空字符串")
    target = _session_file(slug, thread_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps({"session_id": session_id, "agent_slug": slug}), encoding="utf-8")
    temporary.replace(target)
    _thread_to_session_by_slug.setdefault(slug, {})[thread_id] = session_id

_ASSETS_REGISTRY: dict[str, DshAgentAssets] = {}
_ORIGINAL_MODULES = {
    "web_agent": "web_mcp", "api_agent": "api", "perf_agent": "perf",
    "security_agent": "security", "android_agent": "android",
    "testcase_generator_agent": "testcase", "scheduler_agent": "scheduler",
    "infra_agent": "infra", "chat_agent": "chat",
}


def _build_assets_for(slug: str) -> DshAgentAssets:
    """按 slug 一次性组建 DshAgentAssets(lazy)."""

    if slug == "web_agent":
        from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_graph import _get_web_agent_assets

        return _get_web_agent_assets()

    if slug == "api_agent":
        return DshAgentAssets(
            agent_slug="api_agent",
            prompt_base_file=_REPO_ROOT / "data" / "dsh_profile_api_agent" / "api_agent_prompt.txt",
            biz_mcp_url="http://127.0.0.1:8011/mcp",
            biz_mcp_server_name="testlab_api",
            skills_dirs=[_REPO_ROOT / ".claude" / "skills" / "api"],
            memory_label="API 自动化测试助手",
            memory_ws_root=Path(settings.api_workspace_root).resolve(),
            enable_playwright_mcp=False,
        )

    if slug == "perf_agent":
        return DshAgentAssets(
            agent_slug="perf_agent",
            prompt_base_file=_REPO_ROOT / "data" / "dsh_profile_perf_agent" / "perf_agent_prompt.txt",
            biz_mcp_url="http://127.0.0.1:8012/mcp",
            biz_mcp_server_name="testlab_perf",
            skills_dirs=[_REPO_ROOT / ".claude" / "skills" / "perf"],
            memory_label="性能测试助手",
            memory_ws_root=Path(settings.perf_workspace_root).resolve(),
            enable_playwright_mcp=False,
        )

    if slug == "android_agent":
        return DshAgentAssets(
            agent_slug="android_agent",
            prompt_base_file=_REPO_ROOT / "data" / "dsh_profile_android_agent" / "android_agent_prompt.txt",
            biz_mcp_url="http://127.0.0.1:8014/mcp",
            biz_mcp_server_name="testlab_android",
            skills_dirs=[_REPO_ROOT / ".claude" / "skills" / "android"],
            memory_label="Android 测试助手",
            memory_ws_root=Path(settings.android_workspace_root).resolve(),
            enable_playwright_mcp=False,
        )

    if slug == "testcase_generator_agent":
        return DshAgentAssets(
            agent_slug="testcase_generator_agent",
            prompt_base_file=_REPO_ROOT / "data" / "dsh_profile_testcase_agent" / "testcase_agent_prompt.txt",
            biz_mcp_url="http://127.0.0.1:8015/mcp",
            biz_mcp_server_name="testlab_testcase",
            skills_dirs=[_REPO_ROOT / ".claude" / "skills" / "testcase"],
            memory_label="测试用例生成助手",
            memory_ws_root=Path(settings.testcase_workspace_root).resolve(),
            enable_playwright_mcp=False,
        )

    if slug == "security_agent":
        return DshAgentAssets(
            agent_slug="security_agent",
            prompt_base_file=_REPO_ROOT / "data" / "dsh_profile_security_agent" / "security_agent_prompt.txt",
            biz_mcp_url="http://127.0.0.1:8013/mcp",
            biz_mcp_server_name="testlab_security",
            skills_dirs=[_REPO_ROOT / ".claude" / "skills" / "security"],
            memory_label="渗透测试助手",
            memory_ws_root=Path(settings.security_workspace_root).resolve(),
            enable_playwright_mcp=False,
        )

    if slug == "scheduler_agent":
        return DshAgentAssets(
            agent_slug="scheduler_agent",
            prompt_base_file=_REPO_ROOT / "data" / "dsh_profile_scheduler_agent" / "scheduler_agent_prompt.txt",
            biz_mcp_url="http://127.0.0.1:8016/mcp",
            biz_mcp_server_name="testlab_scheduler",
            skills_dirs=[_REPO_ROOT / ".claude" / "skills" / "scheduler"],
            memory_label="定时测试助手",
            memory_ws_root=Path(settings.scheduler_workspace_root).resolve(),
            enable_playwright_mcp=False,
        )

    if slug == "infra_agent":
        # infra 的 agent.py 用硬编码 Path("backend/workspace/infra") 而非 settings,
        # 这里用 _REPO_ROOT 拼绝对路径,效果与 langgraph 模式完全一致
        # 原 agent.py 将 perf_skills_root 挂到 infra 的 /skills/infra/；
        # 不能因注释误判为没有技能而静默裁掉。
        return DshAgentAssets(
            agent_slug="infra_agent",
            prompt_base_file=_REPO_ROOT / "data" / "dsh_profile_infra_agent" / "infra_agent_prompt.txt",
            biz_mcp_url="http://127.0.0.1:8017/mcp",
            biz_mcp_server_name="testlab_infra",
            skills_dirs=[_REPO_ROOT / ".claude" / "skills" / "perf"],
            memory_label="工具库助手",
            memory_ws_root=(_REPO_ROOT / "backend" / "workspace" / "infra").resolve(),
            enable_playwright_mcp=False,
        )

    if slug == "chat_agent":
        # chat 是纯对话 agent:无本地 tools(biz_mcp_url=None),无 .claude/skills,
        # 无 memory_ws_root(langgraph 模式未配 memory_sources)
            # RAG 与其他 MCP 均按原注册表动态解析，不走旧 HTTP 副本。
        return DshAgentAssets(
            agent_slug="chat_agent",
            prompt_base_file=_REPO_ROOT / "data" / "dsh_profile_chat_agent" / "chat_agent_prompt.txt",
            biz_mcp_url=None,  # 无本地工具,跳过 biz MCP 挂载
            biz_mcp_server_name="testlab_chat",
            skills_dirs=[],
            memory_label="资深测试顾问",
            memory_ws_root=None,  # chat 不开跨会话记忆
            extra_mcp_servers=[],
            enable_playwright_mcp=False,
        )

    raise ValueError(f"no DshAgentAssets registered for slug: {slug!r}")


def get_assets(slug: str) -> DshAgentAssets:
    """原提示词在第一次生成配置时直接 import，而不是读取过期静态副本。"""
    if slug not in _ASSETS_REGISTRY:
        if slug not in _ORIGINAL_MODULES:
            raise ValueError(f"no DshAgentAssets registered for slug: {slug!r}")
        assets = _build_assets_for(slug)
        _ASSETS_REGISTRY[slug] = replace(
            assets,
            prompt_base_file=None,
            prompt_loader=_load_original_prompt(slug),
            inherit_mcp_bindings=True,
            enable_playwright_mcp=False,
            enable_tool_guards=True,
            shared_cli_apps=True,
        )
    return _ASSETS_REGISTRY[slug]


def _scoped_prompt_loader(assets: DshAgentAssets, context: dict[str, object], enable_rag: bool):
    """不改变缓存的原资产；仅给本次 run 附加原生 chat 的固定技能全文。"""
    if assets.agent_slug != "chat_agent":
        return assets.prompt_loader
    from deeptutor.testlab_backend.agents.chat.agent import _chat_skills_section

    section = _chat_skills_section()
    if not section.strip():
        return assets.prompt_loader
    original = assets.prompt_loader
    return lambda: original() + "\n\n" + section


def _rag_explicitly_disabled(value: object) -> bool:
    """Normalize the boolean context before it is serialized for MCP child processes."""
    if isinstance(value, bool):
        return not value
    if isinstance(value, (int, float)):
        return value == 0
    return str(value or "").strip().lower() in ("0", "false", "no")


def _scoped_rag_context(slug: str, context: dict[str, object], enabled: bool):
    """Only inherit RAG for agents whose native stack includes RAGMiddleware."""
    if slug not in ("api_agent", "chat_agent", "testcase_generator_agent") or not enabled:
        return False, context
    if _rag_explicitly_disabled(context.get("enable_rag")):
        return False, context
    kb_name = str(context.get("kb_name") or "").strip()
    if kb_name and kb_name != "kb_default":
        return True, context
    from deeptutor.testlab_backend.agents.tools.mcp_plugins import _default_kb_name

    selected = _default_kb_name() or ""
    return bool(selected), {**context, "kb_name": selected}


def _load_original_prompt(slug: str):
    def load() -> str:
        from importlib import import_module

        module = import_module(
            f"deeptutor.testlab_backend.agents.{_ORIGINAL_MODULES[slug]}.agent"
        )
        return module.SYSTEM_PROMPT

    return load


def _run_context(config: Optional[RunnableConfig]) -> tuple[dict[str, object], dict[str, str]]:
    cfg = dict(config or {})
    merged = dict(cfg.get("configurable") or {})
    merged.update(_config_metadata(config))
    context = {
        key: str(merged.get(key) or "")
        for key in ("project_identifier", "folder_id", "project_id", "kb_name", "web_execution_mode",
                    "browser_auth_dataset", "browser_auth_row", "sub_function_id")
    }
    context["enable_rag"] = not _rag_explicitly_disabled(merged.get("enable_rag"))
    context["user_id"] = str(merged.get("user_id") or merged.get("current_user_id") or "")
    override = {
        key: str(merged[key]).strip()
        for key in ("llm_model", "llm_api_base", "llm_api_key") if merged.get(key)
    }
    return context, override if len(override) == 3 else {}


# ===================================================================== helpers

def _extract_latest_user_text(state: MessagesState) -> str:
    msgs = state.get("messages") or []
    for m in reversed(msgs):
        if isinstance(m, HumanMessage):
            if isinstance(m.content, str):
                return m.content
            if isinstance(m.content, list):
                parts: list[str] = []
                for p in m.content:
                    if isinstance(p, dict) and p.get("type") == "text":
                        parts.append(str(p.get("text") or ""))
                    elif isinstance(p, str):
                        parts.append(p)
                return "\n".join(parts)
    return ""


def _extract_thread_id(state: MessagesState, config: Optional[RunnableConfig]) -> str:
    if config is not None:
        try:
            cfg_dict = dict(config) if not isinstance(config, dict) else config
        except Exception:
            cfg_dict = {}
        cfg = cfg_dict.get("configurable") or {}
        if isinstance(cfg, dict):
            tid = cfg.get("thread_id") or cfg.get("checkpoint_id")
            if tid:
                return str(tid)
        md = cfg_dict.get("metadata") or {}
        if isinstance(md, dict):
            tid = md.get("thread_id")
            if tid:
                return str(tid)
    if isinstance(state, dict):
        md = state.get("metadata") or {}
        if isinstance(md, dict) and md.get("thread_id"):
            return str(md["thread_id"])
    return "no-thread-id"


def _config_metadata(config: Optional[RunnableConfig]) -> dict:
    if config is None:
        return {}
    try:
        cfg_dict = dict(config) if not isinstance(config, dict) else config
    except Exception:
        return {}
    md = cfg_dict.get("metadata") or {}
    return dict(md) if isinstance(md, dict) else {}


# ===================================================================== node factory


def _make_runner_node(slug: str):
    """为指定 slug 返回一个 dsh_runner node 函数(闭包持有 slug)."""
    async def _dsh_runner_node(state: MessagesState, config: RunnableConfig) -> dict:
        thread_id = _extract_thread_id(state, config)
        user_text = _extract_latest_user_text(state)
        if not user_text:
            return {"messages": [AIMessage(content="(空输入,dsh 未执行)")]}

        context, model_override = _run_context(config)
        project_id = context["project_identifier"]
        user_id = context["user_id"]
        session_id = _get_session_id(slug, thread_id)
        prepared = None
        runtime_dir = _runtime_dir(thread_id)
        if slug == "web_agent" and context.get("web_execution_mode") == "headful":
            if not context.get("project_identifier"):
                raise ValueError("可见 Web 测试缺少 project_identifier，拒绝读取其他项目的数据")
            try:
                from deeptutor.testlab_backend.agents.web_mcp.browser_auth import apply_browser_auth_context
                from deeptutor.testlab_backend.agents.web_mcp.shared_browser import browser_allocation
                context.update(await apply_browser_auth_context(context, required=False), **browser_allocation())
                assets, enable_rag = await resolve_bound_mcp_assets(
                    get_assets(slug), runtime_context=context,
                )
                assets = replace(
                    assets, prompt_loader=_scoped_prompt_loader(assets, context, enable_rag),
                )
                enable_rag, context = _scoped_rag_context(slug, context, enable_rag)
                assets = await scope_memory_workspace(assets, context)
                prepared = await prepare_runtime_config(assets, enable_rag, context, thread_id)
                patch = await render_patch_yml_for_assets(
                    assets, thread_id=thread_id, project_id=project_id, user_id=user_id,
                    runtime_context=context, model_override=model_override, enable_rag=enable_rag,
                    prepared=prepared,
                )
            except BaseException:
                cleanup_browser_secret_files(runtime_dir, prepared)
                raise
        else:
            try:
                assets, enable_rag = await resolve_bound_mcp_assets(
                    get_assets(slug), runtime_context=context if slug == "web_agent" else None,
                )
                assets = replace(
                    assets, prompt_loader=_scoped_prompt_loader(assets, context, enable_rag),
                )
                enable_rag, context = _scoped_rag_context(slug, context, enable_rag)
                assets = await scope_memory_workspace(assets, context)
                prepared = await prepare_runtime_config(assets, enable_rag, context, thread_id)
                patch = await render_patch_yml_for_assets(
                    assets, thread_id=thread_id, project_id=project_id, user_id=user_id,
                    runtime_context=context, model_override=model_override, enable_rag=enable_rag,
                    prepared=prepared,
                )
            except BaseException:
                cleanup_browser_secret_files(runtime_dir, prepared)
                raise
        runtime_dir = _runtime_dir(thread_id)
        try:
            cfg = DshConfig(
                dsh_patch=patch, cwd=runtime_dir, preload_script=runtime_dir / "mcp-env.cjs",
                dsh_home=dsh_session_home(slug),
            )
            executor = DshWebAgentExecutor(cfg)
            executor.protect_browser_secrets(prepared.__dict__.get(_BROWSER_SECRET_VALUES, ()))
            extra_env = await build_runtime_env_for_assets(
                assets, thread_id, project_id, user_id, runtime_context=context,
                model_override=model_override, enable_rag=enable_rag, prepared=prepared,
            )
        except BaseException:
            cleanup_browser_secret_files(runtime_dir, prepared)
            raise

        texts: list[str] = []
        thinkings: list[str] = []
        tool_calls: list[tuple[str, dict]] = []
        final_text = ""
        error_msg: Optional[str] = None

        logger.info(
            "[dsh-driver:%s] thread=%s session=%s project=%s user=%s task=%s...",
            slug, thread_id, session_id, project_id, user_id, user_text[:80],
        )

        # 逐步 stream:dsh 每个 event 都通过 StreamWriter 推到 langgraph
        # custom channel。前端/驱动若声明 stream_mode 含 "custom"(或 "events"
        # 也会附带 channels) 就能在 chat 框实时看到工具调用/步骤进度。
        # writer() 拿到的 obj 必须 JSON-serializable。
        try:
            writer = get_stream_writer()
        except Exception:
            writer = None  # some context has no runtime stream_writer (e.g. unit tests)

        def _emit(kind: str, payload: dict) -> None:
            if writer is None:
                return
            try:
                writer({
                    "channel": "dsh_progress",
                    "kind": kind,
                    "agent_slug": slug,
                    "thread_id": thread_id,
                    **payload,
                })
            except Exception:
                # 永远不要因 stream 形态问题 break 主流程
                logger.debug("[dsh-driver:%s] stream_writer.emit failed", slug, exc_info=True)

        _emit("turn_start", {"session_id": session_id, "user_text_preview": user_text[:120]})

        from deeptutor.testlab_backend.agents.web_mcp.shared_browser import shared_browser_lock
        try:
            async with shared_browser_lock(context):
                async for ev in executor.stream_chat(user_text, session_id=session_id, extra_env=extra_env):
                    if ev.session_id:
                        _save_session_id(slug, thread_id, ev.session_id)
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
                        _emit("final", {"text": ev.text})
                    elif ev.type == "diagnostic":
                        _emit("diagnostic", {"text": ev.text or ""})
                    elif ev.type == "error":
                        error_msg = ev.error or "unknown"
                        _emit("error", {"error": error_msg})
        finally:
            # stream_chat 已回收本次 MCP 子进程；只删除当前代次的私有文件。
            cleanup_browser_secret_files(runtime_dir, prepared)

        _emit("turn_end", {
            "session_id": _get_session_id(slug, thread_id),
            "text_segments": len(texts),
            "tool_calls": len(tool_calls),
            "error": error_msg,
        })

        logger.info(
            "[dsh-driver:%s] thread=%s done: session=%s->%s text=%d think=%d tool=%d err=%s",
            slug, thread_id, session_id, _get_session_id(slug, thread_id),
            len(texts), len(thinkings), len(tool_calls), error_msg,
        )

        body = final_text or "\n".join(texts) or "(dsh 未产生文本输出)"
        if error_msg and not final_text:
            body = f"dsh 执行错误: {error_msg}\n\n" + body

        meta = {
            "dsh_session_id": _get_session_id(slug, thread_id),
            "dsh_tool_call_count": len(tool_calls),
            "dsh_tool_calls": [
                {"name": name, "callId": raw.get("callId")}
                for name, raw in tool_calls
            ],
            "dsh_thinking_segments": len(thinkings),
            "dsh_error": error_msg,
            "agent_slug": slug,
        }

        return {
            "messages": [
                AIMessage(content=body, additional_kwargs={"dsh_meta": meta}),
            ]
        }

    return _dsh_runner_node


def _build_pregel(slug: str) -> Pregel:
    builder: StateGraph = StateGraph(MessagesState)
    builder.add_node("dsh_runner", _make_runner_node(slug))
    builder.add_edge(START, "dsh_runner")
    builder.add_edge("dsh_runner", END)
    return builder.compile()


# ===================================================================== 公共工厂

def make_dsh_agent_for(slug: str):
    """生成一个 asynccontextmanager graph 工厂,对齐 make_agent 的 Pregel 接口.

    用法:
      agent = make_dsh_agent_for("api_agent")  # 在 api/agent.py 尾部按 env switch
    """

    @asynccontextmanager
    async def _make() -> AsyncIterator[Pregel]:
        pregel = _build_pregel(slug)
        logger.info("[dsh-driver:%s] %s in dsh runtime mode", slug, slug)
        try:
            yield pregel
        finally:
            _thread_to_session_by_slug.get(slug, {}).clear()
            logger.info("[dsh-driver:%s] factory shutdown", slug)

    return _make
