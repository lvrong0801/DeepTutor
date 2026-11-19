"""将原 testlab agent 能力传给 dsh，不维护提示词/工具清单的静态副本。

原生 LangGraph 运行仍由 agent.py 负责；本模块只负责 dsh 的现场翻译。
动态 MCP 真源是 mcp.json（经 mcp_plugins 的 agents 过滤），不是旧 PG 表。
普通文件工具保持 read-only；长期记忆通过 testlab_platform MCP 单文件编辑。
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field, replace

from deeptutor.testlab_backend.config.settings import settings as _platform_settings
from pathlib import Path
from typing import Callable, Optional, Any
from types import SimpleNamespace

import yaml

from deeptutor.testlab_backend.agents.base.dataset_tools import SECRET_ALIASES
from deeptutor.testlab_backend.agents.base.memory import (
    LEARNING_LOOP_RULE,
    SELF_EVOLUTION_RULE,
    memory_sources,
)
from deeptutor.testlab_backend.agents.base.middleware import ContextInjectionMiddleware
from deeptutor.testlab_backend.agents._shared.dsh_cli_assets import (
    AgentCapabilityView,
    environment_for_view,
    resolve_capability_view,
)

from deeptutor.testlab_backend.agents.web_mcp.shared_browser import browser_allocation

logger = logging.getLogger(__name__)
# 本文件位于 repo/deeptutor/testlab_backend/agents/web_mcp/，向上五级才是仓库根。
REPO_ROOT = Path(__file__).resolve().parents[4]
RUNTIME_ROOT = REPO_ROOT / "data" / "dsh_runtime"
KIMI_BASE_URL_DEFAULT = "http://39.107.51.102:50002/v1"
GUARD_PLUGIN = Path(__file__).with_name("dsh_tool_guard.js")
PLATFORM_TOOL_BRIDGE = REPO_ROOT / "deeptutor" / "testlab_backend" / "agents" / "mcp" / "testlab_platform_mcp.py"
_BROWSER_EXECUTION_MODE = "web_execution_mode"
_VISIBLE_BROWSER_MODE = "headful"
_SECRET_FIELD_NAMES = set(SECRET_ALIASES)
_SECRET_ALIASES = SECRET_ALIASES
_BROWSER_SECRET_VALUES = "_browser_sensitive_values"
_BROWSER_AUTH_FIELDS = {"password", "passwd", "pwd", "密码"}
_BROWSER_PRIVATE_GENERATION = "_browser_private_generation"


def _tool_bridge_command(arguments: list[str]) -> tuple[str, list[str]]:
    """DSH 的新 Python 进程必须重新加载项目 venv，而非继承父进程 sys.path。"""
    configured = os.environ.get("TESTLAB_PYTHON_EXECUTABLE")
    if configured:
        return configured, arguments
    from deeptutor.runtime.source_python import source_python_command

    command = source_python_command(REPO_ROOT, arguments)
    return command[0], command[1:]


def _tool_bridge_environment() -> dict[str, str]:
    """为隔离 stdio 子进程显式准备源码路径和可写临时目录。"""
    from deeptutor.runtime import source_python

    environment = {"PYTHONIOENCODING": "utf-8"}
    if not os.environ.get("TESTLAB_PYTHON_EXECUTABLE"):
        source_python.configure_source_runtime(environment, REPO_ROOT)
    temporary = REPO_ROOT / "data" / "svc_tmp"
    temporary.mkdir(parents=True, exist_ok=True)
    environment.update({
        "TMPDIR": str(temporary), "TMP": str(temporary), "TEMP": str(temporary),
    })
    return environment


class _JsExpression(str):
    """仅由可信服务器配置生成的环境变量表达式，不接受模型提供的 JS。"""


class _Dumper(yaml.SafeDumper):
    pass


_Dumper.add_representer(
    _JsExpression,
    lambda dumper, value: dumper.represent_scalar("tag:yaml.org,2002:js", str(value)),
)


def _env_name(slug: str, name: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_]", "_", f"{slug}_{name}").upper()
    return f"TESTLAB_BOUND_{safe}"


@dataclass
class DshAgentAssets:
    agent_slug: str
    prompt_base_file: Optional[Path]
    prompt_loader: Optional[Callable[[], str]] = None
    biz_mcp_url: Optional[str] = "http://127.0.0.1:8007/mcp"
    biz_mcp_server_name: str = "testlab_biz"
    biz_mcp_timeout_ms: int = 60_000
    biz_mcp_enabled_tools: list[str] = field(default_factory=list)
    biz_mcp_disabled_tools: list[str] = field(default_factory=list)
    skills_dirs: list[Path] = field(default_factory=list)
    memory_label: str = "测试助手"
    memory_ws_root: Optional[Path] = None
    workspace_ws_root: Optional[Path] = None
    extra_mcp_servers: list[dict] = field(default_factory=list)
    extra_patch_lines: list[str] = field(default_factory=list)
    enable_playwright_mcp: bool = True
    inherit_mcp_bindings: bool = False
    enable_tool_guards: bool = False
    shared_cli_apps: bool = False
    # 默认 None：实际 model 名与 baseURL/api_key 一样优先同源 _platform_settings.llm_model，
    # 防止 Kimi-K3 vs kimi-k3 之类大小写不一致导致 model_not_found（PERFTEST_HANDOVER 钦定）。
    kimi_model: Optional[str] = None
    kimi_base_url: Optional[str] = None
    repeat_thresholds: list[int] = field(default_factory=lambda: [3, 5, 8])
    # 长任务探索、生成、修复、复跑不被旧 deepagent 的 80 次工具额度截断。
    # 针对性防循环阈值继续在 dsh_tool_guard.js 中独立管理。
    # 负数关闭总调用数限制，其他单项防循环限制仍然生效。
    max_calls_per_turn: int = 1000
    def base_prompt(self) -> str:
        if self.prompt_loader is not None:
            return self.prompt_loader().strip()
        if self.prompt_base_file and self.prompt_base_file.exists():
            return self.prompt_base_file.read_text(encoding="utf-8").strip()
        raise FileNotFoundError(f"agent={self.agent_slug} 没有可用的原提示词")

    def derived_prompt_path(self, thread_id: str) -> Path:
        return RUNTIME_ROOT / thread_id / "agent_prompt.txt"

    def patch_path(self, thread_id: str) -> Path:
        return RUNTIME_ROOT / thread_id / "cordis.patch.yml"


def _guard_payload_for_assets(assets: DshAgentAssets) -> dict[str, int]:
    """工具调用总量兜底；保留 dsh 适配器原有的针对性防循环限制。"""
    return {"maxCallsPerTurn": assets.max_calls_per_turn}


def _list_skill_names(skills_dirs: list[Path]) -> list[str]:
    names: set[str] = set()
    for directory in skills_dirs:
        if not directory.exists():
            continue
        for path in directory.iterdir():
            if path.is_dir() and (path / "SKILL.md").is_file():
                names.add(path.name)
            elif path.is_file() and path.suffix == ".md" and path.name != "SKILL.md":
                names.add(path.stem)
    return sorted(names)


def build_runtime_context_prompt(context: dict[str, str]) -> str:
    """复用原 ContextInjectionMiddleware 的项目/文件夹格式，并补齐用户上下文。"""
    runtime = SimpleNamespace(
        project_identifier=context.get("project_identifier", ""),
        folder_id=context.get("folder_id", ""),
    )
    notes = [
        f"- `user_id`: `{context.get('user_id', '')}`",
        f"- `project_id`: `{context.get('project_id', '')}`",
    ]
    return ContextInjectionMiddleware(extra_notes=notes).build_context_info(runtime)


def _platform_prompt(assets: DshAgentAssets, enable_rag: bool, _runtime_context: Optional[dict[str, str]] = None) -> str:
    lines = ["", "## dsh 能力适配（与原 agent 同源）", ""]
    if assets.memory_ws_root:
        lines.append(
            "用 `mcp__testlab_platform__edit_file` 更新 `<agent_memory>` 对应的 "
            "`/memories/AGENTS.md`。old_string 必须唯一匹配，只记录稳定偏好/项目约定；"
            "不要写临时任务、密钥或账号密码。该工具不能写技能或其他文件。"
        )
    if enable_rag:
        lines.append(
            "`mcp__testlab_platform__rag_kb_query` 即原平台的 `rag_kb_query` 内置知识库检索。"
            "遵循原 RAG 优先策略：先检索再生成测试设计；空结果须明确说明。"
        )
        if _runtime_context.get("kb_name"):
            lines.append(f'优先向 rag_kb_query 传当前运行时指定的 kb_name="{_runtime_context["kb_name"]}"，不得自行更换。')
    if assets.inherit_mcp_bindings:
        lines.append(
            "外部 MCP 的工具名为 `mcp__<服务slug>__<原工具名>`，对应原 agent 的 "
            "`<服务slug>__<原工具名>`。例如 `mcp__playwright__browser_navigate` 就是原 "
            "`playwright__browser_navigate`。只使用实际工具目录中已加载的工具。"
        )
    if assets.agent_slug == "web_agent":
        if _runtime_context.get(_BROWSER_EXECUTION_MODE) == _VISIBLE_BROWSER_MODE:
            lines.append(
                "本次由 BrowserSkill 与 Playwright 共用平台专用 Chrome。先在 Playwright 的 "
                "本会话任务 tab 中登录目标站点，再让 BrowserSkill 使用同一 profile 的登录态，"
                "各自只操作本会话创建的任务 tab，不借用或破坏用户/其他会话 tab。"
                "常规页面操作直接执行，不主动请求人工帮助；只有验证码、OTP、扫码、真实支付确认"
                "或明确无法自助恢复的错误才停下报告，不绕过扩展的安全确认。"
                "Playwright 的 CDP 接入失败必须报告，绝不另行 launch 隔离 Chrome。"
                "原生工具名为 browserskill__bsk_*，dsh 为 mcp__browserskill__bsk_*；"
                "Playwright 对应 playwright__browser_* / mcp__playwright__browser_*。"
                "场景脚本试跑调用 run_webtest_suite(headless=False)，其独立 pytest 浏览器不要求是共享实例。"
            )
        if _runtime_context.get("browser_auth_dataset"):
            lines.append(
                f"可信运行时已选定数据集 `{_runtime_context['browser_auth_dataset']}` 的第 "
                f"{_runtime_context.get('browser_auth_row', '0')} 行；不要在多个角色间自行更换账号。"
                "登录后必须另取页面快照验证落地页及当前角色，不得以点击登录代替登录成功。"
            )
        lines.append(
            "账号密码由可信后端解析，禁止查询、猜测或输出真实密码。需要登录时先调用对应 Web 数据集的"
            "读取工具获取公开账号与密码别名，再在 **Playwright** 的登录表单中使用 "
            "`TESTLAB_DATA_PASSWORD`；该别名只对 Playwright 子进程解析，BrowserSkill 无法解析它，"
            "因此不要把别名字符串填入 BrowserSkill。登录成功后 BrowserSkill 复用同一 Chrome 登录态；"
            "不得回显密码、Cookie、Token 或读取环境。正式脚本继续 runtime_get 并在登录场景标明"
            "FLOW=token_factory 时使用 utils.auth_state.TOKEN_FACTORY_LOGIN + cached_login_state。"
        )
    return "\n".join(lines)


def build_derived_prompt(
    assets: DshAgentAssets,
    thread_id: str,
    runtime_context: Optional[dict[str, str]] = None,
    enable_rag: bool = False,
    skills_dirs: Optional[list[Path]] = None,
) -> str:
    """派生自原提示词；skills_dirs 已由调用方按原启停开关和规则声明过滤。"""
    base = assets.base_prompt()
    memory_text = ""
    if assets.memory_ws_root is not None:
        # 只做种子初始化；无论模型是否调用工具，都不能覆盖既有记忆。
        memory_sources(assets.memory_ws_root, assets.memory_label)
        mem_file = assets.memory_ws_root / "memories" / "AGENTS.md"
        memory_text = mem_file.read_text(encoding="utf-8")
    parts = [base]
    if enable_rag:
        # 原生 API RAGMiddleware 追加同一策略。dsh 在装配期决定工具是否挂载，
        # 须同时继承其提示词，不能只保留一段泛泛的“优先检索”。
        from deeptutor.testlab_backend.middleware.rag_context import RAG_SYSTEM_PROMPT_APPENDIX

        kb_name = (runtime_context or {}).get("kb_name", "")
        kb_hint = (
            f'优先传入 `kb_name="{kb_name}"`；传错名字会先命中别名解析，仍查不到则回退默认。'
            if kb_name else "默认（平台状态为 ready 的第一个 KB）"
        )
        parts.append(RAG_SYSTEM_PROMPT_APPENDIX.format(
            rag_tools_description="- `rag_kb_query`（dsh：mcp__testlab_platform__rag_kb_query）: 平台知识库检索",
            kb_hint=kb_hint,
        ))
    if LEARNING_LOOP_RULE not in base:
        parts.append("## 长期记忆与学习闭环\n\n" + LEARNING_LOOP_RULE)
    if SELF_EVOLUTION_RULE not in base:
        parts.append("## 平台能力缺口自我完善\n\n" + SELF_EVOLUTION_RULE)
    if memory_text.strip():
        memory_path = (assets.memory_ws_root / "memories" / "AGENTS.md").as_posix()
        parts.append(
            f'<agent_memory path="{memory_path}">\n{memory_text.strip()}\n</agent_memory>'
        )
    names = _list_skill_names(skills_dirs if skills_dirs is not None else assets.skills_dirs)
    if names:
        parts.append(
            "## 可用 skills（按需加载）\n\n" + ", ".join(names)
            + "\n\n使用原生 `skill` 工具加载所需 SKILL.md，不要在未加载时臆造技能内容。"
        )
    parts.append(_platform_prompt(assets, enable_rag, runtime_context))
    if runtime_context is not None:
        parts.append(build_runtime_context_prompt(runtime_context))
    return "\n\n".join(part for part in parts if part.strip())


def _enabled_skills_dirs(assets: DshAgentAssets) -> list[Path]:
    """与普通 TestlabSkillsMiddleware 使用同一启停文件，挂载过滤后的只读镜像。"""
    import shutil
    from deeptutor.testlab_backend.services.skill_registry import read_disabled_names

    mirrored: list[Path] = []
    for directory in assets.skills_dirs:
        skills = {"plain": [], "nested": []}
        try:
            disabled = set(read_disabled_names(directory.name))
        except Exception:
            disabled = set()
        path = directory / ".skills-disabled.json"
        try:
            import json
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("disabled"), list):
                disabled = {str(name) for name in data["disabled"] if name}
        except (OSError, ValueError, TypeError):
            pass
        if (directory / "SKILL.md").is_file():
            skills["plain"].append(directory.name)
        for child in directory.iterdir() if directory.is_dir() else []:
            if child.is_dir() and (child / "SKILL.md").is_file():
                skills["nested"].append(child.name)
            elif child.is_file() and child.suffix == ".md":
                skills["plain"].append(child.stem)
        enabled = {name for values in skills.values() for name in values} - disabled
        if not enabled:
            continue
        target = RUNTIME_ROOT / "skill_mirrors" / assets.agent_slug / directory.name
        target.mkdir(parents=True, exist_ok=True)
        keep = set()
        for name in sorted(enabled):
            source = directory / name / "SKILL.md"
            if source.is_file():
                destination = target / name
                if destination.is_symlink() or destination.is_file():
                    destination.unlink()
                elif destination.exists():
                    shutil.rmtree(destination)
                os.makedirs(destination, exist_ok=True)
                shutil.copy2(source, destination / "SKILL.md")
                # 技能说明引用的 references/scripts/assets 也必须继承；只复制
                # SKILL.md 会让模型加载到说明后无法使用它的附属资源。
                for resource in source.parent.iterdir():
                    if resource.name == "SKILL.md" or resource.name.startswith("."):
                        continue
                    if resource.is_symlink():
                        raise ValueError(f"技能附属资源不能是符号链接: {resource}")
                    copied = destination / resource.name
                    if resource.is_dir():
                        shutil.copytree(
                            resource, copied, symlinks=False, dirs_exist_ok=True
                        )
                    else:
                        shutil.copy2(resource, copied)
                keep.add(name)
            elif name in skills["plain"]:
                source = directory / f"{name}.md"
                if source.is_file():
                    shutil.copy2(source, target / f"{name}.md")
                keep.add(f"{name}.md")
        for child in target.iterdir():
            if child.name not in keep:
                if child.is_symlink() or child.is_file():
                    child.unlink()
                elif child.is_dir():
                    shutil.rmtree(child)
        mirrored.append(target)
    return mirrored


def _server_env_values(servers: list[dict]) -> dict[str, str]:
    result: dict[str, str] = {}
    for server in servers:
        result.update(server.get("_runtime_env", {}))
    return {key: str(value) for key, value in result.items()}


def _raw_mcp_tool_names(
    server_name: str, configured: list[str], aliases: tuple[str, ...] = (),
) -> list[str]:
    """将本服务的历史公开别名翻译为 raw 名；不解析运行时的规范化工具名。"""
    prefixes = tuple(f"{prefix}__" for prefix in (server_name, *aliases))
    names: list[str] = []
    for configured_name in configured:
        if not isinstance(configured_name, str) or not configured_name:
            raise ValueError(f"dsh MCP {server_name} 的工具名必须是非空字符串")
        candidates = [configured_name]
        if configured_name.startswith("mcp__"):
            candidates.append(configured_name[5:])
        for candidate in tuple(candidates):
            for prefix in prefixes:
                if candidate.startswith(prefix) and len(candidate) > len(prefix):
                    candidates.append(candidate[len(prefix):])
        names.extend(dict.fromkeys(candidates))
    return list(dict.fromkeys(names))


def _mcp_entry(server: dict) -> dict[str, Any]:
    name = server.get("name", "extra")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", name):
        raise ValueError(f"dsh MCP serverName 非法: {name!r}")
    # 只在这里迁移历史服务前缀；原生桥始终按服务发现的 raw name 匹配。
    aliases = (str(server["agent_slug"]),) if server.get("agent_slug") else ()
    enabled = _raw_mcp_tool_names(name, list(server.get("enabled_tools") or []), aliases)
    disabled = _raw_mcp_tool_names(name, list(server.get("disabled_tools") or []), aliases)
    config: dict[str, Any] = {
        "serverName": name,
        "transport": server.get("transport", "streamable-http"),
        "enabledTools": enabled,
        "disabledTools": disabled,
        "explicitTools": server.get("_tool_definitions"),
        "toolCallTimeoutMs": _mcp_tool_timeout_ms(server),
        "failOnStartupError": False,
        "reconnect": {"enabled": True, "initialDelayMs": 500,
                      "maxDelayMs": 5000, "maxAttempts": 3},
    }
    if config["transport"] == "stdio":
        config.update({"command": server["command"], "args": server.get("args", []),
                       "cwd": server.get("cwd", str(REPO_ROOT))})
        if server.get("_runtime_env") and "_child_env_js" not in server:
            raise RuntimeError("stdio 子进程缺少平台生成的隔离环境表达式")
        env = {key: _JsExpression(value)
               for key, value in (server.get("_child_env_js") or {}).items()}
        if not env:
            env = {key: _JsExpression(f"process.env[{key!r}] ?? ''")
                   for key in (server.get("_runtime_env") or {})}
        config["env"] = env
    else:
        config["transport"] = "streamable-http"
        config["url"] = server["url"]
        config["headers"] = {
            key: (_JsExpression(f"process.env[{value[2:-1]!r}] ?? ''")
                  if isinstance(value, str) and value.startswith("${TESTLAB_BOUND_") else value)
            for key, value in (server.get("headers") or {}).items()
        }
    return {"insert": [{"id": f"mcp-{name}", "name": "@deepseek-ai/dsh-mcp-client",
                         "config": {key: value for key, value in config.items()
                                    if key != "explicitTools" or value}}]}


def _mcp_tool_timeout_ms(server: dict) -> int:
    """MCP 超时覆盖该服务最慢原工具，另加五秒网络控制面余量。"""
    if "_runtime_env" in server and "timeout_ms" in server and not server.get("_original_tool_registry"):
        return max(int(server["timeout_ms"]), 1)
    configured = max(int(server.get("timeout_ms", 120_000)), 1)
    if not server.get("_original_tool_registry"):
        return configured
    from deeptutor.testlab_backend.agents.mcp.testlab_agent_mcp import _tool_timeout_s

    registry = server["_original_tool_registry"]
    timeouts = [
        _tool_timeout_s(name.split("__")[-1])
        for name in server.get("enabled_tools", []) if name != "*"
    ]
    return max(configured, int(max(timeouts, default=60) * 1000) + 5000)


def _platform_server(assets: DshAgentAssets, enable_rag: bool) -> Optional[dict]:
    if assets.memory_ws_root is None and not enable_rag:
        return None
    runtime_env = _tool_bridge_environment()
    if assets.memory_ws_root is not None:
        runtime_env["TESTLAB_MEMORY_FILE"] = str(
            (assets.memory_ws_root / "memories" / "AGENTS.md").resolve()
        )
    runtime_env["TESTLAB_ENABLE_RAG"] = "1" if enable_rag else "0"
    workspace = assets.workspace_ws_root or assets.memory_ws_root
    if workspace is not None:
        runtime_env["TESTLAB_WORKSPACE_ROOT"] = str(workspace.resolve())
    command, arguments = _tool_bridge_command([str(PLATFORM_TOOL_BRIDGE)])
    return {
        "name": "testlab_platform", "transport": "stdio", "command": command,
        "args": arguments, "timeout_ms": 120_000,
        "_runtime_env": runtime_env,
        "_builtin": True,
    }


def _cli_servers(
    assets: DshAgentAssets,
    capabilities: AgentCapabilityView,
    thread_id: str,
) -> list[dict]:
    """One raw tool per bridge, with no authorization data in the YAML patch."""
    workspace = assets.workspace_ws_root or assets.memory_ws_root
    if not capabilities.cli_app_ids:
        return []
    if workspace is None:
        raise RuntimeError("已授权 CLI 应用需要该 agent 的隔离工作区，拒绝回退共享目录")
    result: list[dict] = []
    salt = 0
    for app_id in capabilities.cli_app_ids:
        base = f"cli_{app_id}".replace("-", "_")
        name = base[:32]
        while name in {server["name"] for server in result} or name in {
            assets.biz_mcp_server_name, "testlab_platform", "playwright",
            *(server.get("name") for server in assets.extra_mcp_servers),
        }:
            salt += 1
            suffix = f"_{salt}"
            name = base[:32 - len(suffix)] + suffix
        # The run directory is private to the agent thread; it is not a second
        # project store and contains only the authorized app's stdout/artifacts.
        workdir = RUNTIME_ROOT / thread_id / "cli" / app_id
        env = environment_for_view(capabilities, workdir=workdir, app_id=app_id)
        definition = capabilities.cli_tool_definitions[app_id]
        command, arguments = _tool_bridge_command([str(PLATFORM_TOOL_BRIDGE)])
        result.append({
            "name": name, "transport": "stdio", "command": command,
            "args": arguments, "timeout_ms": 605_000,
            "enabled_tools": [definition.name],
            "_tool_definitions": [{
                "name": definition.name,
                "description": definition.description,
                "schema": definition.raw_parameters or {},
            }],
            "_runtime_env": {
                **_tool_bridge_environment(),
                **env,
                "TESTLAB_CLI_APPS": __import__("json").dumps([app_id]),
                "TESTLAB_WORKSPACE_ROOT": env["TESTLAB_CLI_WORKDIR"],
                "TESTLAB_CLI_AGENT": assets.agent_slug,
                "TESTLAB_AGENT_SLUG": assets.agent_slug,
                "TESTLAB_THREAD_ID": thread_id,
            },
        })
    return result


def load_original_tool_names(agent_slug: str) -> set[str]:
    """读取原 registry 的工具名；不把外部 MCP 混进本地业务工具清单。

    2026-11-15: testcase 桥的 get_local_tools 是 async（要拉平台 KB 工具列表），
    在 sync 路径里直接看到 coroutine 会拿不到 names。这里在**独立线程**里
    asyncio.run 一次性解析，避免在主 worker 协程里堵塞或撞 running loop。
    """
    from deeptutor.testlab_backend.agents.mcp.testlab_agent_mcp import SUPPORTED_AGENTS
    import asyncio
    import importlib
    import inspect
    import threading

    module = importlib.import_module(SUPPORTED_AGENTS[agent_slug])
    tools = module.get_local_tools()
    if inspect.isawaitable(tools):
        box: dict = {}

        def _run() -> None:
            box["tools"] = asyncio.run(tools)  # noqa: asyncio.run 在专用线程,不是主 loop

        thread = threading.Thread(target=_run, name=f"load-tools-{agent_slug}", daemon=True)
        thread.start()
        thread.join(timeout=30)
        if thread.is_alive():
            raise TimeoutError(
                f"load_original_tool_names({agent_slug!r}) 异步 registry 30s 未返回"
            )
        tools = box["tools"]
    return {tool.name for tool in tools}


def _original_tool_timeout_ms(agent_slug: str, names: list[str]) -> int:
    from deeptutor.testlab_backend.agents.mcp.testlab_agent_mcp import _tool_timeout_s

    return int(max((_tool_timeout_s(name) for name in names), default=60) * 1000) + 5000


def _original_tool_filters(
    agent_slug: str, assets: DshAgentAssets,
) -> tuple[list[str], dict[str, list[str]]]:
    """dsh 按实际 MCP 工具名过滤，不冒充原文件系统的内部分组技能。"""

    names = load_original_tool_names(agent_slug)
    aliases = (assets.biz_mcp_server_name,)
    # 筛选原工具目录与 _mcp_entry() 必须接受同一组已知历史服务别名。
    prefixes = dict.fromkeys((agent_slug, *aliases))
    normalize = lambda values: set(_raw_mcp_tool_names(
        assets.biz_mcp_server_name, list(values), aliases,
    ))
    enabled = assets.biz_mcp_enabled_tools or ["*"]
    disabled = normalize(assets.biz_mcp_disabled_tools)
    def configured_names(name: str) -> set[str]:
        # mcp__service__ 是完整公开名前缀，不再让通用别名翻译二次剥离。
        return {
            alias
            for prefix in prefixes
            for alias in (
                f"{prefix}__{name}",
                f"mcp__{assets.biz_mcp_server_name}__{prefix}__{name}",
            )
        } | {name}
    def included(name: str) -> bool:
        names_with_prefix = configured_names(name)
        return ("*" in enabled or names_with_prefix.intersection(enabled)) and not names_with_prefix.intersection(disabled)
    allowed = sorted(name for name in names if included(name))
    if not allowed:
        raise RuntimeError("原业务工具启停配置已全部禁用，拒绝启动残缺会话")
    # 隔离链路总是用 testlab_agent_mcp.py；它统一注册 testlab_health。
    # HTTP 版 testlab_biz_mcp.py 的专用探针名不属于本 stdio 进程。
    health_tool = "testlab_health"
    return allowed, {
        "enabled": [*allowed, health_tool],
        "disabled": sorted(disabled),
    }


def _original_stdio_server(assets: DshAgentAssets) -> dict:
    """隔离 run 的原工具进程：没有多用户环境污染，也没有 HTTP 长服务状态依赖。"""
    from deeptutor.testlab_backend.agents.mcp.testlab_agent_mcp import SUPPORTED_AGENTS

    agent_slug = _original_transport(assets.agent_slug)
    if agent_slug not in SUPPORTED_AGENTS:
        raise NotImplementedError(f"原工具隔离桥尚未支持 {assets.agent_slug}")
    allowed, filters = _original_tool_filters(agent_slug, assets)
    timer = _original_tool_timeout_ms(agent_slug, allowed)
    command, arguments = _tool_bridge_command([
        str(REPO_ROOT / "deeptutor" / "testlab_backend" / "agents" / "mcp" / "testlab_agent_mcp.py"),
        "--agent", agent_slug, "--transport", "stdio", "--port", "8007",
    ])
    return {
        "name": assets.biz_mcp_server_name, "transport": "stdio",
        # 原隔离 stdio 桥按各工具的最大原实现时限发送 call request。
        # 保留该标记供 _mcp_tool_timeout_ms 与客户端/服务桥使用同一口径。
        "_original_tool_registry": True,
        "command": command,
        "args": arguments,
        "timeout_ms": timer,
        "enabled_tools": filters["enabled"], "disabled_tools": filters["disabled"],
        # 原 get_local_tools() 为 raw 名；仅兼容这个已知 HTTP 业务服务的前缀。
        "agent_slug": agent_slug,
        "_runtime_env": {
            **_tool_bridge_environment(),
            **_bridge_environment(),
            # dsh 的 serverName 可以保留现有 HTTP 工具前缀；握手 source
            # 必须与此绑定一致，不能把内部 registry slug 当成 MCP 名称。
            "TESTLAB_BIZ_MCP_SERVER_NAME": assets.biz_mcp_server_name,
            # TESTLAB_PROJECT_* / USER_ID / THREAD_ID 由本次 run 在 prepare 阶段注入。
        }
    }


def _original_http_server(assets: DshAgentAssets) -> dict:
    assert assets.biz_mcp_url is not None
    return {
        "name": assets.biz_mcp_server_name, "url": assets.biz_mcp_url,
        "timeout_ms": assets.biz_mcp_timeout_ms,
        "enabled_tools": assets.biz_mcp_enabled_tools,
        "disabled_tools": assets.biz_mcp_disabled_tools,
    }


def _original_biz_server(assets: DshAgentAssets) -> Optional[dict]:
    if not assets.biz_mcp_url and not assets.inherit_mcp_bindings:
        return None
    return _original_stdio_server(assets) if assets.inherit_mcp_bindings else _original_http_server(assets)


async def scope_memory_workspace(assets: DshAgentAssets, context: dict[str, object]) -> DshAgentAssets:
    """Resolve the project's real UUID before choosing the isolated memory folder.

    Accept the canonical ``project_identifier`` from the UI and retain legacy
    ``project_id=PR-1`` compatibility. Resolve through the project's real DB
    record; never treat a business identifier as a UUID or use shared memory.
    """
    if assets.memory_ws_root is None:
        return assets
    from uuid import UUID

    from sqlalchemy import select

    from deeptutor.testlab_backend.config.database import async_session_factory
    from deeptutor.testlab_backend.models.project import Project
    from deeptutor.testlab_backend.storage.workspace import user_workspace

    raw_user = str(context.get("user_id") or "").strip()
    try:
        user_id = UUID(raw_user) if raw_user else None
    except ValueError as exc:
        raise ValueError("用户上下文必须是有效 UUID，拒绝回退到共享记忆") from exc

    raw_project = str(
        context.get("project_id") or context.get("project_identifier") or ""
    ).strip()
    project_id = None
    if raw_project:
        async with async_session_factory() as db:
            try:
                reference = UUID(raw_project)
            except ValueError:
                reference = None
            project = None
            if reference is not None:
                project = (
                    await db.execute(select(Project).where(Project.id == reference))
                ).scalar_one_or_none()
            if project is None:
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", raw_project):
                    raise ValueError("项目标识格式无效，拒绝回退到共享记忆")
                project = (
                    await db.execute(
                        select(Project).where(Project.identifier == raw_project)
                    )
                ).scalar_one_or_none()
        if project is None:
            raise ValueError("项目不存在，拒绝回退到共享记忆")
        project_id = project.id
    scoped = user_workspace(assets.memory_ws_root, user_id, project_id)
    workspace_root = assets.workspace_ws_root or assets.memory_ws_root
    return replace(assets, memory_ws_root=scoped, workspace_ws_root=workspace_root)


def _copy_servers(assets: DshAgentAssets) -> list[dict]:
    """避免环境变量占位符或后续过滤改写跨 run 缓存的 assets。"""
    import copy
    return copy.deepcopy(assets.extra_mcp_servers)


def _bridge_environment() -> dict[str, str]:
    """显式转发原工具的数据与应用访问变量；dsh 会抹除敏感的父环境。"""
    runtime_env = {
        "TESTLAB_ENV_FILE": str(_platform_settings.model_config.get("env_file"))
        if _platform_settings.model_config.get("env_file") else "",
        # dsh reads its LLM key from process/project/home env, not from this
        # business-MCP child. A caller-provided key takes precedence.
        "KIMI_K3_API_KEY": _platform_settings.llm_api_key or "",
    }

    # 只将可转换的标量送入环境；不改变原 Settings 字段名。
    for key, value in _platform_settings.model_dump().items():
        if value is not None and isinstance(value, (str, int, float, bool)):
            runtime_env[key] = str(value)
    return runtime_env


_BROWSER_UNSAFE_TOOLS = (
    "browser_run_code_unsafe", "browser_evaluate",
    "browser_console_messages", "browser_network_requests", "browser_take_screenshot",
)


def _current_windows_sid() -> str:
    """Resolve the service account using its SID, independent of UI language."""
    import subprocess

    checked = subprocess.run(["whoami", "/user"], stdin=subprocess.DEVNULL,
                             capture_output=True, check=False)
    raw_output = getattr(checked, "stdout", b"")
    if isinstance(raw_output, str):
        output = raw_output
    else:
        output = (raw_output or b"").decode("utf-8", errors="replace")
    if checked.returncode or not (match := re.search(r"\b(S-1-(?:\d+-)*\d+)\b", output)):
        raise RuntimeError("无法确定 Windows 私有浏览器凭据文件的运行账号")
    return match.group(1)


def _restrict_windows_secret_file(path: Path) -> None:
    """Remove inherited grants and prove a direct, non-inherited user ACE.

    An elevated administrator can add back Administrators/OWNER RIGHTS even
    when ``/inheritance:r`` is used.  Such a grant is a host trust boundary,
    not a reason to silently accept a broad group grant.  Reject Users,
    Everyone and inherited principals explicitly.
    """
    import subprocess

    def run(arguments: list[str]):
        return subprocess.run(["icacls", str(path), *arguments],
                              stdin=subprocess.DEVNULL, capture_output=True,
                              check=False)

    try:
        sid = _current_windows_sid()
        # R/W 不会生成 FILE_READ_DATA；GR/GW 才能收敛为可读写的文件专用权限。
        granted = run(["/inheritance:r", "/grant:r", f"*{sid}:(GR,GW)"])
    except (OSError, RuntimeError) as exc:
        path.unlink(missing_ok=True)
        raise RuntimeError("无法配置 Windows 私有浏览器凭据文件的访问权限") from exc
    if granted.returncode:
        path.unlink(missing_ok=True)
        raise RuntimeError("无法限制 Windows 私有浏览器凭据文件的访问权限")
    if not _windows_secret_acl_is_restricted(path):
        path.unlink(missing_ok=True)
        raise RuntimeError("Windows 私有浏览器凭据文件的 ACL 未按当前运行账号收敛")


def _windows_secret_acl_principals(path: Path) -> list[tuple[str, bool, int]]:
    """Return native SID/inheritance/read-mask tuples without locale parsing."""
    import ctypes
    from ctypes import wintypes

    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    file_security = 0x00000001 | 0x00000002 | 0x00000004
    pointer = ctypes.c_void_p()
    descriptor = ctypes.c_void_p()
    advapi.GetNamedSecurityInfoW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi.GetNamedSecurityInfoW.restype = wintypes.DWORD
    advapi.GetSecurityDescriptorDacl.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL),
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.BOOL),
    ]
    advapi.GetSecurityDescriptorDacl.restype = wintypes.BOOL
    advapi.GetAce.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi.GetAce.restype = wintypes.BOOL
    advapi.GetLengthSid.argtypes = [ctypes.c_void_p]
    advapi.GetLengthSid.restype = wintypes.DWORD
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    advapi.ConvertSidToStringSidW.restype = wintypes.BOOL
    result = []
    try:
        code = advapi.GetNamedSecurityInfoW(
            str(path), 1, file_security, None, None,
            ctypes.byref(pointer), None, ctypes.byref(descriptor),
        )
        if code:
            raise RuntimeError(f"无法读取 Windows 凭据文件 ACL，系统错误 {code}")
        present, inherited = wintypes.BOOL(), wintypes.BOOL()
        if not advapi.GetSecurityDescriptorDacl(descriptor, ctypes.byref(present), ctypes.byref(pointer), ctypes.byref(inherited)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not present.value or not pointer.value:
            raise RuntimeError("Windows 凭据文件缺少可核验的 DACL，拒绝放行")
        count = ctypes.c_uint32.from_address(pointer.value + 4).value
        if count > 256:
            raise RuntimeError("Windows 凭据文件 ACL 条目数异常，拒绝放行")
        for index in range(count):
            ace = ctypes.c_void_p()
            if not advapi.GetAce(pointer, index, ctypes.byref(ace)):
                raise ctypes.WinError(ctypes.get_last_error())
            if not ace.value or not pointer.value:
                raise RuntimeError("Windows 凭据文件 ACL 返回空指针")
            # ACE_HEADER: type, flags, size; ACCESS_ALLOWED_ACE: mask, SID.
            ace_type = ctypes.c_ubyte.from_address(ace.value).value
            if ace_type != 0:
                continue
            flags = ctypes.c_ubyte.from_address(ace.value + 1).value
            mask = ctypes.c_uint32.from_address(ace.value + 4).value
            text = wintypes.LPWSTR()
            if not advapi.ConvertSidToStringSidW(ace.value + 8, ctypes.byref(text)):
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                result.append((text.value, bool(flags & 1), mask))
            finally:
                ctypes.WinDLL("kernel32").LocalFree(text)
    finally:
        if descriptor.value:
            ctypes.WinDLL("kernel32").LocalFree(descriptor)
    return result


def _windows_secret_acl_is_restricted(path: Path) -> bool:
    try:
        entries = _windows_secret_acl_principals(path)
    except (OSError, RuntimeError):
        return False
    # icacls 的 GENERIC_READ/GENERIC_WRITE 在文件 ACE 中展开为多个专用权限位；
    # SYNCHRONIZE 可同时出现，不能用一组“全部必须命中”的位掩码误判。
    read_bits = 0x00000001 | 0x00000080 | 0x00020000 | 0x00020089
    write_bits = 0x00000002 | 0x00000004 | 0x00000100 | 0x00000010
    grants = [entry for entry in entries if entry[2] & (read_bits | write_bits)]
    if not any(sid == _current_windows_sid() and not inherited
               and mask & read_bits
               and mask & write_bits
               for sid, inherited, mask in entries):
        return False
    # OWNER RIGHTS is separate; a low-integrity Mandatory Label is a SACL, not DACL.
    # Administrators/SYSTEM may remain on an elevated host: that is a declared
    # host trust boundary. Users/Everyone/Authenticated Users may not retain
    # even read metadata access, since this file contains direct credentials.
    broad = {"S-1-1-0", "S-1-5-32-545", "S-1-5-11"}
    return not any(sid in broad or inherited for sid, inherited, _mask in grants)


async def _browser_secret_bindings(context: dict[str, str], thread_id: str, generation: str, prepared: PreparedRuntime) -> tuple[dict[str, str], tuple[str, ...]]:
    """Materialize only the selected row into Playwright's private dotenv file.

    The trusted Python worker reads this explicitly named dataset; neither dsh
    nor the model receives its raw content. The generated file is referenced
    only by the isolated browser stdio child, never by its sibling MCP servers.
    """
    if not context.get("browser_auth_dataset"):
        return {}, ()
    import json
    from sqlalchemy import select
    from deeptutor.testlab_backend.config.database import async_session_factory
    from deeptutor.testlab_backend.models.dataset import Dataset
    from deeptutor.testlab_backend.models.project import Project

    if len(context["browser_auth_dataset"]) > 200 or not re.fullmatch(
        r"[A-Za-z0-9._-]{1,128}", thread_id,
    ) or ".." in thread_id or not re.fullmatch(r"[0-9a-f]{32}", generation):
        raise ValueError("浏览器登录数据集名或运行标识无效")
    try:
        row_index = int(context.get("browser_auth_row", "0"))
    except ValueError as exc:
        raise ValueError("浏览器登录数据集行号必须是整数") from exc
    if row_index < 0 or row_index > 100:
        raise ValueError("浏览器登录数据集行号超出允许范围")

    async with async_session_factory() as db:
        project = (await db.execute(select(Project).where(
            Project.identifier == context["project_identifier"],
        ))).scalar_one_or_none()
        dataset = (await db.execute(select(Dataset).where(
            Dataset.project_id == project.id if project else False,
            Dataset.module == "web", Dataset.name == context["browser_auth_dataset"],
        ))).scalar_one_or_none()
    if dataset is None:
        raise ValueError("指定的浏览器登录数据集不存在或不属于当前项目的 Web 模块")
    try:
        content = json.loads(dataset.content or "")
        rows = content if isinstance(content, list) else [content]
        row = rows[row_index]
    except (json.JSONDecodeError, IndexError, TypeError) as exc:
        raise ValueError("浏览器登录数据集必须是含有所选账号行的 JSON 对象或数组") from exc
    if not isinstance(row, dict) or not any(
        str(key).strip().lower() in {"username", "user", "account", "email", "login_name", "loginname", "手机号", "账号"}
        and isinstance(value, (str, int)) and str(value).strip()
        for key, value in row.items()
    ):
        raise ValueError("所选浏览器登录数据行不含有效账号")
    if not isinstance(row, dict) or not any(
        str(key).strip().lower() in _BROWSER_AUTH_FIELDS for key in row
    ):
        raise ValueError("所选浏览器登录数据行不含受支持的凭据字段")
    aliases: dict[str, str] = {}
    for key, value in row.items():
        normalized = str(key).strip().lower()
        if normalized not in _BROWSER_AUTH_FIELDS:
            continue
        if not isinstance(value, str) or not value or "\x00" in value or len(value) > 16_384:
            raise ValueError("凭据字段必须是非空文本，且没有 NUL 或异常长度")
        alias = _SECRET_ALIASES[normalized]
        if alias in aliases and aliases[alias] != value:
            raise ValueError("同组凭据字段值冲突，拒绝选择浏览器私有别名")
        aliases[alias] = value

    target = RUNTIME_ROOT / thread_id / ".private" / generation
    if RUNTIME_ROOT.is_symlink() or (RUNTIME_ROOT / thread_id).is_symlink():
        raise ValueError("私有浏览器登录运行目录不能是符号链接")
    target = target.resolve()
    if not target.is_relative_to(RUNTIME_ROOT.resolve()):
        raise ValueError("私有浏览器配置不得越出本次运行目录")
    target.mkdir(parents=True, exist_ok=True)
    if target.is_symlink():
        raise ValueError("私有浏览器配置代次目录不能是符号链接")
    # Native Playwright reads this exact dotenv file. JSON string quoting also
    # handles quotes, backslashes and newlines without printing the value.
    path = target / "playwright-secrets.env"
    path.touch(mode=0o600, exist_ok=False)
    register_browser_secret_file(prepared, str(path))
    path.write_text("".join(
        f"{name}={json.dumps(value, ensure_ascii=False)}\n"
        for name, value in aliases.items()
    ), encoding="utf-8")
    if os.name == "nt":
        # touch(mode=...) is not a Windows ACL implementation. The helper must
        # fail closed without mutating permissions on the thread directory.
        _restrict_windows_secret_file(path)
    # File cleanup runs after dsh has closed its owned browser process. Never
    # recursively remove this thread's report or persisted session directory.
    # Values bypass PreparedRuntime, child-env bindings and persistent events;
    # only the trusted driver's in-memory redaction boundary uses them.
    return {"PLAYWRIGHT_MCP_SECRETS_FILE": str(path)}, tuple(aliases.values())


def browser_secret_path(prepared: PreparedRuntime) -> str:
    """Return the one file owned by this run; never borrow a sibling server's path."""
    paths = {
        str((server.get("_runtime_env") or {}).get("PLAYWRIGHT_MCP_SECRETS_FILE") or "")
        for server in prepared.servers if server.get("name") == "playwright"
    }
    paths.discard("")
    if len(paths) != 1:
        raise ValueError("私有浏览器凭据必须只登记至本次运行的 Playwright 子进程")
    if any(
        (server.get("_runtime_env") or {}).get("PLAYWRIGHT_MCP_SECRETS_FILE")
        for server in prepared.servers if server.get("name") != "playwright"
    ):
        raise ValueError("私有浏览器凭据不得暴露给其他 MCP 子进程")
    return paths.pop()


