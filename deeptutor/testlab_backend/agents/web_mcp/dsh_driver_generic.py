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

import asyncio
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
    begin_dsh_capture,
    dsh_session_home,
    finish_dsh_capture,
    load_dsh_session,
    save_dsh_session,
    skill_manifest_sha256,
)
from deeptutor.testlab_backend.agents.web_mcp.llm_override import (
    resolve_model_selection_override,
)
from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import (
    DshAgentAssets,
    DshRunControl,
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


def dsh_session_cwd(thread_id: str, agent_slug: str = "web_agent") -> Path:
    """Stable cwd for new sessions; every turn still owns its execution files."""
    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import dsh_session_cwd as session_cwd
    return session_cwd(_runtime_dir(thread_id), agent_slug)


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
    session_id = load_dsh_session(_runtime_dir(thread_id), slug).session_id
    if session_id:
        _thread_to_session_by_slug.setdefault(slug, {})[thread_id] = session_id
    return session_id


def _session_cwd(slug: str, thread_id: str) -> Path:
    return load_dsh_session(_runtime_dir(thread_id), slug).cwd


def _save_session_id(slug: str, thread_id: str, session_id: str, cwd: Optional[Path] = None) -> None:
    state = save_dsh_session(_runtime_dir(thread_id), slug, session_id, cwd)
    _thread_to_session_by_slug.setdefault(slug, {})[thread_id] = state.session_id

_ASSETS_REGISTRY: dict[str, DshAgentAssets] = {}
_ORIGINAL_MODULES = {
    "web_agent": "web_mcp", "api_agent": "api", "perf_agent": "perf",
    "perf_llm_agent": "perf_llm", "perf_business_agent": "perf_business",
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

    if slug == "perf_llm_agent":
        return DshAgentAssets(
            agent_slug="perf_llm_agent",
            prompt_base_file=_REPO_ROOT / "data" / "dsh_profile_perf_llm_agent" / "perf_llm_agent_prompt.txt",
            biz_mcp_url="http://127.0.0.1:8018/mcp",
            biz_mcp_server_name="testlab_perf_llm",
            skills_dirs=[_REPO_ROOT / ".claude" / "skills" / "perf_llm"],
            memory_label="大模型性能测试助手",
            memory_ws_root=Path(settings.perf_workspace_root).resolve().with_name("perftest_llm"),
            enable_playwright_mcp=False,
        )

    if slug == "perf_business_agent":
        return DshAgentAssets(
            agent_slug="perf_business_agent",
            prompt_base_file=_REPO_ROOT / "data" / "dsh_profile_perf_business_agent" / "perf_business_agent_prompt.txt",
            biz_mcp_url="http://127.0.0.1:8019/mcp",
            biz_mcp_server_name="testlab_perf_business",
            skills_dirs=[_REPO_ROOT / ".claude" / "skills" / "perf_business"],
            memory_label="常规业务性能测试助手",
            memory_ws_root=Path(settings.perf_workspace_root).resolve().with_name("perftest_business"),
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
            skills_dirs=[_REPO_ROOT / ".claude" / "skills" / "infra"],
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
            enable_tool_guards=(slug == "web_agent"),
            shared_cli_apps=True,
        )
    return _ASSETS_REGISTRY[slug]


def _scoped_prompt_loader(
    assets: DshAgentAssets,
    context: dict[str, object],
    enable_rag: bool,
    run_control: Optional[DshRunControl] = None,
):
    """不改变缓存的原资产；chat 只读取本次选定的技能来源。"""
    if assets.agent_slug != "chat_agent":
        return assets.prompt_loader
    from deeptutor.testlab_backend.agents.chat.profile import _chat_skills_section

    control = run_control or DshRunControl()
    if control.skill_variant != "live" and control.skills_snapshot_root is None:
        raise ValueError("chat 技能变体缺少可信快照，禁止回退 live 全局目录")
    snapshot_root = (
        Path(control.skills_snapshot_root) / "chat"
        if control.skills_snapshot_root is not None else None
    )
    # skill-evolver 后续由 Harness 按需加载，不能再随 chat 技能全文注入一次。
    section = _chat_skills_section(
        snapshot_root=snapshot_root, skip_names={"skill-evolver"},
    )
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
            f"deeptutor.testlab_backend.agents.{_ORIGINAL_MODULES[slug]}.profile"
        )
        return module.SYSTEM_PROMPT

    return load


def _run_context(
    config: Optional[RunnableConfig], slug: str = "",
) -> tuple[dict[str, object], dict[str, str]]:
    cfg = dict(config or {})
    merged = dict(cfg.get("configurable") or {})
    for key, value in _config_metadata(config).items():
        if value not in (None, "") or key not in merged:
            merged[key] = value
    from deeptutor.testlab_backend.agents.web_mcp.browser_execution import execution_config
    normalized = execution_config({"configurable": merged}) if slug == "web_agent" else merged
    context = {
        key: str(merged.get(key) or "")
        for key in ("project_identifier", "folder_id", "project_id", "kb_name", "web_execution_mode",
                    "browser_auth_dataset", "browser_auth_row", "sub_function_id")
    }
    domain_resource_keys = {
        "android_agent": ("scenario_id", "device_id", "app_package", "apk_path"),
        "perf_agent": ("scenario_id", "dataset_id", "llm_env_profile_id", "graph_id", "model_id"),
        "security_agent": ("pentest_id",),
        "infra_agent": ("infra_target_id", "target_id"),
        "scheduler_agent": ("schedule_id", "dataset_name", "device_id", "target_id", "target_module"),
    }.get(slug, ())
    for key in domain_resource_keys:
        if merged.get(key) is not None:
            context[key] = str(merged[key])
    if slug == "web_agent":
        context["web_execution_mode"] = str(normalized.get("web_execution_mode") or "")
    context["enable_rag"] = not _rag_explicitly_disabled(merged.get("enable_rag"))
    # LangGraph injects this identity server-side after authentication. Never
    # let a client-supplied user_id replace it in a resource-binding run.
    context["user_id"] = str(merged.get("langgraph_auth_user_id") or merged.get("user_id") or merged.get("current_user_id") or "")
    candidate = merged.get("api_execution_candidate")
    if isinstance(candidate, dict):
        context["api_execution_candidate"] = candidate
    # 对话里选中的模型只以 profile/model 两个 id 到达服务端；网关与密钥在这里解析，
    # 凭据永远不下发浏览器（llm_override 缺参时明确报错，不静默退回默认模型）。
    return context, resolve_model_selection_override(merged)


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


def _api_plugin_rows(control: DshRunControl, context: dict[str, object], execution_root: Path) -> list[dict]:
    """Materialize only a server-owned API grant, never a model-selected target."""
    binding_path = control.api_binding_file
    if binding_path is None:
        return []
    binding = json.loads(Path(binding_path).resolve().read_text(encoding="utf-8"))
    if not isinstance(binding, dict) or binding.get("protocol") != "testlab.api.runtime.v1":
        raise ValueError("API runtime binding has an invalid protocol")
    project = str(context.get("project_id") or context.get("project_identifier") or "")
    user = str(context.get("user_id") or "")
    if (project and binding.get("projectId") != project) or (user and binding.get("userId") != user):
        raise ValueError("API runtime binding ownership differs from the authorized run")
    # A generated audit location stays within this execution, never a selected
    # personal directory. The compiled package remains the runtime boundary.
    binding["auditFile"] = str(execution_root / "api-audit.jsonl")
    generated = execution_root / "api-runtime-binding.json"
    generated.write_text(json.dumps(binding, ensure_ascii=False, indent=2), encoding="utf-8")
    package = _REPO_ROOT / "deeptutor/testlab_backend/dsh_plugins/domains/api"
    entry = package / "lib/index.js"
    if not entry.is_file():
        raise RuntimeError("API native plugin has no compiled entry")
    preload = execution_root / "api-preload.cjs"
    from deeptutor.testlab_backend.provider.agent_contracts import (
        cli_manifest_for_dsh, install_dsh_domain_preload,
    )
    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import DSH_BIN_DEFAULT
    preload.write_text(install_dsh_domain_preload(
        preload, package, cli_manifest=cli_manifest_for_dsh(DSH_BIN_DEFAULT),
    ), encoding="utf-8")
    return [{"insert": [{
        "id": "testlab-domain-api", "name": entry.as_uri(),
        "config": {"configFile": generated.as_posix()},
    }]}]


def _android_plugin_rows(control: DshRunControl, context: dict[str, object], execution_root: Path) -> list[dict]:
    """Create a server-owned device binding with no shell/model override path."""
    if control.app_binding_file is None:
        return []
    binding = json.loads(Path(control.app_binding_file).resolve().read_text(encoding="utf-8"))
    if not isinstance(binding, dict) or binding.get("protocol") != "testlab.android.runtime.v1":
        raise ValueError("Android runtime binding has an invalid protocol")
    projects = {str(context.get(key) or "") for key in ("project_id", "project_identifier")} - {""}
    user = str(context.get("user_id") or "")
    if (projects and binding.get("projectId") not in projects) or (user and binding.get("userId") != user):
        raise ValueError("Android runtime binding ownership differs from the authorized run")
    binding["auditFile"] = str(execution_root / "android-audit.jsonl")
    generated = execution_root / "android-runtime-binding.json"
    generated.write_text(json.dumps(binding, ensure_ascii=False, indent=2), encoding="utf-8")
    package = _REPO_ROOT / "deeptutor/testlab_backend/dsh_plugins/domains/android"
    entry = package / "lib/index.js"
    if not entry.is_file():
        raise RuntimeError("Android native plugin has no compiled entry")
    preload = execution_root / "android-preload.cjs"
    from deeptutor.testlab_backend.provider.agent_contracts import (
        cli_manifest_for_dsh, install_dsh_domain_preload,
    )
    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import DSH_BIN_DEFAULT
    preload.write_text(install_dsh_domain_preload(
        preload, package, cli_manifest=cli_manifest_for_dsh(DSH_BIN_DEFAULT),
    ), encoding="utf-8")
    return [{"insert": [{
        "id": "testlab-domain-android", "name": entry.as_uri(),
        "config": {"configFile": generated.as_posix()},
    }]}]


def _infra_plugin_rows(control: DshRunControl, context: dict[str, object], execution_root: Path) -> list[dict]:
    """Materialize an explicit trusted infra-target grant, defaulting off."""
    if control.infra_binding_file is None:
        return []
    binding = json.loads(Path(control.infra_binding_file).resolve().read_text(encoding="utf-8"))
    if not isinstance(binding, dict) or binding.get("protocol") != "testlab.infra.runtime.v1":
        raise ValueError("infra runtime binding has an invalid protocol")
    projects = {str(context.get(key) or "") for key in ("project_id", "project_identifier")} - {""}
    user = str(context.get("user_id") or "")
    if (projects and binding.get("projectId") not in projects) or (user and binding.get("userId") != user):
        raise ValueError("infra runtime binding ownership differs from the authorized run")
    generated = execution_root / "infra-runtime-binding.json"
    generated.write_text(json.dumps(binding, ensure_ascii=False, indent=2), encoding="utf-8")
    package = _REPO_ROOT / "deeptutor/testlab_backend/dsh_plugins/domains/infra"
    entry = package / "lib/index.js"
    if not entry.is_file():
        raise RuntimeError("infra native plugin has no compiled entry")
    preload = execution_root / "infra-preload.cjs"
    from deeptutor.testlab_backend.provider.agent_contracts import cli_manifest_for_dsh, install_dsh_domain_preload
    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import DSH_BIN_DEFAULT
    preload.write_text(install_dsh_domain_preload(
        preload, package, cli_manifest=cli_manifest_for_dsh(DSH_BIN_DEFAULT),
    ), encoding="utf-8")
    return [{"insert": [{"id": "testlab-domain-infra", "name": entry.as_uri(), "config": {"configFile": generated.as_posix()}}]}]


def _perf_plugin_rows(control: DshRunControl, context: dict[str, object], execution_root: Path) -> list[dict]:
    """Bind the existing bounded plan without moving its output or credentials."""
    if control.perf_binding_file is None:
        return []
    binding = json.loads(Path(control.perf_binding_file).resolve().read_text(encoding="utf-8"))
    if not isinstance(binding, dict) or binding.get("protocol") != "testlab.perf.runtime.v1":
        raise ValueError("perf runtime binding has an invalid protocol")
    project = str(context.get("project_id") or context.get("project_identifier") or "")
    user = str(context.get("user_id") or "")
    if (project and binding.get("projectId") != project) or (user and binding.get("userId") != user):
        raise ValueError("perf runtime binding ownership differs from the authorized run")
    binding["outputRoot"] = str(execution_root / "perf-plan")
    generated = execution_root / "perf-runtime-binding.json"
    generated.write_text(json.dumps(binding, ensure_ascii=False, indent=2), encoding="utf-8")
    package = _REPO_ROOT / "deeptutor/testlab_backend/dsh_plugins/domains/perf"
    entry = package / "lib/index.js"
    if not entry.is_file():
        raise RuntimeError("perf native plugin has no compiled entry")
    preload = execution_root / "perf-preload.cjs"
    from deeptutor.testlab_backend.provider.agent_contracts import cli_manifest_for_dsh, install_dsh_domain_preload
    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import DSH_BIN_DEFAULT
    preload.write_text(install_dsh_domain_preload(
        preload, package, cli_manifest=cli_manifest_for_dsh(DSH_BIN_DEFAULT),
    ), encoding="utf-8")
    return [{"insert": [{"id": "testlab-domain-perf", "name": entry.as_uri(), "config": {"configFile": generated.as_posix()}}]}]


def _scheduler_plugin_rows(control: DshRunControl, context: dict[str, object], execution_root: Path) -> list[dict]:
    """Bind one server-authorized scheduled task; never infer execution from its trigger receipt."""
    if control.scheduler_binding_file is None:
        return []
    binding = json.loads(Path(control.scheduler_binding_file).resolve().read_text(encoding="utf-8"))
    if not isinstance(binding, dict) or binding.get("protocol") != "testlab.scheduler.runtime.v1":
        raise ValueError("scheduler runtime binding has an invalid protocol")
    projects = {str(context.get(key) or "") for key in ("project_id", "project_identifier")} - {""}
    user = str(context.get("user_id") or "")
    if (projects and binding.get("projectId") not in projects) or (user and binding.get("userId") != user):
        raise ValueError("scheduler runtime binding ownership differs from the authorized run")
    generated = execution_root / "scheduler-runtime-binding.json"
    generated.write_text(json.dumps(binding, ensure_ascii=False, indent=2), encoding="utf-8")
    package = _REPO_ROOT / "deeptutor/testlab_backend/dsh_plugins/domains/scheduler"
    entry = package / "lib/index.js"
    if not entry.is_file():
        raise RuntimeError("scheduler native plugin has no compiled entry")
    preload = execution_root / "scheduler-preload.cjs"
    from deeptutor.testlab_backend.provider.agent_contracts import cli_manifest_for_dsh, install_dsh_domain_preload
    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import DSH_BIN_DEFAULT
    preload.write_text(install_dsh_domain_preload(
        preload, package, cli_manifest=cli_manifest_for_dsh(DSH_BIN_DEFAULT),
    ), encoding="utf-8")
    return [{"insert": [{"id": "testlab-domain-scheduler", "name": entry.as_uri(), "config": {"configFile": generated.as_posix()}}]}]


# ===================================================================== node factory


def _make_runner_node(
    slug: str, run_control: Optional[DshRunControl] = None,
):
    """为指定 slug 返回一个 dsh_runner node 函数(闭包持有 slug)."""
    control = run_control or DshRunControl()
    if not isinstance(control, DshRunControl):
        raise TypeError("dsh run_control 必须由可信后端构造")

    async def _dsh_runner_node(state: MessagesState, config: RunnableConfig) -> dict:
        thread_id = _extract_thread_id(state, config)
        user_text = _extract_latest_user_text(state)
        if not user_text:
            return {"messages": [AIMessage(content="(空输入,dsh 未执行)")]}

        context, model_override = _run_context(config, slug)
        project_id = context["project_identifier"]
        user_id = context["user_id"]
        session_id = _get_session_id(slug, thread_id)
        prepared = None
        runtime_dir = _runtime_dir(thread_id)
        if slug == "web_agent" and context.get("web_execution_mode") == "headful":
            if not context.get("project_identifier"):
                raise ValueError("可见 Web 测试缺少 project_identifier，拒绝读取其他项目的数据")
            try:
                # Keep the scene's trusted data binding in the actual DSH run.
                # Public pages with no scene/auth declaration still read no datasets.
                context = await apply_browser_auth_context(context, required=False)
                # Let the actual tool proxy own browser and credential discovery.
                assets, enable_rag = await resolve_bound_mcp_assets(
                    get_assets(slug), runtime_context=context, run_control=control,
                )
                assets = replace(
                    assets, prompt_loader=_scoped_prompt_loader(assets, context, enable_rag, control),
                )
                enable_rag, context = _scoped_rag_context(slug, context, enable_rag)
                assets = await scope_memory_workspace(assets, context)
                if control.workspace_root is not None:
                    assets = replace(
                        assets, memory_ws_root=control.workspace_root,
                        workspace_ws_root=control.workspace_root,
                    )
                prepared = await prepare_runtime_config(assets, enable_rag, context, thread_id, run_control=control)
                if slug == "api_agent" and control.api_binding_file is not None:
                    assets = replace(assets, extra_patch_rows=[
                        *assets.extra_patch_rows, *_api_plugin_rows(control, context, prepared.execution_root),
                    ])
                if slug == "android_agent" and control.app_binding_file is not None:
                    assets = replace(assets, extra_patch_rows=[
                        *assets.extra_patch_rows, *_android_plugin_rows(control, context, prepared.execution_root),
                    ])
                if slug == "infra_agent" and control.infra_binding_file is not None:
                    assets = replace(assets, extra_patch_rows=[
                        *assets.extra_patch_rows, *_infra_plugin_rows(control, context, prepared.execution_root),
                    ])
                if slug in ("perf_agent", "perf_llm_agent") and control.perf_binding_file is not None:
                    assets = replace(assets, extra_patch_rows=[
                        *assets.extra_patch_rows, *_perf_plugin_rows(control, context, prepared.execution_root),
                    ])
                if slug == "scheduler_agent" and control.scheduler_binding_file is not None:
                    assets = replace(assets, extra_patch_rows=[
                        *assets.extra_patch_rows, *_scheduler_plugin_rows(control, context, prepared.execution_root),
                    ])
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
                    run_control=control,
                )
                assets = replace(
                    assets, prompt_loader=_scoped_prompt_loader(assets, context, enable_rag, control),
                )
                enable_rag, context = _scoped_rag_context(slug, context, enable_rag)
                assets = await scope_memory_workspace(assets, context)
                if control.workspace_root is not None:
                    assets = replace(
                        assets, memory_ws_root=control.workspace_root,
                        workspace_ws_root=control.workspace_root,
                    )
                prepared = await prepare_runtime_config(assets, enable_rag, context, thread_id, run_control=control)
                if slug == "api_agent" and control.api_binding_file is not None:
                    assets = replace(assets, extra_patch_rows=[
                        *assets.extra_patch_rows, *_api_plugin_rows(control, context, prepared.execution_root),
                    ])
                if slug == "android_agent" and control.app_binding_file is not None:
                    assets = replace(assets, extra_patch_rows=[
                        *assets.extra_patch_rows, *_android_plugin_rows(control, context, prepared.execution_root),
                    ])
                if slug == "infra_agent" and control.infra_binding_file is not None:
                    assets = replace(assets, extra_patch_rows=[
                        *assets.extra_patch_rows, *_infra_plugin_rows(control, context, prepared.execution_root),
                    ])
                if slug in ("perf_agent", "perf_llm_agent") and control.perf_binding_file is not None:
                    assets = replace(assets, extra_patch_rows=[
                        *assets.extra_patch_rows, *_perf_plugin_rows(control, context, prepared.execution_root),
                    ])
                if slug == "scheduler_agent" and control.scheduler_binding_file is not None:
                    assets = replace(assets, extra_patch_rows=[
                        *assets.extra_patch_rows, *_scheduler_plugin_rows(control, context, prepared.execution_root),
                    ])
                patch = await render_patch_yml_for_assets(
                    assets, thread_id=thread_id, project_id=project_id, user_id=user_id,
                    runtime_context=context, model_override=model_override, enable_rag=enable_rag,
                    prepared=prepared,
                )
            except BaseException:
                cleanup_browser_secret_files(runtime_dir, prepared)
                raise
        if slug == "api_agent" and control.api_binding_file is None and context.get("api_execution_candidate") is not None:
            from deeptutor.testlab_backend.agents.api.dsh_binding import prepare_api_scenario_binding
            from deeptutor.testlab_backend.config.database import async_session_factory
            api_binding = await prepare_api_scenario_binding(
                context, existing_session_id=session_id,
                execution_root=prepared.execution_root, session_factory=async_session_factory,
            )
            if api_binding is not None:
                session_id = api_binding.session_id
                context = api_binding.context
                api_control = replace(control, api_binding_file=api_binding.binding_file)
                assets = replace(assets, extra_patch_rows=[
                    *assets.extra_patch_rows, *_api_plugin_rows(api_control, context, prepared.execution_root),
                ])
                patch = await render_patch_yml_for_assets(
                    assets, thread_id=thread_id, project_id=project_id, user_id=user_id,
                    runtime_context=context, model_override=model_override, enable_rag=enable_rag,
                    prepared=prepared,
                )
                if api_binding.new_session:
                    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import _load_dsh_rows, _session_id
                    from deeptutor.testlab_backend.provider.host_integration import _AuthorizationDumper, _create_only_rows
                    _session_id(session_id)
                    api_rows = _load_dsh_rows(patch)
                    domain_row = next(
                        row.get("insert", [])[0] for row in api_rows
                        if row.get("insert", [{}])[0].get("id") == "testlab-domain-api"
                    )
                    creation_patch = prepared.execution_root / "cordis.create-api-session.yml"
                    creation_patch.write_text(yaml.dump(_create_only_rows(
                        api_rows, plugin=domain_row, cwd=_session_cwd(slug, thread_id),
                    ), Dumper=_AuthorizationDumper, sort_keys=False, allow_unicode=True), encoding="utf-8")
                    creator = DshWebAgentExecutor(DshConfig(
                        dsh_home=api_control.session_home or dsh_session_home(slug),
                        dsh_patch=creation_patch, cwd=_session_cwd(slug, thread_id),
                        preload_script=prepared.execution_root / "api-preload.cjs",
                    ))
                    created_id, created_cwd = await creator.prepare_new_session(session_id=session_id)
                    if created_id != session_id or created_cwd != _session_cwd(slug, thread_id).resolve():
                        raise RuntimeError("DSH did not adopt the authorized API Session identity")
                    _save_session_id(slug, thread_id, session_id, created_cwd)
        if slug == "android_agent" and control.app_binding_file is None and context.get("scenario_id"):
            from deeptutor.testlab_backend.agents.android.dsh_binding import prepare_android_scenario_binding
            from deeptutor.testlab_backend.config.database import async_session_factory
            android_binding = await prepare_android_scenario_binding(
                context, existing_session_id=session_id,
                execution_root=prepared.execution_root, session_factory=async_session_factory,
            )
            if android_binding is not None:
                session_id = android_binding.session_id
                context = android_binding.context
                assets = replace(assets, extra_patch_rows=[
                    *assets.extra_patch_rows,
                    *_android_plugin_rows(replace(control, app_binding_file=android_binding.binding_file), context, prepared.execution_root),
                ])
                patch = await render_patch_yml_for_assets(
                    assets, thread_id=thread_id, project_id=project_id, user_id=user_id,
                    runtime_context=context, model_override=model_override, enable_rag=enable_rag,
                    prepared=prepared,
                )
        if slug == "infra_agent" and control.infra_binding_file is None and context.get("infra_target_id"):
            from deeptutor.testlab_backend.agents.infra.dsh_binding import prepare_infra_sql_binding
            from deeptutor.testlab_backend.config.database import async_session_factory
            infra_binding = await prepare_infra_sql_binding(
                context, existing_session_id=session_id,
                execution_root=prepared.execution_root, session_factory=async_session_factory,
            )
            if infra_binding is not None:
                session_id = infra_binding.session_id
                context = infra_binding.context
                assets = replace(assets, extra_patch_rows=[
                    *assets.extra_patch_rows,
                    *_infra_plugin_rows(replace(control, infra_binding_file=infra_binding.binding_file), context, prepared.execution_root),
                ])
                patch = await render_patch_yml_for_assets(
                    assets, thread_id=thread_id, project_id=project_id, user_id=user_id,
                    runtime_context=context, model_override=model_override, enable_rag=enable_rag,
                    prepared=prepared,
                )
        if slug == "scheduler_agent" and control.scheduler_binding_file is None and context.get("schedule_id"):
            from deeptutor.testlab_backend.agents.scheduler.dsh_binding import prepare_scheduler_task_binding
            from deeptutor.testlab_backend.config.database import async_session_factory
            scheduler_binding = await prepare_scheduler_task_binding(
                context, existing_session_id=session_id,
                execution_root=prepared.execution_root, session_factory=async_session_factory,
            )
            if scheduler_binding is not None:
                session_id = scheduler_binding.session_id
                context = scheduler_binding.context
                assets = replace(assets, extra_patch_rows=[
                    *assets.extra_patch_rows,
                    *_scheduler_plugin_rows(replace(control, scheduler_binding_file=scheduler_binding.binding_file), context, prepared.execution_root),
                ])
                patch = await render_patch_yml_for_assets(
                    assets, thread_id=thread_id, project_id=project_id, user_id=user_id,
                    runtime_context=context, model_override=model_override, enable_rag=enable_rag,
                    prepared=prepared,
                )
        runtime_dir = _runtime_dir(thread_id)
        testcase_host = None
        from deeptutor.testlab_backend.provider.host_integration import (
            TestcaseHostSettings, install_web_guard_preload,
        )
        # One trusted Node executable drives both preload resolution and the
        # child process, regardless of whether Testcase composition is enabled.
        host_settings = TestcaseHostSettings.from_environment()
        try:
            if slug == "testcase_generator_agent":
                from deeptutor.testlab_backend.config.database import async_session_factory
                from deeptutor.testlab_backend.provider.host_integration import (
                    prepare_testcase_host_run, revoke_testcase_host_run,
                    install_testcase_preload, _revoke_after_failure,
                )
                testcase_host = await prepare_testcase_host_run(
                    assets, prepared, session_id is None, context,
                    control.session_home or dsh_session_home(slug),
                    host_settings, thread_id=thread_id,
                    existing_session=session_id, session_factory=async_session_factory,
                )
                if testcase_host is not None:
                    assets = testcase_host.assets
                    session_id = testcase_host.session_id
                    _save_session_id(slug, thread_id, session_id, _session_cwd(slug, thread_id))
                    patch = await render_patch_yml_for_assets(
                        assets, thread_id=thread_id, project_id=project_id,
                        user_id=user_id, runtime_context=context,
                        model_override=model_override, enable_rag=enable_rag, prepared=prepared,
                    )
            execution_dir = prepared.execution_root or patch.parent
            if patch.parent != execution_dir:
                raise RuntimeError("dsh patch 与 execution 工作区必须属于同一运行目录")
            if assets.enable_tool_guards and testcase_host is None:
                install_web_guard_preload(
                    execution_dir / "mcp-env.cjs", node_bin=host_settings.node_bin,
                )
            if testcase_host is not None:
                install_testcase_preload(
                    execution_dir / "mcp-env.cjs", host_settings.package_path,
                    node_bin=host_settings.node_bin,
                    enable_web_guard=assets.enable_tool_guards,
                )
            cfg = DshConfig(
                dsh_patch=patch, cwd=_session_cwd(slug, thread_id), preload_script=execution_dir / "mcp-env.cjs",
                dsh_home=control.session_home or dsh_session_home(slug),
                node_bin=host_settings.node_bin,
            )
            executor = DshWebAgentExecutor(cfg)
            executor.protect_browser_secrets(prepared.__dict__.get(_BROWSER_SECRET_VALUES, ()))
            extra_env = await build_runtime_env_for_assets(
                assets, thread_id, project_id, user_id, runtime_context=context,
                model_override=model_override, enable_rag=enable_rag, prepared=prepared,
            )
            if testcase_host is not None:
                extra_env.update(testcase_host.environment)
            # Capture initialization is also inside the grant ownership boundary;
            # the stream finally below cannot clean a capture that never began.
            capture = await begin_dsh_capture(
                agent=slug, thread_id=thread_id, execution_id=prepared.execution_id,
                artifact_dir=execution_dir / "learning", origin=control.origin,
                skill_manifest_sha256=skill_manifest_sha256(prepared.skills_dirs),
                learning_active=prepared.learning_active,
            )
        except BaseException:
            try:
                cleanup_browser_secret_files(runtime_dir, prepared)
            finally:
                if testcase_host is not None:
                    # The cancellation-shielded owner revokes this run alone and
                    # preserves the setup/cancellation error as the caller outcome.
                    await _revoke_after_failure(
                        testcase_host.run_id, async_session_factory,
                    )
            raise
        texts: list[str] = []
        thinkings: list[str] = []
        tool_calls: list[tuple[str, dict]] = []
        final_text = ""
        errors: list[str] = []
        dsh_terminal_reason: Optional[dict] = None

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
                        _save_session_id(slug, thread_id, ev.session_id, ev.raw.get("cwd"))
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
            capture_error = str(exc)
            raise
        finally:
            # Grant revocation and secret deletion are independent ordinary
            # failures, so one failure cannot skip the other. Capture evidence
            # is always attempted last, even if business streaming failed.
            # Track cleanup cancellation separately and finish the remaining
            # best-effort stages. Existing stream errors still take precedence.
            cleanup_cancelled = False
            capture_finish_cancelled = False
            if testcase_host is not None:
                try:
                    await revoke_testcase_host_run(
                        testcase_host, session_factory=async_session_factory,
                    )
                except asyncio.CancelledError:
                    cleanup_cancelled = True
                    logger.warning("[dsh-driver:%s] Host grant cleanup cancelled", slug)
                except Exception as error:
                    capture_outcome = "error"
                    failure = f"testcase Host grant revoke failed: {type(error).__name__}"
                    capture_error = "; ".join(part for part in (capture_error, failure) if part)
                    errors.append(failure)
                    logger.exception("[dsh-driver:%s] Host grant revoke failed", slug)
            try:
                cleanup_browser_secret_files(runtime_dir, prepared)
            except asyncio.CancelledError:
                cleanup_cancelled = True
                logger.warning("[dsh-driver:%s] Browser secret cleanup cancelled", slug)
            except Exception:
                logger.exception("[dsh-driver:%s] Browser secret cleanup failed", slug)
            capture_finish = asyncio.create_task(finish_dsh_capture(
                capture, session_id=_get_session_id(slug, thread_id) or "",
                outcome=capture_outcome, error=capture_error,
                user_input=user_text, final_text=final_text or "\n".join(texts),
                tool_calls=[{"name": name, **raw} for name, raw in tool_calls],
            ))
            while not capture_finish.done():
                try:
                    await asyncio.shield(capture_finish)
                except asyncio.CancelledError:
                    if capture_finish.done():
                        # A failed/cancelled child also releases its shielded
                        # waiter. Inspect that terminal result below rather
                        # than misclassifying it as external cancellation.
                        break
                    capture_finish_cancelled = True
                    logger.warning(
                        "[dsh-driver:%s] Capture finish wait cancelled", slug,
                    )
                except Exception:
                    # The independent task owns the final result and its one
                    # diagnostic record, including a user's cancellation and
                    # a later ordinary finish failure.
                    break
            if capture_finish.done():
                try:
                    capture_finish.result()
                except asyncio.CancelledError:
                    capture_finish_cancelled = True
                    logger.warning(
                        "[dsh-driver:%s] Capture finish cancelled", slug, exc_info=True,
                    )
                except Exception:
                    logger.exception("[dsh-driver:%s] Capture finish failed", slug)
            if capture_outcome == "cancelled" or (
                (cleanup_cancelled or capture_finish_cancelled)
                and capture_outcome == "completed"
            ):
                raise asyncio.CancelledError()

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
        if error_msg:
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
            "dsh_terminal_reason": dsh_terminal_reason,
            "execution_id": prepared.execution_id,
            "agent_slug": slug,
        }

        return {
            "messages": [
                AIMessage(content=body, additional_kwargs={"dsh_meta": meta}),
            ]
        }

    return _dsh_runner_node


def _build_pregel(
    slug: str, run_control: Optional[DshRunControl] = None,
) -> Pregel:
    builder: StateGraph = StateGraph(MessagesState)
    builder.add_node("dsh_runner", _make_runner_node(slug, run_control=run_control))
    builder.add_edge(START, "dsh_runner")
    builder.add_edge("dsh_runner", END)
    return builder.compile()


# ===================================================================== 公共工厂

def make_dsh_agent_for(
    slug: str, run_control: Optional[DshRunControl] = None,
):
    """生成一个 asynccontextmanager graph 工厂；评测控制仅由可信调用方传入。

    用法:
      agent = make_dsh_agent_for("api_agent")  # 在 api/agent.py 尾部按 env switch
    """

    @asynccontextmanager
    async def _make() -> AsyncIterator[Pregel]:
        pregel = _build_pregel(slug, run_control=run_control)
        logger.info("[dsh-driver:%s] %s in dsh runtime mode", slug, slug)
        try:
            yield pregel
        finally:
            _thread_to_session_by_slug.get(slug, {}).clear()
            logger.info("[dsh-driver:%s] factory shutdown", slug)

    return _make
