"""将原 testlab agent 能力传给 dsh，不维护提示词/工具清单的静态副本。

原生 LangGraph 运行仍由 agent.py 负责；本模块只负责 dsh 的现场翻译。
动态 MCP 真源是 mcp.json（经 mcp_plugins 的 agents 过滤），不是旧 PG 表。
普通文件工具保持 read-only；长期记忆通过 testlab_platform MCP 单文件编辑。
"""
from __future__ import annotations

import json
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
SKILL_EVOLVER_TOOL_BRIDGE = REPO_ROOT / "deeptutor" / "testlab_backend" / "agents" / "mcp" / "skill_evolver_mcp.py"
SKILL_EVOLVER_SOURCE = REPO_ROOT / "deeptutor" / "testlab_backend" / "assets" / "skills"
_BROWSER_EXECUTION_MODE = "web_execution_mode"
_VISIBLE_BROWSER_MODE = "headful"
_SECRET_FIELD_NAMES = set(SECRET_ALIASES)
_SECRET_ALIASES = SECRET_ALIASES
_BROWSER_SECRET_VALUES = "_browser_sensitive_values"
_BROWSER_AUTH_FIELDS = {"password", "passwd", "pwd", "密码"}
_BROWSER_PRIVATE_GENERATION = "_browser_private_generation"
_DSH_LEARNING_LOOP_RULE = LEARNING_LOOP_RULE.replace(
    "若是现有技能范畴,用 `edit_file` 更新对应 `/skills/*/SKILL.md`",
    "若是现有技能范畴,通过受控 `mcp__skill_evolver__stage_skill_proposal` 生成候选；"
    "禁止直接修改 live `/skills/*/SKILL.md`",
)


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
from deeptutor.testlab_backend.provider.agent_contracts import TrustedJsExpression

_Dumper.add_multi_representer(
    TrustedJsExpression,
    lambda dumper, value: dumper.represent_scalar("tag:yaml.org,2002:js", str(value)),
)


def _env_name(slug: str, name: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_]", "_", f"{slug}_{name}").upper()
    return f"TESTLAB_BOUND_{safe}"


@dataclass(frozen=True)
class DshRunControl:
    """可信后端构造的单次运行控制；不接受模型 metadata 中的路径。"""

    origin: str = "production"
    skill_variant: str = "live"
    learning_enabled: bool = True
    use_business_tools: bool = True
    # Empty retains the production registry. Evaluation entries use the raw
    # "server__tool" spelling, never a model-visible fully-qualified alias.
    # Repeated entries select tools on one server without broadening its scope.
    business_mcp_allowlist: tuple[str, ...] = ()
    # 快照根下保持原技能 group 目录名，例如 <root>/chat、<root>/web_mcp。
    skills_snapshot_root: Optional[Path] = None
    # 仅供可信后端回放注入隔离主目录和工作区；普通生产保持 None。
    session_home: Optional[Path] = None
    workspace_root: Optional[Path] = None
    # Only a trusted backend may bind an API execution target. It is never read
    # from user text, request metadata or a chosen base_url.
    api_binding_file: Optional[Path] = None
    app_binding_file: Optional[Path] = None
    infra_binding_file: Optional[Path] = None
    perf_binding_file: Optional[Path] = None
    scheduler_binding_file: Optional[Path] = None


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
    extra_patch_rows: list[dict] = field(default_factory=list)
    replace_testcase_crud: bool = False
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

    def derived_prompt_path(self, thread_id: str, execution_root: Optional[Path] = None) -> Path:
        root = execution_root if execution_root is not None else RUNTIME_ROOT / thread_id
        return root / "agent_prompt.txt"

    def patch_path(self, thread_id: str, execution_root: Optional[Path] = None) -> Path:
        root = execution_root if execution_root is not None else RUNTIME_ROOT / thread_id
        return root / "cordis.patch.yml"


def _guard_payload_for_assets(
    assets: DshAgentAssets, runtime_context: dict | None = None,
) -> dict[str, int | bool]:
    """数量兜底与 Web 浏览器选择；未绑定 BrowserSkill 时保留互补入口。"""
    payload: dict[str, int | bool] = {"maxCallsPerTurn": assets.max_calls_per_turn}
    if assets.agent_slug == "web_agent" and any(
        server.get("name") in {"browserskill", "bsk"} for server in _copy_servers(assets)
    ):
        payload["requireBrowserSkillFirst"] = True
        # Both exploration and protected form values stay in the BrowserSkill
        # proxy. No second browser participates in the login workflow.
    return payload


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