def register_browser_secret_file(prepared: PreparedRuntime, path_value: str) -> None:
    """Record only the generation-owned path before any later preparation IO fails."""
    for server in prepared.servers:
        if server.get("name") != "playwright":
            continue
        server.setdefault("_runtime_env", {})["PLAYWRIGHT_MCP_SECRETS_FILE"] = str(path_value)
        return
    raise ValueError("私有浏览器凭据只能登记至本次运行的 Playwright 子进程")


def bind_browser_secret_to_server(
    server: dict, secret_env: dict[str, str], prepared: PreparedRuntime,
) -> None:
    """Inject only the path recorded for this exact native Playwright child."""
    path_value = (secret_env or {}).get("PLAYWRIGHT_MCP_SECRETS_FILE")
    if not path_value:
        return
    if not server.get("name"):
        server["name"] = "playwright"
    if server.get("name") != "playwright" or server.get("transport") != "stdio":
        raise ValueError("原生浏览器私有文件只能交给本次运行的 Playwright stdio 进程")
    if browser_secret_path(prepared) != str(path_value):
        raise ValueError("浏览器私有文件路径与本次运行登记不一致")
    if prepared.servers[0].get("name") == "playwright":
        prepared.servers[0].update({
            key: value for key, value in server.items() if key != "_runtime_env"
        })
    server.setdefault("_runtime_env", {})["PLAYWRIGHT_MCP_SECRETS_FILE"] = str(path_value)


def browser_secret_file_for_cleanup(runtime_dir: Path, generation: str, path_value: str) -> Path:
    """Resolve only the selected preparation generation's one private file."""
    if not isinstance(generation, str) or not re.fullmatch(r"[0-9a-f]{32}", generation):
        raise RuntimeError("浏览器凭据清理不属于有效的运行代次")
    candidate = Path(path_value)
    expected = runtime_dir / ".private" / generation / "playwright-secrets.env"
    if (not candidate.is_absolute() or
            os.path.normcase(os.path.abspath(candidate)) != os.path.normcase(os.path.abspath(expected))):
        raise RuntimeError("拒绝清理不属于本次运行代次的浏览器凭据文件")
    if (runtime_dir.is_symlink() or (runtime_dir / ".private").is_symlink()
            or candidate.parent.is_symlink() or candidate.is_symlink()):
        raise RuntimeError("拒绝清理符号链接形式的浏览器凭据文件")
    return candidate


def cleanup_browser_secret_files(runtime_dir: Path, prepared: PreparedRuntime | None = None) -> None:
    """Only follows the dsh executor's completed process cleanup; preserve evidence."""
    if prepared is None:
        return
    for server in prepared.servers:
        path_value = (server.get("_runtime_env") or {}).get("PLAYWRIGHT_MCP_SECRETS_FILE")
        if path_value:
            browser_secret_file_for_cleanup(
                runtime_dir, prepared.__dict__.get(_BROWSER_PRIVATE_GENERATION, ""), path_value,
            ).unlink(missing_ok=True)
            # Remove only this run's empty generation directories, never the
            # thread's report/session directory or another generation's file.
            parent = Path(path_value).parent
            for directory in (parent, parent.parent):
                try:
                    directory.rmdir()
                except OSError:
                    break