def _platform_prompt(
    assets: DshAgentAssets, enable_rag: bool,
    _runtime_context: Optional[dict[str, str]] = None, code_edit_enabled: bool = True,
) -> str:
    _runtime_context = _runtime_context or {}
    lines = ["", "## dsh 能力适配（与原 agent 同源）", ""]
    if code_edit_enabled:
        lines.append(
            "你可以修复当前模块的代码：先 `mcp__testlab_platform__code_edit_scope` 查看范围，"
            "再 `mcp__testlab_platform__code_read_file` 读取目标，修改已有文件必须用 "
            "`mcp__testlab_platform__code_edit_file` 唯一匹配替换；新文件用 "
            "`mcp__testlab_platform__code_create_file`，禁止覆盖已有文件。这些工具使用 "
            "`code_edit_scope` 返回的项目相对路径或范围根内的短路径。"
            "例如 web_agent 的 `backend/workspace/webtest/conftest.py` 与 `deeptutor/testlab_backend/services/webtest_workspace.py`。用户授权的是模块代码，"
            "不得扩大范围、写凭据或其他模块；通用 shell/edit_file 仍禁用。修改后说明验证结果，不能只给建议。"
        )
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
    api_candidate = _runtime_context.get("api_execution_candidate")
    if assets.agent_slug == "api_agent" and _runtime_context.get("api_execution_bound") is True and isinstance(api_candidate, dict):
        lines.append(
            "本轮只能执行 Host 已批准的场景，不得从自然语言猜测新资源。调用原 "
            "`mcp__testlab_api__execute_scenario` 时，必须原样传入 "
            f"`scenario_id=\"{api_candidate['scenario_id']}\"`、`base_url=\"{api_candidate['base_url']}\"`，"
            "不得以空 base_url 或其他环境地址替代。`variables` 仅使用当前用户明确要求且不新增密钥的运行变量。"
        )
    if assets.agent_slug == "infra_agent" and _runtime_context.get("infra_execution_bound") is True:
        lines.append(
            "本轮已绑定一个项目的只读 SQLite 目标。调用原 `mcp__testlab_infra__run_sql_query` 时，"
            f"原样传入 `project_identifier=\"{_runtime_context.get('project_identifier')}\"` 和 "
            f"`target_name=\"{_runtime_context.get('infra_target_name')}\"`，只允许明确的 SELECT/EXPLAIN 与 `write=false`。"
            "不得换目标、不得写入、不得通过自然语言指定其他数据库文件。"
        )
    if assets.agent_slug == "android_agent" and _runtime_context.get("android_execution_bound") is True:
        lines.append(
            "本轮已绑定一个数据库 Android 场景。执行时调用原 `mcp__testlab_android__execute_android_scenario`，"
            f"原样传入 `project_identifier=\"{_runtime_context.get('project_identifier')}\"`、`scenario_id=\"{_runtime_context.get('scenario_id')}\"`"
            f"以及已授权的 `device_id=\"{_runtime_context.get('device_id')}\"`。"
            "不要把附件对象名当本地文件路径，不要调用低层脚本工具绕过父运行；最终只以 AndroidTestRun 的状态与真实用例计数汇报。"
        )
    if assets.agent_slug == "scheduler_agent" and _runtime_context.get("scheduler_execution_bound") is True:
        lines.append(
            "本轮 Host 仅批准立即执行下述已有任务；不得将用户自然语言中的其他任务 ID 当作替代授权。"
            f"调用原 `mcp__testlab_scheduler__run_task_now` 时，原样传入 `project_identifier=\"{_runtime_context.get('project_identifier')}\"`、"
            f"`task_id=\"{_runtime_context.get('schedule_id')}\"`。工具返回的‘已触发’不等于执行已通过，"
            "最终只以原 `mcp__testlab_scheduler__list_task_runs` 查询到的 ScheduledTaskRun 状态与 summary 为准。"
            "禁止按运行时长终止实际测试进程。"
        )
    if assets.agent_slug == "web_agent":
        if _runtime_context.get(_BROWSER_EXECUTION_MODE) == _VISIBLE_BROWSER_MODE:
            lines.append(
                "本次由 BrowserSkill 优先探索，Playwright 仅在通道级不可用时互补。"
                "在同一个 BrowserSkill 会话内完成导航、sync、登录核验和探索；不让另一类工具接管登录，"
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
        else:
            lines.append(
                "本次未绑定 browser_auth_dataset：不要假定 TESTLAB_DATA_* 可用或猜账号。"
                "先复用专用 profile 的有效登录态；若需登录，必须通过可信场景/数据入口唯一确定绑定，否则明确报告缺口。"
            )
        lines.append(
            "账号密码由可信后端解析，禁止查询、猜测或输出真实值。已有登录态先复用；需要登录时，"
            "在当前 BrowserSkill 会话把 TESTLAB_DATA_USERNAME 和 TESTLAB_DATA_PASSWORD 作为 fill 的 value，"
            "由代理进程私密替换。不要把别名提交给业务接口、写入正式脚本或切换到另一浏览器。"
            "登录成功后必须 sync 检查实际业务内容、URL 与角色；验证码、OTP 或安全确认明确停下报告。"
            "不得回显密码、Cookie、Token 或读取环境。"
            "正式脚本继续 runtime_get 并在登录场景标明 FLOW=token_factory 时复用 "
            "utils.auth_state.TOKEN_FACTORY_LOGIN + cached_login_state。"
        )
    return "\n".join(lines)


def build_derived_prompt(
    assets: DshAgentAssets,
    thread_id: str,
    runtime_context: Optional[dict[str, str]] = None,
    enable_rag: bool = False,
    skills_dirs: Optional[list[Path]] = None,
    learning_enabled: bool = True, code_edit_enabled: bool = True,
) -> str:
    """派生自原提示词；skills_dirs 已由调用方按原启停开关和规则声明过滤。"""
    base = assets.base_prompt().replace(LEARNING_LOOP_RULE, _DSH_LEARNING_LOOP_RULE)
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
    if learning_enabled and _DSH_LEARNING_LOOP_RULE not in base:
        parts.append("## 长期记忆与学习闭环\n\n" + _DSH_LEARNING_LOOP_RULE)
    if learning_enabled and SELF_EVOLUTION_RULE not in base:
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
    parts.append(_platform_prompt(assets, enable_rag, runtime_context, code_edit_enabled))
    if runtime_context is not None:
        parts.append(build_runtime_context_prompt(runtime_context))
    return "\n\n".join(part for part in parts if part.strip())


def _safe_mirror_segment(value: str, label: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", value):
        raise ValueError(f"{label} 必须是安全的目录名单段: {value!r}")
    return value


def _copy_skill_path(path: Path) -> str:
    """Support legal Windows long paths without trimming reference documents."""
    resolved = str(path.resolve())
    if os.name == "nt" and not resolved.startswith("\\\\?\\"):
        return "\\\\?\\" + resolved
    return resolved


def _enabled_skills_dirs(
    assets: DshAgentAssets,
    execution_root: Path,
    *,
    use_live_registry: bool = True,
) -> list[Path]:
    """复制到 execution 私有镜像；快照只使用自身的启停状态。"""
    import shutil
    from deeptutor.testlab_backend.services.skill_registry import read_disabled_names

    mirrored: list[Path] = []
    agent_slug = _safe_mirror_segment(assets.agent_slug, "agent_slug")
    for source_index, directory in enumerate(assets.skills_dirs):
        skills = {"plain": [], "nested": []}
        disabled: set[str] = set()
        if use_live_registry:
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
        safe_group = _safe_mirror_segment(directory.name, "skill group")
        target = execution_root / "skill_mirrors" / agent_slug / f"{source_index}-{safe_group}"
        target.mkdir(parents=True, exist_ok=True)
        keep = set()
        for name in sorted(enabled):
            source = (directory / "SKILL.md" if (directory / "SKILL.md").is_file() and name == directory.name
                      else directory / name / "SKILL.md")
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
                            _copy_skill_path(resource), _copy_skill_path(copied),
                            symlinks=False, dirs_exist_ok=True,
                        )
                    else:
                        shutil.copy2(_copy_skill_path(resource), _copy_skill_path(copied))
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
    runtime_env = _tool_bridge_environment()
    # Only this trusted preparation service receives a module-specific write
    # scope. CLI/browser processes and model parameters never choose that scope.
    runtime_env["TESTLAB_ENABLE_CODE_EDIT"] = "1"
    runtime_env["TESTLAB_AGENT_SLUG"] = assets.agent_slug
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


def _skill_evolver_server(agent: str, execution_id: str) -> dict:
    """只在真实 learning run 中暴露当前 Agent 的受控候选工具。"""
    from deeptutor.testlab_backend.services.skill_registry import agent_spec

    spec = agent_spec(agent)
    if spec is None or spec.agent != agent:
        raise ValueError(f"拒绝为未知 Agent 挂载技能学习 MCP: {agent!r}")
    runtime_env = {
        **_tool_bridge_environment(),
        "TESTLAB_EVOLUTION_AGENT": spec.agent,
        "TESTLAB_EVOLUTION_GROUP": spec.group,
        "TESTLAB_EVOLUTION_EXECUTION_ID": execution_id,
    }
    command, arguments = _tool_bridge_command([str(SKILL_EVOLVER_TOOL_BRIDGE)])
    return {
        "name": "skill_evolver", "transport": "stdio", "command": command,
        "args": arguments, "timeout_ms": 120_000,
        "_runtime_env": runtime_env, "_builtin": True,
    }


def _cli_servers(
    assets: DshAgentAssets,
    capabilities: AgentCapabilityView,
    thread_id: str,
    execution_root: Path,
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
        workdir = execution_root / "workspace" / "cli" / app_id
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
    if assets.replace_testcase_crud:
        disabled.update(normalize([
            "testcase_case_lookup", "testcase_case_create", "testcase_case_update",
        ]))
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
    """Materialize only the selected row into the BrowserSkill proxy's private file.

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
        if normalized in {"username", "user", "account", "email", "login_name", "loginname", "手机号", "账号"}:
            alias = "TESTLAB_DATA_USERNAME"
        elif normalized in _BROWSER_AUTH_FIELDS:
            alias = _SECRET_ALIASES[normalized]
        else:
            continue
        if isinstance(value, int):
            value = str(value)
        if not isinstance(value, str) or not value or "\x00" in value or len(value) > 16_384:
            raise ValueError("凭据字段必须是非空文本，且没有 NUL 或异常长度")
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
    # The BrowserSkill proxy reads this exact dotenv file. JSON quoting also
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
        for server in prepared.servers if server.get("name") in {"browserskill", "bsk"}
    }
    paths.discard("")
    if len(paths) != 1:
        raise ValueError("私有浏览器凭据必须只登记至本次运行的 BrowserSkill 子进程")
    if any(
        (server.get("_runtime_env") or {}).get("PLAYWRIGHT_MCP_SECRETS_FILE")
        for server in prepared.servers if server.get("name") not in {"browserskill", "bsk"}
    ):
        raise ValueError("私有浏览器凭据不得暴露给其他 MCP 子进程")
    return paths.pop()


def register_browser_secret_file(prepared: PreparedRuntime, path_value: str) -> None:
    """Record only the generation-owned path before any later preparation IO fails."""
    for server in prepared.servers:
        if server.get("name") not in {"browserskill", "bsk"}:
            continue
        server.setdefault("_runtime_env", {})["PLAYWRIGHT_MCP_SECRETS_FILE"] = str(path_value)
        return
    raise ValueError("私有浏览器凭据只能登记至本次运行的 BrowserSkill 子进程")


def bind_browser_secret_to_server(
    server: dict, secret_env: dict[str, str], prepared: PreparedRuntime,
) -> None:
    """Inject only the path recorded for this exact native BrowserSkill child."""
    path_value = (secret_env or {}).get("PLAYWRIGHT_MCP_SECRETS_FILE")
    if not path_value:
        return
    if not server.get("name"):
        server["name"] = "browserskill"
    if server.get("name") not in {"browserskill", "bsk"} or server.get("transport") != "stdio":
        raise ValueError("原生浏览器私有文件只能交给本次运行的 BrowserSkill stdio 进程")
    if browser_secret_path(prepared) != str(path_value):
        raise ValueError("浏览器私有文件路径与本次运行登记不一致")
    if prepared.servers and prepared.servers[0].get("name") in {"browserskill", "bsk"}:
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
    "perf_llm_agent":            "perf_llm",
    "perf_business_agent":       "perf_business",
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


def _business_mcp_selection(control: DshRunControl) -> dict[str, tuple[str, ...]]:
    """Read only the trusted evaluation control, not request/model metadata."""
    entries = control.business_mcp_allowlist
    if not entries:
        return {}
    if (
        not isinstance(control, DshRunControl)
        or control.origin != "evaluation" or control.learning_enabled is not False
        or not control.use_business_tools or control.session_home is None
        or not isinstance(entries, tuple)
    ):
        raise ValueError("业务工具白名单只用于带独立会话目录的关闭学习隔离评估")
    selected: dict[str, list[str]] = {}
    for entry in entries:
        if not isinstance(entry, str) or not re.fullmatch(
            r"[a-z0-9_]+__[a-z0-9_]+", entry,
        ):
            raise ValueError("业务工具白名单必须使用 server__raw_tool 格式")
        server, tool = entry.split("__", 1)
        selected.setdefault(server, [])
        if tool not in selected[server]:
            selected[server].append(tool)
    return {server: tuple(tools) for server, tools in selected.items()}


def _restrict_business_server(server: dict, tools: tuple[str, ...]) -> dict:
    """Constrain a declared bridge definition; never synthesize a new server."""
    name = str(server.get("name") or "")
    raw = tuple(_raw_mcp_tool_names(name, list(tools)))
    declared = set(_raw_mcp_tool_names(name, [
        str(tool.get("name")) for tool in server.get("_tool_definitions") or []
        if isinstance(tool, dict) and tool.get("name")
    ] or list(server.get("enabled_tools") or [])))
    disabled = set(_raw_mcp_tool_names(
        name, list(server.get("disabled_tools") or []),
    ))
    # An unrestricted external schema cannot prove that it selected a raw tool.
    # The original stdio bridge performs the same check against its real registry.
    if not declared or "*" in declared:
        raise ValueError(f"白名单外部服务器 {name!r} 必须已声明可核验的工具集合")
    unknown = [tool for tool in raw if tool not in declared or tool in disabled]
    if unknown:
        raise ValueError(f"白名单包含 {name!r} 中未知或已禁用的工具: {unknown}")
    return {
        **server, "transport": server.get("transport") or "stdio",
        "enabled_tools": list(raw), "disabled_tools": sorted(disabled),
    }


def _assets_for_run_control(
    assets: DshAgentAssets, control: DshRunControl,
) -> DshAgentAssets:
    selected = _business_mcp_selection(control)
    if selected:
        servers = _copy_servers(assets)
        if len({server.get("name") for server in servers}) != len(servers):
            raise ValueError("业务工具白名单要求静态服务器名称唯一")
        if any(str(server.get("name")) in {
            assets.biz_mcp_server_name, "testlab_platform",
        } for server in servers):
            raise ValueError("内置保留名称不得冒充外部服务器")
        scoped = []
        for server in servers:
            name = str(server.get("name") or "")
            if name in selected:
                scoped.append(_restrict_business_server(server, selected[name]))
        original_tools = selected.get(assets.biz_mcp_server_name, ())
        if original_tools and (
            not assets.biz_mcp_url and not assets.inherit_mcp_bindings
        ):
            raise ValueError("白名单要求的正式业务桥当前未配置")
        if original_tools:
            # Fail closed with the actual sync/async business registry. This
            # runs locally; it neither contacts dynamic MCP nor opens a browser.
            configured = replace(assets, biz_mcp_enabled_tools=list(original_tools))
            allowed, _ = _original_tool_filters(_original_transport(assets.agent_slug), configured)
            unknown = [tool for tool in original_tools if tool not in allowed]
            if unknown:
                raise ValueError(f"白名单包含未知或已禁用的正式桥工具: {unknown}")
        assets = replace(
            assets,
            biz_mcp_enabled_tools=list(original_tools) if original_tools
            else ["__no_business_tool_selected__"],
            extra_mcp_servers=scoped,
            # Only a resolved static definition is eligible above. An implicit
            # legacy URL must not be promoted to a second browser transport.
            enable_playwright_mcp=False,
            skills_dirs=[],
            shared_cli_apps=False,
        )

    if control.skills_snapshot_root is None:
        if control.skill_variant != "live":
            raise ValueError("指定技能变体时必须提供可信的完整快照，禁止回退 live 技能目录")
        return assets
    snapshot_root = Path(control.skills_snapshot_root)
    return replace(
        assets,
        skills_dirs=[snapshot_root / directory.name for directory in assets.skills_dirs],
    )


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
    execution_id: str = ""
    execution_root: Optional[Path] = None
    control: DshRunControl = field(default_factory=DshRunControl)
    learning_active: bool = False


async def prepare_runtime_config(
    assets: DshAgentAssets,
    enable_rag: bool,
    runtime_context: Optional[dict[str, str]] = None,
    thread_id: str = "",
    run_control: Optional[DshRunControl] = None,
) -> PreparedRuntime:
    """同一份 execution 的 MCP、技能、环境和文件供 patch 与 executor 使用。"""
    control = run_control or DshRunControl()
    if not isinstance(control, DshRunControl):
        raise TypeError("dsh run_control 必须由可信后端构造")
    assets = _assets_for_run_control(assets, control)
    from uuid import UUID, uuid4

    execution_uuid = uuid4()
    execution_id = str(UUID(hex=execution_uuid.hex))
    if thread_id and (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", thread_id) or ".." in thread_id):
        raise ValueError("thread_id 必须是安全的单段标识")
    execution_root = RUNTIME_ROOT / thread_id / "executions" / execution_id
    execution_root.mkdir(parents=True, exist_ok=False)
    context = {
        key: str((runtime_context or {}).get(key, ""))
        for key in ("project_id", "project_identifier", "folder_id", "user_id", "kb_name",
                    "browser_auth_dataset", "browser_auth_row", "browser_auth_source",
                    "browser_auth_source_test_id", "browser_auth_flow", "sub_function_id",
                    "TESTLAB_WEB_CDP_ENDPOINT", "TESTLAB_WEB_BROWSER_ROOT",
                    "TESTLAB_WEB_BROWSER_PROFILE_DIR", "TESTLAB_WEB_BSK_INSTANCE_ID",
                    "TESTLAB_DESTRUCTIVE_CONFIRMATION", _BROWSER_EXECUTION_MODE)
    }
    capabilities = (
        await resolve_capability_view(assets.agent_slug, context)
        if assets.shared_cli_apps and control.use_business_tools
        else AgentCapabilityView(agent_slug=assets.agent_slug)
    )
    learning_active = False
    if (
        control.origin == "production"
        and control.skill_variant == "live"
        and control.learning_enabled is not False
    ):
        try:
            from deeptutor.testlab_backend.services.skill_evolution_service import learning_enabled

            learning_active = await learning_enabled(assets.agent_slug)
        except Exception:
            # 学习记录不可成为主对话的单点故障；失败时也不挂元工具或 capture。
            logger.warning(
                "[dsh-assets] 学习策略读取失败，Agent %s 按普通 DSH 运行",
                assets.agent_slug, exc_info=True,
            )
    mirror_assets = (
        replace(assets, skills_dirs=[*assets.skills_dirs, SKILL_EVOLVER_SOURCE])
        if learning_active else assets
    )
    partial = PreparedRuntime(
        [], {}, execution_id=execution_id, execution_root=execution_root,
        control=control, learning_active=learning_active,
    )
    partial.__dict__[_BROWSER_PRIVATE_GENERATION] = execution_uuid.hex
    partial.__dict__[_BROWSER_SECRET_VALUES] = ()
    servers = partial.servers
    # 该镜像只是学习候选的输入视图，不能作为用户正式编辑的可靠来源。
    skills_dirs = _enabled_skills_dirs(
        mirror_assets, execution_root,
        use_live_registry=control.skills_snapshot_root is None,
    )
    try:
        if control.use_business_tools and (assets.biz_mcp_url or assets.inherit_mcp_bindings):
            original = _original_biz_server(assets)
            if original:
                servers.append(original)
        if control.use_business_tools and assets.enable_playwright_mcp:
            servers.append({
                "name": "playwright", "url": "http://127.0.0.1:8931/mcp",
                "timeout_ms": 120_000,
            })
        if control.use_business_tools:
            servers.extend(_copy_servers(assets))
        if learning_active:
            servers.append(_skill_evolver_server(assets.agent_slug, execution_id))
        if context.get("browser_auth_dataset"):
            # 尚未返回 PreparedRuntime 的绑定失败也必须留下本次代次的唯一清理路径。
            private_dir = (RUNTIME_ROOT / thread_id / ".private" / partial.__dict__[_BROWSER_PRIVATE_GENERATION])
            private_dir.mkdir(parents=True, exist_ok=True)
            browserskill = next((server for server in servers if server.get("name") in {"browserskill", "bsk"}), None)
            if browserskill is None or browserskill.get("transport") != "stdio":
                raise ValueError("私有浏览器登录必须使用本次运行专属的 BrowserSkill")
            # The path registry follows this trusted child, not a placeholder
            # server or a second browser. Failed writes clean only this generation.
            partial.servers = [browserskill]
            runtime_dir = (RUNTIME_ROOT / thread_id).resolve()
            if not runtime_dir.is_relative_to(RUNTIME_ROOT.resolve()):
                raise ValueError("私有浏览器登录运行目录无效")
            register_browser_secret_file(partial, str(private_dir / "playwright-secrets.env"))
            path_value, sensitive_values = await _browser_secret_bindings(
                context, thread_id, partial.__dict__[_BROWSER_PRIVATE_GENERATION], partial,
            )
            browserskill.setdefault("_runtime_env", {}).update(path_value)
            partial.__dict__[_BROWSER_SECRET_VALUES] = sensitive_values
        # Candidate/sandbox evaluations cannot mutate the live codebase.
        platform = _platform_server(assets, enable_rag) if control.origin == "production" else None
        if platform:
            servers.insert(0, platform)
        if control.use_business_tools:
            servers.extend(_cli_servers(assets, capabilities, thread_id, execution_root))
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
        parent_env, signature = _isolate_server_environments(
            servers, execution_root=execution_root,
        )
        result = PreparedRuntime(
            servers, parent_env, skills_dirs, context, signature,
            capabilities=capabilities, execution_id=execution_id,
            execution_root=execution_root, control=control,
            learning_active=learning_active,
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


def _lazy_browser_child_environment(values: dict) -> dict[str, str]:
    """Preserve the established source runtime in explicitly scoped children.

    A secrets placeholder must not point to an as-yet nonexistent file.
    bind_browser_secret_to_server() adds the per-run path only when credentials
    actually exist, including in its _child_env_js for sanitized DSH children.
    """
    from deeptutor.runtime.source_python import configure_source_runtime
    env = {key: str(value) for key, value in values.items()}
    configure_source_runtime(env, REPO_ROOT)
    env.pop("PLAYWRIGHT_MCP_SECRETS_FILE", None)
    return env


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
    from deeptutor.testlab_backend.agents.web_mcp.shared_browser import (
        BSK_INSTANCE_ENV, ROOT_ENV, PROFILE_ENV, CDP_ENV,
        browser_root, profile_dir, cdp_endpoint,
    )
    allocation = {
        ROOT_ENV: str(browser_root()), PROFILE_ENV: str(profile_dir()),
        CDP_ENV: cdp_endpoint(), "BSK_AUTO_START": "0",
    }
    context = runtime_context or {}
    # The actual BrowserSkill instance is established by the lazy lease, not
    # by merely loading a profile or an ordinary text task.
    if context.get(BSK_INSTANCE_ENV):
        allocation[BSK_INSTANCE_ENV] = context[BSK_INSTANCE_ENV]
    from deeptutor.runtime.source_python import source_python_command
    command, *arguments = source_python_command(REPO_ROOT, [
        str(REPO_ROOT / "scripts" / "bsk_shared_mcp.py"),
        "--bsk", str(server["command"]),
    ])
    result = dict(server)
    result.update({
        "command": command,
        "args": arguments,
        "cwd": server.get("cwd") or str(REPO_ROOT),
        "_runtime_env": {
            **dict(server.get("env") or server.get("_runtime_env") or {}),
            **allocation, "BSK_AUTO_START": "0",
            "TESTLAB_WEB_EXECUTION_MODE": context.get("web_execution_mode", "headful"),
            "TESTLAB_PROJECT_IDENTIFIER": str(context.get("project_identifier") or ""),
            "TESTLAB_BROWSER_AUTH_DATASET": str(context.get("browser_auth_dataset") or ""),
                "TESTLAB_BROWSER_AUTH_ROW": str(context.get("browser_auth_row") or "0"),
        },
    })
    result["_runtime_env"] = _lazy_browser_child_environment(result["_runtime_env"])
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
        from deeptutor.testlab_backend.agents.web_mcp.shared_browser import (
            ROOT_ENV, PROFILE_ENV, CDP_ENV, browser_root, profile_dir, cdp_endpoint,
        )

        browser_env = {
            ROOT_ENV: str(browser_root()), PROFILE_ENV: str(profile_dir()),
            CDP_ENV: cdp_endpoint(),
        }
        from deeptutor.runtime.source_python import source_python_command
        args_without_listener.extend(["--cdp-endpoint", browser_env["TESTLAB_WEB_CDP_ENDPOINT"]])
        command, *arguments = source_python_command(REPO_ROOT, [
            str(REPO_ROOT / "scripts" / "browser_lazy_mcp.py"), "--",
            str(server["command"]), *args_without_listener, "--ignore-https-errors",
        ])
        isolated = dict(server)
        isolated.update({
            "command": command,
            "transport": "stdio", "cwd": server.get("cwd") or str(REPO_ROOT),
            "args": arguments,
            "url": None,
            "_runtime_env": {**dict(server.get("env") or server.get("_runtime_env") or {}), **browser_env},
        })
        if context := runtime_context:
            isolated["_runtime_env"].update({
                key: str(value) for key, value in context.items()
                if key.startswith("TESTLAB_WEB_")
            })
            isolated["_runtime_env"].update({
                "TESTLAB_WEB_EXECUTION_MODE": context.get("web_execution_mode", "headful"),
                "TESTLAB_PROJECT_IDENTIFIER": str(context.get("project_identifier") or ""),
                "TESTLAB_BROWSER_AUTH_DATASET": str(context.get("browser_auth_dataset") or ""),
                "TESTLAB_BROWSER_AUTH_ROW": str(context.get("browser_auth_row") or "0"),
            })
        isolated["_runtime_env"] = _lazy_browser_child_environment(isolated["_runtime_env"])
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
    run_control: Optional[DshRunControl] = None,
) -> tuple[DshAgentAssets, bool]:
    """每 run 重新读取原 MCP 真源；原工具、外部 MCP 与内置 RAG 分别处理。"""
    selected = _business_mcp_selection(run_control or DshRunControl())
    if selected:
        # Resolve only selected services. The original bridge validates against
        # its local registry; selected dynamic entries are filtered BEFORE their
        # RAG classification, HTTP self-heal, Playwright wrapping or any child.
        builtins = {assets.biz_mcp_server_name, "testlab_platform"}
        static_names = {server.get("name") for server in _copy_servers(assets)}
        known_names = static_names | builtins
        if "testlab_platform" in selected:
            raise ValueError("白名单不得选择平台管理桥")
        dynamic_names = set(selected) - known_names
        if not assets.inherit_mcp_bindings and dynamic_names:
            raise ValueError("注册动态 MCP 发现未启用时，不得凭空注入白名单服务")
        dynamic_servers: dict[str, dict] = {}
        if dynamic_names:
            from deeptutor.testlab_backend.agents.tools.mcp_plugins import (
                get_bound_mcp_servers,
            )

            for server in await get_bound_mcp_servers(assets.agent_slug):
                if server.slug not in dynamic_names:
                    continue  # Unrequested playwright/MCP cannot self-heal/start.
                if server.slug in dynamic_servers:
                    raise ValueError(f"白名单动态 MCP 名称重复: {server.slug}")
                if server.transport not in ("stdio", "streamable_http"):
                    raise ValueError(f"白名单不支持 MCP transport={server.transport!r}")
                dynamic_servers[server.slug] = {
                    "name": server.slug, "transport": server.transport,
                    "command": server.command, "args": list(server.args or []),
                    "url": server.url, "timeout_ms": int(
                        server.tool_timeout_seconds or 120,
                    ) * 1000,
                    "enabled_tools": list(server.enabled_tools or []),
                    "disabled_tools": list(server.disabled_tools or []),
                    "cwd": getattr(server, "cwd", None) or str(REPO_ROOT),
                }
        missing = dynamic_names - dynamic_servers.keys()
        if missing:
            raise ValueError(f"白名单引用了未绑定的 MCP 服务器: {sorted(missing)}")
        assets = _assets_for_run_control(assets, run_control)
        dynamic = [
            _restrict_business_server(server, selected[name])
            for name, server in dynamic_servers.items()
        ]
        overlap = {server["name"] for server in dynamic} & {
            server["name"] for server in _copy_servers(assets)
        }
        if overlap:
            raise ValueError(f"白名单的静态/动态 MCP 定义重叠: {sorted(overlap)}")
        return replace(assets, extra_mcp_servers=[
            *_copy_servers(assets), *dynamic,
        ]), False
    if not assets.inherit_mcp_bindings:
        return assets, False
    from deeptutor.testlab_backend.agents.tools.mcp_plugins import (
        _maybe_self_heal,
        get_bound_mcp_servers,
    )

    # Browser prerequisites are checked on an actual browser tool call by the
    # lazy proxy, not while loading a text-only agent's tool catalog.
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


def _isolate_server_environments(
    servers: list[dict], *, execution_root: Optional[Path] = None,
) -> tuple[dict[str, str], str]:
    """Per-server env bindings; no new browser ownership protocol."""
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
    binding_dir = (execution_root or RUNTIME_ROOT) / "env-files" / token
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
    context = runtime_context or {"project_identifier": project_id or "", "folder_id": "",
                                 "user_id": user_id or "", "project_id": ""}
    if prepared is None:
        # Prompt, patch and mirrors must all belong to this one prepared execution.
        prepared = await prepare_runtime_config(assets, enable_rag, context, thread_id)
    target_dir = prepared.execution_root or RUNTIME_ROOT / thread_id
    target_dir.mkdir(parents=True, exist_ok=True)
    prompt_path = assets.derived_prompt_path(thread_id, target_dir)
    prompt_path.write_text(
        build_derived_prompt(
            assets, thread_id, context, enable_rag,
            skills_dirs=prepared.skills_dirs,
            learning_enabled=prepared.learning_active,
            code_edit_enabled=prepared.control is not None and prepared.control.origin == "production",
        ), encoding="utf-8"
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
    skills = [str(path.resolve().as_posix()) for path in prepared.skills_dirs if path.exists()]
    if skills:
        patch.append({"id": "skill-filesystem", "config": {
            "customSkillDirs": skills, "includeDefaultRoots": False, "watch": False,
        }})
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
        # Web/API 等交互式 one-shot headless Agent 一次只处理当前用户轮次。
        # 保留 goal/tool-goal 状态工具和同轮子 Agent 结算，但禁止 active goal
        # 在回答后自动开启与 headless 收尾竞争、可能没有终态的新轮次。
        {"id": "goal-round-driver", "disabled": True},
        {"id": "sandbox-policy", "config": {"mode": "read-only",
                                            "workspaceRoot": target_dir.as_posix()}},
        {"id": "repeat-tool-reminder", "config": {
            "thresholds": assets.repeat_thresholds, "argumentsPreviewChars": 500,
        }},
    ])
    if assets.enable_tool_guards:
        patch.append({"insert": [{"id": "testlab-tool-guard", "name": GUARD_PLUGIN.as_posix(),
                                  "config": _guard_payload_for_assets(assets, context)}]})
        policies = [{
            "serverName": server["name"],
            "enabledTools": server.get("enabled_tools") or [],
            "disabledTools": server.get("disabled_tools") or [],
        } for server in servers if server.get("enabled_tools") or server.get("disabled_tools")]
        if any(policy["enabledTools"] or policy["disabledTools"] for policy in policies):
            policy_file = target_dir / "mcp-tool-policy.json"
            policy_file.write_text(json.dumps(policies, ensure_ascii=False, indent=2), encoding="utf-8")
            patch.append({"insert": [{
                "id": "testlab-mcp-tool-policy",
                "name": Path(__file__).with_name("dsh_tool_policy.mjs").as_uri(),
                "config": {"policyFile": policy_file.as_posix()},
            }]})
        if assets.agent_slug != "testcase_generator_agent":
            from deeptutor.testlab_backend.provider.host_integration import (
                install_web_guard_preload,
            )
            install_web_guard_preload(target_dir / "dsh-guard-preload.cjs")
    patch.extend(assets.extra_patch_rows)
    path = assets.patch_path(thread_id, target_dir)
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