# 业务 agent slug → 原 stdio 桥 slug 的真源表。
# 与 dsh_driver_generic.py:_ORIGINAL_MODULES 右值保持一致(web 路径特例)。
# removesuffix("_agent") 只是大部分名字的巧合,testcase_generator_agent 不成立。
_AGENT_TO_BRIDGE: dict[str, str] = {
    "web_agent":                 "web",
    "api_agent":                 "api",
    "perf_agent":                "perf",
    "security_agent":            "security",
    "android_agent":             "android",
    "testcase_generator_agent":  "testcase",
    "scheduler_agent":           "scheduler",
    "infra_agent":               "infra",
    # chat 是"无 tool_registry 纯对话",SUPPORTED_AGENTS 没有它;
    # 真的走到这里就让 KeyError 浮出来,不要默默启一个空桥。
}


def _original_transport(agent_slug: str) -> str:
    """业务 slug → 桥 slug 显式映射,不能靠 removesuffix 隐式推断."""
    if agent_slug in _AGENT_TO_BRIDGE:
        return _AGENT_TO_BRIDGE[agent_slug]
    # 历史 fallback:不在表里的新 slug 仍走旧规则,保持向后兼容;
    # 但如果命中后不在 SUPPORTED_AGENTS,后面的 NotImplementedError 会拦截。
    mapped = agent_slug.removesuffix("_agent")
    logger.warning(
        "agent %r 未在 _AGENT_TO_BRIDGE 显式登记,fallback 推断为 %r;"
        "建议补到映射表中以对齐 _ORIGINAL_MODULES",
        agent_slug, mapped,
    )
    return mapped


@dataclass
class PreparedRuntime:
    """单次 run 的同一配置视图；不得把这些现场值写回静态资产单例。"""

    servers: list[dict]
    env: dict[str, str]
    skills_dirs: list[Path] = field(default_factory=list)
    runtime_context: dict[str, str] = field(default_factory=dict)
    config_signature: str = ""
    capabilities: AgentCapabilityView = field(
        default_factory=lambda: AgentCapabilityView(""),
        repr=False,
    )


async def prepare_runtime_config(
    assets: DshAgentAssets,
    enable_rag: bool,
    runtime_context: Optional[dict[str, str]] = None,
    thread_id: str = "",
) -> PreparedRuntime:
    """同一份 MCP、技能和子进程环境供 patch 渲染及 executor 使用。"""
    context = {
        key: str((runtime_context or {}).get(key, ""))
        for key in ("project_id", "project_identifier", "folder_id", "user_id", "kb_name",
                    "browser_auth_dataset", "browser_auth_row", "browser_auth_source",
                    "browser_auth_source_test_id", "browser_auth_flow", "sub_function_id",
                    "TESTLAB_WEB_CDP_ENDPOINT", "TESTLAB_WEB_BROWSER_ROOT",
                    "TESTLAB_WEB_BROWSER_PROFILE_DIR", "TESTLAB_WEB_BSK_INSTANCE_ID",
                    _BROWSER_EXECUTION_MODE)
    }
    capabilities = (
        await resolve_capability_view(assets.agent_slug, context)
        if assets.shared_cli_apps else AgentCapabilityView(agent_slug=assets.agent_slug)
    )
    partial = PreparedRuntime([], {})
    from uuid import uuid4
    partial.__dict__[_BROWSER_PRIVATE_GENERATION] = uuid4().hex
    partial.__dict__[_BROWSER_SECRET_VALUES] = ()
    servers = partial.servers
    skills_dirs = _enabled_skills_dirs(assets)
    try:
        if assets.biz_mcp_url or assets.inherit_mcp_bindings:
            original = _original_biz_server(assets)
            if original:
                servers.append(original)
        if assets.enable_playwright_mcp:
            servers.append({
                "name": "playwright", "url": "http://127.0.0.1:8931/mcp",
                "timeout_ms": 120_000,
            })
        servers.extend(_copy_servers(assets))
        if context.get("browser_auth_dataset"):
            # 尚未返回 PreparedRuntime 的绑定失败也必须留下本次代次的唯一清理路径。
            private_dir = (RUNTIME_ROOT / thread_id / ".private" / partial.__dict__[_BROWSER_PRIVATE_GENERATION])
            private_dir.mkdir(parents=True, exist_ok=True)
            register_browser_secret_file(partial, str(private_dir / "playwright-secrets.env"))
            playwright = next((server for server in servers if server.get("name") == "playwright"), None)
            if playwright is None or playwright.get("transport") != "stdio":
                raise ValueError("私有浏览器登录必须使用本次运行专属的隔离 Playwright")
            runtime_dir = (RUNTIME_ROOT / thread_id).resolve()
            if not runtime_dir.is_relative_to(RUNTIME_ROOT.resolve()):
                raise ValueError("私有浏览器登录运行目录无效")
            path_value, sensitive_values = await _browser_secret_bindings(
                context, thread_id, partial.__dict__[_BROWSER_PRIVATE_GENERATION], partial,
            )
            playwright.setdefault("_runtime_env", {}).update(path_value)
            partial.__dict__[_BROWSER_SECRET_VALUES] = sensitive_values
            playwright["disabled_tools"] = sorted(set(
                playwright.get("disabled_tools") or []
            ) | set(_BROWSER_UNSAFE_TOOLS))
        platform = _platform_server(assets, enable_rag)
        if platform:
            servers.insert(0, platform)
        servers.extend(_cli_servers(assets, capabilities, thread_id))
        names = [server["name"] for server in servers]
        if len(names) != len(set(names)):
            raise ValueError(f"dsh MCP serverName 重复: {names}")
        for server in servers:
            if server["name"] == assets.biz_mcp_server_name and server.get("transport") == "stdio":
                # 原工具进程是本次 run 专属，直接注入实际上下文；不要用空占位覆盖它。
                server["_runtime_env"].update({
                    "TESTLAB_AGENT_SLUG": assets.agent_slug,
                    "TESTLAB_THREAD_ID": thread_id,
                    **{f"TESTLAB_{key.upper()}": value for key, value in context.items()},
                })
                if assets.workspace_ws_root is not None:
                    server["_runtime_env"]["TESTLAB_WORKSPACE_ROOT"] = str(
                        assets.workspace_ws_root.resolve()
                    )
        parent_env, signature = _isolate_server_environments(servers)
        result = PreparedRuntime(
            servers, parent_env, skills_dirs, context, signature,
            capabilities=capabilities,
        )
        for private_key in (_BROWSER_SECRET_VALUES, _BROWSER_PRIVATE_GENERATION):
            result.__dict__[private_key] = partial.__dict__[private_key]
        return result
    except BaseException:
        # No executor has started yet, so no browser child owns this file.
        # The model_payload keys are never populated with the raw values;
        # the path is parameterized and never logged or sent to the model.
        cleanup_browser_secret_files(RUNTIME_ROOT / thread_id, partial)
        raise


def _bound_browserskill_server(server: dict, runtime_context: dict | None = None) -> dict:
    """Keep the real bsk MCP, but initialize every new session with its profile.

    bsk 0.4.2 exposes ``--browser`` on ``session start``, not on ``mcp``.
    Therefore environment variables alone are not an instance binding. The
    standard-library proxy preserves MCP initialization and injects only that
    selector into session-start calls; no secrets, tabs or admin settings pass
    through this configuration.
    """
    if server.get("transport") != "stdio" or not server.get("command"):
        return server
    command = Path(str(server["command"]).replace("\\", "/")).name.casefold()
    if command not in {"bsk", "bsk.exe", "bsk.cmd"}:
        return server
    if list(server.get("args") or []) != ["mcp"]:
        raise ValueError("共享 Chrome 的 BrowserSkill 注册命令必须是 bsk mcp")
    allocation = browser_allocation()
    context = runtime_context or {}
    if context.get("TESTLAB_WEB_BSK_INSTANCE_ID", allocation["TESTLAB_WEB_BSK_INSTANCE_ID"]) != allocation["TESTLAB_WEB_BSK_INSTANCE_ID"]:
        raise ValueError("运行指定的 BrowserSkill 实例不属于平台共享测试 Chrome")
    result = dict(server)
    result.update({
        "command": (__import__("sys").executable),
        "args": [str(REPO_ROOT / "scripts" / "bsk_shared_mcp.py"),
                 "--bsk", str(server["command"])],
        "cwd": server.get("cwd") or str(REPO_ROOT),
        "_runtime_env": {
            **dict(server.get("env") or server.get("_runtime_env") or {}),
            **allocation, "BSK_AUTO_START": "0",
        },
    })
    return result


def _isolated_playwright_server(
    server: dict, *, headed: bool = False, runtime_context: dict | None = None,
) -> dict:
    """Attach to the managed Chrome in headful runs; keep legacy headless isolation.

    The MCP child has its own session/tab, while CDP removes browser ownership
    from the run. Therefore the DSH job must not close the externally managed
    Chrome. Connection failure is fatal rather than a hidden isolated launch.
    """
    if server.get("transport") != "streamable_http" or not server.get("command"):
        return server
    args = [str(arg) for arg in server.get("args") or []]
    if not any(
        "@playwright/mcp" in arg or "playwright" in Path(arg).name.lower()
        for arg in args
    ):
        return server
    url = str(server.get("url") or "")
    if not url.startswith(("http://127.0.0.1:", "http://localhost:")):
        return server
    listener_flags = {"--port", "--host", "--allowed-hosts", "--allowed-origins"}
    args_without_listener: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
            continue
        if arg in listener_flags:
            skip = True
            continue
        if arg.startswith(tuple(f"{flag}=" for flag in listener_flags)):
            continue
        if arg == "--isolated":
            continue
        if headed and (arg == "--headless" or arg.startswith("--headless=")):
            continue
        if arg in {"--user-data-dir", "--cdp-endpoint", "--extension", "--browser"}:
            # These options always take a separate value: consume both, and
            # never leave an executable/profile path behind as a new flag.
            skip = True
            if not headed:
                raise ValueError("无头 Playwright 不得接管现有浏览器或用户目录")
            continue
        if arg.startswith(("--user-data-dir=", "--cdp-endpoint=", "--extension=", "--browser=")):
            if not headed:
                raise ValueError("无头 Playwright 的连接配置只能由平台生成")
            continue
        args_without_listener.append(arg)
    # Chromium's Windows sandbox and this run's containing Windows Job both
    # impose process/job restrictions. Verified with both Chrome and Chromium:
    # their sandboxed launch exits 0x80000003 in this Job, but works without it.
    # Keep the run-owned OS Job and isolated profile; only disable Chromium's
    # nested process sandbox on Windows. Do not apply this to shared MCP servers
    # or expose this browser as a general-purpose unrestricted browsing surface.
    if headed:
        from deeptutor.testlab_backend.agents.web_mcp.shared_browser import browser_allocation

        browser_env = browser_allocation()
        args_without_listener.extend(["--cdp-endpoint", browser_env["TESTLAB_WEB_CDP_ENDPOINT"]])
        isolated = dict(server)
        isolated.update({
            "transport": "stdio", "cwd": server.get("cwd") or str(REPO_ROOT),
            "args": [*args_without_listener, "--ignore-https-errors"],
            "url": None,
            "_runtime_env": {**dict(server.get("env") or server.get("_runtime_env") or {}), **browser_env},
        })
        if context := runtime_context:
            isolated["_runtime_env"].update({
                key: str(value) for key, value in context.items()
                if key.startswith("TESTLAB_WEB_")
            })
        return isolated
    arguments = [*args_without_listener, "--isolated", "--ignore-https-errors"]
    if os.name == "nt" and "--no-sandbox" not in arguments:
        arguments.append("--no-sandbox")
    isolated = dict(server)
    isolated.update({
        "transport": "stdio",
        "cwd": server.get("cwd") or str(REPO_ROOT),
        # The existing pytest framework already uses ignore_https_errors for
        # this internal certificate environment; do not loosen HTTP elsewhere.
        "args": arguments,
        "url": None,
    })
    return isolated


async def resolve_bound_mcp_assets(
    assets: DshAgentAssets, runtime_context: Optional[dict[str, str]] = None,
) -> tuple[DshAgentAssets, bool]:
    """每 run 重新读取原 MCP 真源；原工具、外部 MCP 与内置 RAG 分别处理。"""
    if not assets.inherit_mcp_bindings:
        return assets, False
    from deeptutor.testlab_backend.agents.tools.mcp_plugins import (
        _maybe_self_heal,
        get_bound_mcp_servers,
    )

    if assets.agent_slug == "web_agent":
        from deeptutor.testlab_backend.agents.web_mcp.browser_execution import ensure_headful_prerequisites
        context = {"configurable": dict(runtime_context or {})}
        await ensure_headful_prerequisites(assets.agent_slug, context)

    servers = await get_bound_mcp_servers(assets.agent_slug)
    dynamic: list[dict] = []
    rag_enabled = False
    static_by_name = {server.get("name"): server for server in _copy_servers(assets)}
    # 基座直连 LightRAG 的 agent(api/chat/testcase_generator_agent)在自己的 native stack
    # 已经有 RAGMiddleware + PLATFORM_KB_TOOLS["rag"],dsh 链路应等价看待;
    # 不再要求用户必须在 MCP 服务库额外挂一份 rag/LightRAG MCP。这条等价规则与
    # dsh_driver_generic._scoped_rag_context 中允许 native-RAG agent 一致。
    if assets.agent_slug in ("api_agent", "chat_agent", "testcase_generator_agent"):
        from deeptutor.testlab_backend.agents.tools.mcp_plugins import _default_kb_name
        if _default_kb_name():
            rag_enabled = True
    for server in servers:
        if server.slug == "rag":
            rag_enabled = True
            continue
        if server.transport not in ("stdio", "streamable_http"):
            logger.warning("dsh 暂不支持 MCP transport=%s，服务=%s 未挂载",
                           server.transport, server.slug)
            continue
        # The registry is the source of truth. Legacy per-asset stdio defaults
        # only fill omitted values and never leak across different services.
        static_server = static_by_name.get(server.slug) or {}
        if server.transport == "stdio":
            static_environment = _dynamic_env([{
                **static_server, "name": server.slug, "transport": "stdio",
            }]) if static_server else {}
            environment = {
                **static_environment,
                **_dynamic_env([{
                    "name": server.slug, "transport": "stdio",
                    "env": dict(server.env or {}), "headers": {},
                }]),
            }
        else:
            environment = _dynamic_env([{
                "name": server.slug, "transport": server.transport,
                "env": {}, "headers": dict(server.headers or {}),
            }])
        if server.transport == "streamable_http":
            await _maybe_self_heal(server)
        dynamic.append({
            "name": server.slug,
            "transport": server.transport,
            "url": server.url,
            "command": server.command,
            "args": list(server.args or []),
            **({"_runtime_env": environment} if server.transport == "stdio" else {}),
            # 基座 mcp.json 投影为 SimpleNamespace，当前没有 cwd 字段。
            # 默认仓库根目录与原 stdio MCP 的工作目录契约一致；显式 cwd 优先。
            "cwd": getattr(server, "cwd", None) or str(REPO_ROOT),
            "headers": dict(server.headers or {}),
            "timeout_ms": int(server.tool_timeout_seconds or 120) * 1000,
            "enabled_tools": list(server.enabled_tools or []),
            "disabled_tools": list(server.disabled_tools or []),
        })
    if any(name in {server.slug for server in servers}
           for name in (assets.biz_mcp_server_name, "testlab_platform")):
        raise ValueError("外部 MCP 注册表使用了内置 testlab 保留名称")
    dynamic_names = {server["name"] for server in dynamic}
    static = [server for server in _copy_servers(assets) if server.get("name") not in dynamic_names]
    headed = (runtime_context or {}).get(_BROWSER_EXECUTION_MODE) == _VISIBLE_BROWSER_MODE
    dynamic = [
        _isolated_playwright_server(server, headed=headed, runtime_context=runtime_context) if server["name"] == "playwright"
        else _bound_browserskill_server(server, runtime_context)
        if headed and server["name"] in ("browserskill", "bsk")
        else server for server in dynamic
    ]
    return replace(assets, extra_mcp_servers=[*static, *dynamic],
                   enable_playwright_mcp=False), rag_enabled


def _dynamic_env(servers: list[dict]) -> dict[str, str]:
    """密钥只放子进程环境，不写入 patch 或派生提示词。"""
    result: dict[str, str] = {}
    for server in servers:
        slug = str(server.get("name", "extra"))
        server.setdefault("transport", "stdio" if "command" in server else "streamable_http")
        env = server.get("_runtime_env")
        if env is not None:
            result.update(env)
            continue
        values = dict(server.get("env") or {}) if server["transport"] == "stdio" else server.get("headers") or {}
        for name, value in values.items():
            # stdio isolation comes from the per-service binding filename and
            # signature; renaming the child's own keys breaks its native API.
            var = name if server["transport"] == "stdio" else _env_name(slug, name)
            result[var] = str(value)
            if server["transport"] == "stdio":
                server.setdefault("_runtime_env", {})[var] = str(value)
            else:
                server.setdefault("headers", {})[name] = "${" + var + "}"
    result.update(_server_env_values(servers))
    return result


def _mcp_env_preload_script() -> str:
    """Evaluate only the environment belonging to each MCP plugin instance.

    A configuration signature covers the whole run, not one stdio server.  Every
    MCP plugin sees the same process environment. Service selection therefore
    belongs to each expression, not to a shared or per-child global marker.
    """
    return """'use strict';
const fs = require('node:fs');
const signatureEntry = Object.keys(process.env).find(
  (name) => name.replace(/_/g, '').toUpperCase() === 'TESTLABDSHMCPCONFIG'
);
const signature = signatureEntry ? process.env[signatureEntry] : '';
const bindingDirEntry = Object.keys(process.env).find(
  (name) => name.replace(/_/g, '').toUpperCase() === 'TESTLABDSHMCPBINDINGDIR'
);
const bindingDir = bindingDirEntry ? process.env[bindingDirEntry] : '';
if (!signature || !bindingDir) throw new Error('testlab MCP environment lacks its signature or binding directory');
const bindings = new Map();
globalThis.__testlabEnv = (server, name) => {
  if (typeof server !== 'string' || !/^[A-Za-z0-9_-]{1,32}$/.test(server)
      || typeof name !== 'string' || !/^[A-Za-z_][A-Za-z0-9_]*$/.test(name)) {
    throw new Error('testlab MCP environment received an invalid service or variable name');
  }
  if (!bindings.has(server)) {
    const path = require('node:path').join(bindingDir, server + '.json');
    const value = JSON.parse(fs.readFileSync(path, 'utf8'));
    if (!value || value.__signature !== signature || value.__server !== server) {
      throw new Error('testlab MCP environment binding does not belong to ' + server);
    }
    bindings.set(server, value);
  }
  const value = bindings.get(server);
  return Object.hasOwn(value, name) && typeof value[name] === 'string' ? value[name] : '';
};
// Life-cycle audit hook: append a single JSONL line per phase so we can prove
// after the fact that `testlab-tool-guard.apply()` actually ran inside the dsh
// Agent process — not merely that the JS file could be imported in isolation.
// The binding directory is freshly generated for every run, so the file belongs
// exclusively to this validation instance. Writing is best-effort: a failure
// here must never break plugin init.
const heartbeatPath = require('node:path').join(bindingDir, 'guard-heartbeat.jsonl');
globalThis.__testlabGuardHeartbeat = (phase, extra) => {
  try {
    fs.appendFileSync(
      heartbeatPath,
      JSON.stringify({ ts: new Date().toISOString(), phase, pid: process.pid, ...(extra || {}) }) + '\\n',
      'utf8',
    );
  } catch (_) { /* best-effort; never block guard init */ }
};
"""


def _isolate_server_environments(servers: list[dict]) -> tuple[dict[str, str], str]:
    """Per-server env bindings, referenced only by non-secret file paths."""
    import hashlib
    import json
    from uuid import uuid4

    token = uuid4().hex
    signature_material = {
        server["name"]: {
            "transport": server.get("transport"),
            "command": server.get("command"),
            "args": server.get("args"),
            "cwd": server.get("cwd"),
            "url": server.get("url"),
            "env": {key: str(value) for key, value in (server.get("_runtime_env") or {}).items()},
        }
        for server in servers
    }
    signature = hashlib.sha256(json.dumps(
        signature_material, sort_keys=True, ensure_ascii=False,
    ).encode("utf-8")).hexdigest()
    if len({server.get("name") for server in servers}) != len(servers):
        raise ValueError("每个 dsh MCP 服务必须有唯一名称，无法隔离子进程环境")
    # One opaque run ID keeps unrelated stdio plugins from enumerating bindings.
    binding_dir = RUNTIME_ROOT / "env-files" / token
    binding_dir.mkdir(parents=True, exist_ok=True)
    # Do not place settings or credentials in parent env values.  The env-file
    # directory is private per run; every lookup supplies its own service name.
    parent: dict[str, str] = {
        "TESTLAB_DSH_MCP_CONFIG": signature,
        # Plugins are imported concurrently. A global/per-plugin child marker
        # cannot identify their config evaluation: every lookup names its own
        # service and is checked against the signed run-local binding file.
        "TESTLAB_DSH_MCP_BINDING_DIR": str(binding_dir),
    }
    for server in servers:
        runtime_env = (server.get("_runtime_env") or {}) if server.get("transport") == "stdio" else {}
        if not runtime_env:
            continue
        name = str(server["name"])
        # Each plugin ID owns its own binding path and signature marker.
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", name):
            raise ValueError(f"stdio MCP 环境绑定的服务名非法: {name!r}")
        server_path = binding_dir / f"{name}.json"
        server_path.touch(mode=0o600, exist_ok=False)
        server_path.write_text(json.dumps({
            "__signature": signature, "__server": name, **runtime_env,
        }, ensure_ascii=False), encoding="utf-8")
        server["_child_env_js"] = {
            variable: f"__testlabEnv({name!r}, {variable!r})"
            for variable in runtime_env
        }
    return parent, signature


async def render_patch_yml_for_assets(
    assets: DshAgentAssets,
    thread_id: str,
    project_id: Optional[str] = None,
    user_id: Optional[str] = None,
    playwright_mcp_url: str = "http://127.0.0.1:8931/mcp",
    runtime_context: Optional[dict[str, str]] = None,
    model_override: Optional[dict[str, str]] = None,
    enable_rag: bool = False,
    prepared: Optional[PreparedRuntime] = None,
) -> Path:
    target_dir = RUNTIME_ROOT / thread_id
    target_dir.mkdir(parents=True, exist_ok=True)
    context = runtime_context or {"project_identifier": project_id or "", "folder_id": "",
                                 "user_id": user_id or "", "project_id": ""}
    prompt_path = assets.derived_prompt_path(thread_id)
    prompt_path.write_text(
        build_derived_prompt(assets, thread_id, context, enable_rag,
                             skills_dirs=prepared.skills_dirs if prepared else None), encoding="utf-8"
    )
    model = dict(model_override) if model_override else {}
    # 与 baseURL 同源：与 _platform_settings.llm_api_base 一致地优先取 _platform_settings.llm_model。
    model_name = (
        model.get("llm_model")
        or assets.kimi_model
        or _platform_settings.llm_model
        or "Kimi-K3"
    )
    # baseURL 必须与凭据同源：
    # 1) 显式 model_override  >  2) 显式 assets.kimi_base_url  >  3) 平台 llm_api_base
    # 最后才回退到 KIMI_BASE_URL 环境变量或硬编码生产网关。
    # KIMI_K3_API_KEY 取自 _platform_settings.llm_api_key，自然应当优先用同源的
    # _platform_settings.llm_api_base，否则会把测试内网网关的 key 打到生产网关 401。
    base_url = model.get("llm_api_base") or assets.kimi_base_url or _platform_settings.llm_api_base or os.environ.get(
        "KIMI_BASE_URL", KIMI_BASE_URL_DEFAULT
    )
    patch: list[dict[str, Any]] = [
        {"id": "system-prompt", "config": {"personaPrefixFile": prompt_path.as_posix()}},
        {"id": "agent-default-model", "config": {"provider": "kimi-gw", "model": model_name}},
        {"id": "llm-pi-ai", "name": "@deepseek-ai/dsh-llm-pi-ai", "config": {
            "providers": {"kimi-gw": {
                "displayName": f"testlab {assets.agent_slug}",
                "apiKeyEnv": "TESTLAB_LLM_API_KEY" if model else "KIMI_K3_API_KEY",
                "api": "openai-completions", "baseURL": base_url,
                "retryPolicy": {"mode": "normal", "maxRetries": 3},
                "models": [{"id": model_name, "name": model_name, "contextWindow": 200000}],
            }},
        }},
    ]
    skills = [str(path.resolve().as_posix()) for path in (prepared.skills_dirs if prepared else assets.skills_dirs) if path.exists()]
    if skills:
        patch.append({"id": "skill-filesystem", "config": {
            "customSkillDirs": skills, "includeDefaultRoots": False, "watch": False,
        }})
    if prepared is None:
        # The same prepared view must feed prompt, tools, child env and guards.
        # No synchronous fallback that loses the async account resolution.
        prepared = await prepare_runtime_config(assets, enable_rag, context, thread_id)
    for server in prepared.servers:
        if server.get("_runtime_env") and "_child_env_js" not in server:
            raise RuntimeError("stdio 子进程缺少绑定到本服务的隔离环境表达式")
    servers = prepared.servers
    env_path = target_dir / "mcp-env.cjs"
    env_path.write_text(_mcp_env_preload_script(), encoding="utf-8")
    for server in servers:
        patch.append(_mcp_entry(server))
    patch.extend([
        # 把 dsh 自带 shell/edit/fs 工具从插件注册表里整颗摘掉——sandbox-policy
        # read-only 只锁文件写,模型仍能 spawn pwsh/bash 子进程(stderr GBK bytes 乱码穿透)
        # 或经 tool-edit_file 绕开 save_web_test_*。从 plugin id 层面摘除后,工具目录
        # 根本不存在这些名字,模型无从调用。等价于 dsh_runtime_patch.py web_agent 段同款。
        {"id": "tool-pwsh", "disabled": True},
        {"id": "tool-bash", "disabled": True},
        {"id": "tool-edit_file", "disabled": True},
        {"id": "tool-fs", "disabled": True},
        {"id": "sandbox-policy", "config": {"mode": "read-only",
                                            "workspaceRoot": target_dir.as_posix()}},
        {"id": "repeat-tool-reminder", "config": {
            "thresholds": assets.repeat_thresholds, "argumentsPreviewChars": 500,
        }},
    ])
    if assets.enable_tool_guards:
        patch.append({"insert": [{"id": "testlab-tool-guard", "name": GUARD_PLUGIN.as_posix(),
                                  "config": _guard_payload_for_assets(assets)}]})
    path = assets.patch_path(thread_id)
    path.write_text(yaml.dump(patch, Dumper=_Dumper, allow_unicode=True, sort_keys=False),
                    encoding="utf-8")
    logger.info("[dsh-assets] %s prompt=%d chars skills=%d mcp=%d override=%s",
                thread_id, prompt_path.stat().st_size, len(skills), len(servers), bool(model))
    return path


async def build_runtime_env_for_assets(
    assets: DshAgentAssets,
    thread_id: str,
    project_id: Optional[str] = None,
    user_id: Optional[str] = None,
    runtime_context: Optional[dict[str, str]] = None,
    model_override: Optional[dict[str, str]] = None,
    enable_rag: bool = False,
    prepared: Optional[PreparedRuntime] = None,
) -> dict[str, str]:
    context = runtime_context or {"project_identifier": project_id or "", "folder_id": "",
                                 "user_id": user_id or "", "project_id": ""}
    prepared = prepared or await prepare_runtime_config(assets, enable_rag, context, thread_id)
    runtime_env = prepared.env
    if prepared.runtime_context != {key: str(context.get(key, "")) for key in prepared.runtime_context}:
        raise ValueError("prepared runtime 与当前 run 的用户/项目上下文不一致")
    env = {
        "TESTLAB_AGENT_SLUG": assets.agent_slug, "TESTLAB_THREAD_ID": thread_id,
        "TESTLAB_PROJECT_ID": context.get("project_id", ""),
        "TESTLAB_PROJECT_IDENTIFIER": context.get("project_identifier", ""),
        "TESTLAB_FOLDER_ID": context.get("folder_id", ""),
        "TESTLAB_USER_ID": context.get("user_id", ""),
        **runtime_env,
    }
    if model_override:
        env["TESTLAB_LLM_API_KEY"] = model_override["llm_api_key"]
    elif not os.environ.get("KIMI_K3_API_KEY"):
        # The dsh parent owns model authentication. Stdio servers use their
        # separately signed bindings, so this credential never enters them.
        env["KIMI_K3_API_KEY"] = _platform_settings.llm_api_key or ""
    return env
