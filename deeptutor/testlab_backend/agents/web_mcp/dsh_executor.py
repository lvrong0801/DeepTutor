"""DshWebAgentExecutor — web_agent 的 dsh runtime executor.

testlab :8200 把 web_agent 的 chat 请求路由到这里;
我们 spawn 一次性 `dsh --profile headless --patch ... --json [--session-id SID]` 子进程,
解析 stdout 的 newline-delimited JSON events,转成 langgraph stream 兼容的 chunk 送给调用方。

核心组件:

  DshConfig            配置 (patch/dsh_home/dsh_bin/env 模板)
  DshWebAgentExecutor  主类,一个 `stream_chat()` async generator
  exec_and_collect     一次性同步调用 (用于无 stream 场景/单测)

被 agent.py 通过 env WEB_AGENT_RUNTIME=dsh 时挂出;
被 services/chat.py 直接调用走 asyncio.create_subprocess_exec 流式回或 buffered 返回。

dsh session 持久化:
  dsh 内置 session-persistence-jsonl 把每个 session 写到对应 agent 的
  $DSH_HOME/sessions/<id>.jsonl，由 DSH 自己管理。平台驱动通过 --session-id 续聊。

session_id + cwd mapping:
  平台驱动在 data/dsh_runtime/<thread_id>/ 下按 agent 保存 session_id 与 cwd。
  cwd 不来自请求 metadata；新线程使用 sessions/<agent_slug>，旧会话只能凭已有
  运行事件恢复其原始 execution 目录。executor 负责校验与原子持久化，不管理 PG 映射。

版权所有 (c) 2023-2026 北京慧测信息技术有限公司(但问智能) 保留所有权利。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import time
import threading
import uuid
from collections import deque

import yaml
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Optional

logger = logging.getLogger(__name__)

# ===================================================================== 配置

# repo/deeptutor/testlab_backend/agents/web_mcp 的父级索引 4 才是 repo。
REPO_ROOT = Path(__file__).resolve().parents[4]
DSH_REPO = REPO_ROOT / "vendor" / "deepseek-harness"
DSH_BIN_DEFAULT = DSH_REPO / "apps" / "cli" / "lib" / "bin.js"
DSH_PROFILE_HOME_DEFAULT = REPO_ROOT / "data" / "dsh_profile_web_agent" / "home"
DSH_PATCH_DEFAULT = REPO_ROOT / "data" / "dsh_profile_web_agent" / "cordis.patch.yml"


def dsh_session_home(agent_slug: str) -> Path:
    """原 Web home 保持兼容，其余 agent 的 Session JSONL 彼此隔离。"""
    if agent_slug == "web_agent":
        return DSH_PROFILE_HOME_DEFAULT
    return REPO_ROOT / "data" / "dsh_session_homes" / agent_slug


@dataclass(frozen=True)
class DshSessionState:
    """Backend-owned DSH identity; cwd is immutable after the first turn."""
    session_id: Optional[str]
    cwd: Path


@dataclass(frozen=True)
class TestcaseSessionEvidence:
    """Read-only observations from the bound plugin, never an execution result."""
    tools: tuple[str, ...]
    skill_provider: str
    has_persona: bool
    projection: dict[str, Any]

    @classmethod
    def from_payload(cls, value: object) -> "TestcaseSessionEvidence":
        if not isinstance(value, dict) or set(value) != {
            "tools", "skillProvider", "hasPersona", "projection",
        }:
            raise RuntimeError("testcase create-only 能力证据不符合契约")
        tools = value["tools"]
        provider = value["skillProvider"]
        projection = value["projection"]
        if (
            not isinstance(tools, list)
            or any(not isinstance(name, str) for name in tools)
            or sorted(tools) != [
                "testcase_case_create", "testcase_case_lookup", "testcase_case_update",
            ]
            or provider != "testlab-domain-testcase"
            or value["hasPersona"] is not True
            or not isinstance(projection, dict)
            or set(projection) != {"schema", "records", "latestSaved", "counts"}
            or projection.get("schema") != "testcase/chat-turn.v1"
            or projection.get("records") != []
            or projection.get("latestSaved") is not None
            or projection.get("counts") != {"reads": 0, "saves": 0}
        ):
            raise RuntimeError("testcase create-only 未证明预期的真实领域能力")
        return cls(tuple(tools), provider, True, projection)


_SESSION_STATE_LOCK = threading.Lock()


def dsh_session_cwd(runtime_dir: Path, agent_slug: str) -> Path:
    """New session home. Per-turn execution configuration stays elsewhere."""
    return runtime_dir.resolve() / "sessions" / agent_slug


def _validated_session_cwd(runtime_dir: Path, agent_slug: str, value: object) -> Path:
    if not isinstance(value, (str, Path)) or not str(value):
        raise RuntimeError("DSH 会话缺少 cwd，拒绝在不明目录恢复")
    candidate = Path(value)
    if not candidate.is_absolute() or not candidate.is_dir() or candidate.is_symlink():
        raise RuntimeError("DSH 会话 cwd 必须是有效的线程私有绝对目录")
    resolved = candidate.resolve()
    stable = dsh_session_cwd(runtime_dir, agent_slug)
    if resolved == stable:
        return stable
    # Legacy sessions recorded an immutable execution UUID as their cwd. The
    # execution stays intact; only the newer config patch changes each turn.
    if (
        resolved.parent == (runtime_dir.resolve() / "executions")
    ):
        try:
            valid_uuid = uuid.UUID(resolved.name).version == 4
        except ValueError:
            valid_uuid = False
        if valid_uuid:
            return resolved
    raise RuntimeError("DSH 会话 cwd 不属于当前线程，拒绝越权或迁移会话")


def _legacy_recorded_cwds(runtime_dir: Path, session_id: str) -> set[Path]:
    """Recover only from pre-existing platform capture evidence, never metadata."""
    recorded: set[Path] = set()
    executions = runtime_dir / "executions"
    try:
        files = list(executions.glob("*/learning/events.jsonl"))
    except OSError:
        return recorded
    for path in files:
        try:
            with path.open(encoding="utf-8") as source:
                for line in source:
                    event = json.loads(line)
                    if not isinstance(event, dict) or event.get("type") != "session":
                        continue
                    raw = event.get("raw")
                    if isinstance(raw, dict) and raw.get("sessionId") == session_id:
                        cwd = raw.get("cwd")
                        if isinstance(cwd, str):
                            recorded.add(Path(cwd).resolve())
                    break
        except (OSError, UnicodeError, ValueError, TypeError):
            continue
    return recorded


def load_dsh_session(runtime_dir: Path, agent_slug: str) -> DshSessionState:
    """Load identity atomically enough for cross-worker recovery.

    The stable directory is created only for a new session. A legacy identity
    without a unique, still-valid original cwd fails closed instead of silently
    forking it into another DSH working directory.
    """
    stable = dsh_session_cwd(runtime_dir, agent_slug)
    filename = "session.json" if agent_slug == "web_agent" else f"session-{agent_slug}.json"
    target = runtime_dir / filename
    try:
        document = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if stable.is_symlink() or (stable.exists() and not stable.is_dir()):
            raise RuntimeError("DSH 新会话目录无效")
        stable.mkdir(parents=True, exist_ok=True)
        return DshSessionState(None, stable)
    except (OSError, UnicodeError, ValueError, TypeError) as exc:
        raise RuntimeError("DSH 会话映射损坏，拒绝猜测原会话目录") from exc
    if not isinstance(document, dict) or document.get("agent_slug", agent_slug) != agent_slug:
        raise RuntimeError("DSH 会话映射的 agent 归属无效")
    session_id = document.get("session_id")
    if not isinstance(session_id, str) or not session_id or len(session_id) > 256:
        raise RuntimeError("DSH 会话映射缺少有效 session_id")
    if document.get("cwd") is None:
        recorded = _legacy_recorded_cwds(runtime_dir, session_id)
        if len(recorded) != 1:
            raise RuntimeError("旧 DSH 会话没有唯一可信的原始 cwd，已拒绝在新目录恢复")
        cwd_value = next(iter(recorded))
    else:
        cwd_value = document["cwd"]
    return DshSessionState(session_id, _validated_session_cwd(runtime_dir, agent_slug, cwd_value))


def save_dsh_session(
    runtime_dir: Path, agent_slug: str, session_id: str, cwd: Optional[Path] = None,
) -> DshSessionState:
    """Atomically persist a DSH session event, rejecting rebinding or path forgery."""
    if not isinstance(session_id, str) or not session_id or len(session_id) > 256:
        raise ValueError("dsh session_id 必须是非空且长度受限的字符串")
    candidate = cwd or dsh_session_cwd(runtime_dir, agent_slug)
    # New stable directories may be initialized by the driver or CLI. A claimed
    # legacy execution must already exist and match its recorded directory.
    if candidate == dsh_session_cwd(runtime_dir, agent_slug) and not candidate.exists():
        if candidate.is_symlink():
            raise RuntimeError("DSH 会话目录不能是符号链接")
        candidate.mkdir(parents=True, exist_ok=True)
    owned_cwd = _validated_session_cwd(runtime_dir, agent_slug, candidate)
    filename = "session.json" if agent_slug == "web_agent" else f"session-{agent_slug}.json"
    target = runtime_dir / filename
    with _SESSION_STATE_LOCK:
        if target.exists():
            existing = load_dsh_session(runtime_dir, agent_slug)
            if existing.session_id != session_id or existing.cwd != owned_cwd:
                raise RuntimeError("DSH 会话 id 与 cwd 必须保持原有绑定，拒绝覆盖")
        else:
            runtime_dir.mkdir(parents=True, exist_ok=True)
        if target.is_symlink():
            raise RuntimeError("DSH 会话映射不能是符号链接")
        temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        try:
            temporary.write_text(json.dumps({
                "session_id": session_id, "cwd": str(owned_cwd), "agent_slug": agent_slug,
            }), encoding="utf-8")
            temporary.replace(target)
        finally:
            # Do not touch another run's mapping or historical evidence. Only a
            # temporary file owned by this exact write attempt can be discarded.
            if temporary.exists():
                temporary.unlink()
    return DshSessionState(session_id, owned_cwd)


@dataclass
class DshConfig:
    """dsh spawn 配置"""
    dsh_bin: Path = field(default_factory=lambda: DSH_BIN_DEFAULT)
    dsh_home: Path = field(default_factory=lambda: DSH_PROFILE_HOME_DEFAULT)
    dsh_patch: Path = field(default_factory=lambda: DSH_PATCH_DEFAULT)
    # session cwd 与 read-only workspaceRoot 必须同源；不能使用 repo 根目录冒充线程沙箱。
    cwd: Path = field(default_factory=lambda: REPO_ROOT)
    preload_script: Optional[Path] = None
    profile: str = "headless"
    node_bin: str = field(default_factory=lambda: (
        os.environ.get("TESTLAB_DSH_NODE_BIN") or shutil.which("node") or "node"
    ))
    extra_env: dict[str, str] = field(default_factory=dict)
    # 单次任务最长 wall-clock 秒数 (defensive; dsh/tool timeout 由 cordis 层自己管)
    wall_timeout_s: int = 2400
    # 墙钟只兜住“没有活跃工具调用”的会话。合法长工具(如 run_webtest_suite
    # 单次可达 2045s)在自身预算内执行时，墙钟顺延到 调用开始+工具预算+本宽限期，
    # 让模型有机会消费结果并收尾；工具超时/静默/模型阶段看门狗原样生效。
    wall_finalization_grace_s: float = 600.0
    # 对无法归类的主协议阶段保留较紧的静默阈值。模型、续轮、正常退出
    # 各用下面的独立上限；活动 MCP 工具始终服从本次 patch 的真实时限。
    silence_timeout_s: int = 180
    # pi-ai 单次流默认为 300s；当前 normal/3 配置的四次尝试、退避和
    # 5 秒收尾上限合计 1208.85s，具体由本轮 patch 推导，仍受 wall 约束。
    model_step_timeout_s: float = 1210
    # headless 在 turn_end 后可能等待子 Agent 收尾并唤醒父 Agent。此处仅是
    # 两次主协议事件之间的等待上限，不代表后台子 Agent 自己的任务时限。
    continuation_timeout_s: float = 600
    # final 后 headless 只做 flush/退出，不应把普通短回答拖成长时间等待。
    process_exit_timeout_s: float = 60
    # stdout poll 间隔允许在单元测试或特殊宿主中单独缩小；正常执行仍每 5 秒巡查。
    poll_interval_s: float = 5.0
    # stdout line buffer 阈值 (防 malicious large output)
    max_line_bytes: int = 256 * 1024
    # 超时后给 SDK 一个短暂的正常收尾窗口，但绝不无限等待。
    drain_timeout_s: float = 0.2
    # Windows Job Object 负责同时收回 npx / stdio MCP / browser 全部后代。
    isolate_process_tree: bool = True

    def build_env(self) -> dict[str, str]:
        """生成 spawn dsh 的完整 env(已 unset 代理)"""
        env = os.environ.copy()
        # 必须清代理,否则 dsh 走代理到 LLM 网关被截胡
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                  "http_proxy", "https_proxy", "all_proxy",
                  "NO_PROXY", "no_proxy"):
            env.pop(k, None)
        # 各 agent 用自己的 DSH_HOME 隔离 Session JSONL。headless 沿用启动环境
        # 认证；不发明 dsh 不认得的 credentials env，也不复制密钥文件。
        env["DSH_HOME"] = str(self.dsh_home)
        env.update(self.extra_env)
        return env


# ===================================================================== DshEvent model

@dataclass
class DshEvent:
    """dsh --json stdout 一条 event 的最小抽象"""
    type: str                  # "session" | "thinking" | "text" | "tool_use" | "tool_call" | "step_end" | "final"
    raw: dict[str, Any] = field(default_factory=dict)
    session_id: Optional[str] = None
    tool_name: Optional[str] = None
    # Set only after this process correlates an opaque result ID with its call.
    # It is provenance, not a model/tool field that can mint an authorization.
    tool_name_correlated: bool = False
    text: Optional[str] = None
    usage: Optional[dict[str, Any]] = None
    error: Optional[str] = None

    @classmethod
    def from_json_line(cls, line: str) -> Optional["DshEvent"]:
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            return None
        if not isinstance(ev, dict):
            return None
        t = ev.get("type") or "unknown"
        # dsh 实际事件 (cordis):
        #   session / status / thinking / text / tool_call / tool_result / final / error
        #   - tool_call: {"type":"tool_call","callId": "...", "input": {...},
        #                "tool": "..."}; older callId was "name:seq"
        #   - tool_result: {"type":"tool_result","callId":"...", "status":"completed|failed", "result": ...}
        #   - usage 出现在 final event 上
        #   - status phase=step_start / step_end / turn_start / turn_end
        tool_name = ev.get("name") or ev.get("tool")
        if not tool_name and t in ("tool_call", "tool_result"):
            # Legacy callId is an opaque tool name plus ``:sequence``. Newer DSH
            # IDs are opaque as well: do not turn an unmatched ID into a tool name.
            # stream_chat() supplies the active call's name for result events.
            cid = ev.get("callId") or ""
            tool_name = cid.rsplit(":", 1)[0] if ":" in cid else None
        # usage 只在 final 上,step_end 在 status event 内且不带 usage
        usage = ev.get("usage")
        if usage is None and t == "final":
            usage = ev.get("tokenUsage") or ev.get("token_usage")
        return cls(
            type=t,
            raw=ev,
            session_id=ev.get("sessionId") or ev.get("session_id"),
            tool_name=tool_name,
            text=ev.get("text"),
            usage=usage,
            # The headless CLI reports startup/adoption failures as
            # {"type":"error","message":"..."}, not as non-JSON stderr.
            error=ev.get("error") or ev.get("message"),
        )


# ===================================================================== Executor

_DSH_DISABLED_HOST_TOOLS = frozenset((
    "tool-pwsh", "tool-bash", "tool-edit_file", "tool-fs",
))
_SECRET_ENV_NAME = re.compile(r"(?i)(password|passwd|secret|api.?key|authorization|token)")


def _redact_dsh_diagnostic(text: str, sensitive_values: tuple[str, ...] = ()) -> str:
    """Retain bounded startup errors without copying credentials into state.

    Redact before bounding so a secret split by truncation cannot leave a
    recoverable prefix in persistent state. Real secret values can later
    disappear behind the 4000-character cutoff, which is fine: prior context
    redaction still protects the bounded remainder.
    """
    redacted = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    for value in sorted({item for item in sensitive_values if item}, key=len, reverse=True):
        redacted = redacted.replace(value, "<redacted>")
    redacted = redacted[:4000]
    redacted = re.sub(
        r"""(?ix)\b(password|passwd|secret|api[._-]?key|authorization|token)
        ([ \t]*[:=][ \t]*)(?:"[^"\r\n]*"|'[^'\r\n]*'|[^,;}\s]+)""",
        r"\1\2<redacted>", redacted,
    )
    redacted = re.sub(r"(?i)(bearer\s+)[^\s,;]+", r"\1<redacted>", redacted)
    return redacted


def _load_dsh_rows(patch_path: Path) -> list[dict]:
    """Read declarative dsh configuration; never execute JavaScript tag values."""
    class PatchLoader(yaml.SafeLoader):
        pass

    PatchLoader.add_constructor(
        "tag:yaml.org,2002:js", lambda loader, node: loader.construct_scalar(node),
    )
    try:
        rows = yaml.load(patch_path.read_text(encoding="utf-8"), Loader=PatchLoader)
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise RuntimeError(f"dsh 安全配置无法读取，拒绝启动: {patch_path}") from exc
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise RuntimeError("dsh 安全配置必须是只含对象的补丁数组，拒绝启动")
    return rows

def _mcp_tool_timeouts(patch_path: Path) -> dict[str, float]:
    """Public MCP tool -> configured request lifetime, from the actual run patch.

    A server-level timeout is necessarily the maximum of its tool budgets. For
    this single call it is the tightest known honest upper bound. Custom hashed
    tool names fail closed to the untreated host rather than guessing a budget.
    """
    budgets: dict[str, float] = {}
    for row in _load_dsh_rows(patch_path):
        for plugin in row.get("insert") or []:
            if not isinstance(plugin, dict) or plugin.get("name") != "@deepseek-ai/dsh-mcp-client":
                continue
            config = plugin.get("config") or {}
            server, timeout = config.get("serverName"), config.get("toolCallTimeoutMs")
            if not isinstance(server, str) or not isinstance(timeout, (int, float)) or timeout <= 0:
                continue
            budgets[f"mcp__{server}__"] = float(timeout) / 1000 + 5.0
    return budgets


def _positive_number(value: object, fallback: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return fallback
    return float(value) if value > 0 else fallback


def _model_step_timeout(patch_path: Path, fallback: float) -> float:
    """Bound a whole model step, not just one provider socket read.

    JSON projection omits failed attempts; retries may therefore be silent on
    stdout. The normal policy calculation is intentionally conservative about
    jitter and provider Retry-After. An always policy cannot be arithmetically
    bounded, so the platform cap remains the per-step guard. Environment keys,
    URLs, headers and other provider fields are deliberately never inspected.
    """
    budgets: list[float] = []
    for row in _load_dsh_rows(patch_path):
        entries = []
        if row.get("name"):
            entries.append(row)
        if isinstance(row.get("insert"), list):
            entries.extend(row["insert"])
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("name") != "@deepseek-ai/dsh-llm-pi-ai":
                continue
            config = entry.get("config") or {}
            providers = config.get("providers") if isinstance(config, dict) else {}
            if not isinstance(providers, dict):
                continue
            for profile in providers.values():
                if not isinstance(profile, dict):
                    continue
                stream_idle = _positive_number(profile.get("streamIdleTimeoutMs"), 300_000) / 1000
                request = _positive_number(profile.get("timeoutMs"), 0)
                attempt = max(stream_idle, request / 1000)
                policy = profile.get("retryPolicy")
                if not isinstance(policy, dict):
                    policy = {"mode": "normal"}
                if policy.get("mode") != "normal":
                    continue
                retries = int(_positive_number(policy.get("maxRetries"), 5))
                backoff = policy.get("backoff")
                if not isinstance(backoff, dict):
                    backoff = {}
                initial = _positive_number(backoff.get("initialDelayMs"), 500) / 1000
                maximum = _positive_number(backoff.get("maxDelayMs"), 10_000) / 1000
                jitter = _positive_number(backoff.get("jitterRatio"), 0.1)
                delay = sum(min(maximum, initial * (2 ** index)) * (1 + jitter)
                            for index in range(retries))
                budgets.append(attempt * (retries + 1) + delay + 5)
    return max(budgets + [fallback])


def _assert_dangerous_host_tools_disabled(patch_path: Path) -> None:
    """No host shell/editing surface may escape a stale generated patch.

    Read with the CLI's JS scalar support, without executing any patch JS.  A
    patch containing a missing row or false disabled value must fail closed.
    """
    rows = _load_dsh_rows(patch_path)
    by_id = {row.get("id"): row for row in rows}
    blocking = [
        plugin_id for plugin_id in _DSH_DISABLED_HOST_TOOLS
        if by_id.get(plugin_id, {}).get("disabled") is not True
    ]
    if blocking:
        raise RuntimeError(
            "dsh 安全断言失败，拒绝启动：以下宿主工具未禁用 " + ", ".join(blocking)
        )


class DshWebAgentExecutor:
    """spawn dsh headless + stream JSON events.

    用法:
        executor = DshWebAgentExecutor()
        async for ev in executor.stream_chat(task_text, session_id=None):
            ...  # 处理 DshEvent

    续讲:
        传 session_id="session-xxx", dsh --session-id 会自动 resume
    """

    def __init__(self, config: Optional[DshConfig] = None) -> None:
        self.cfg = config or DshConfig()
        self._browser_sensitive_values: tuple[str, ...] = ()

    def protect_browser_secrets(self, values: tuple[str, ...]) -> None:
        """Hold raw values only inside the trusted worker for boundary redaction."""
        self._browser_sensitive_values = tuple(dict.fromkeys(
            value for value in values if isinstance(value, str) and value
        ))

    def redact_browser_output(self, value):
        """Preserve aliases while redacting secret-shaped content in event payloads."""
        if isinstance(value, str):
            for secret in self._browser_sensitive_values:
                value = value.replace(secret, "[REDACTED]")
            for secret in self._browser_sensitive_values:
                # Session transport may apply JSON escaping or percent-encoding.
                import json
                from urllib.parse import quote
                for encoded in (json.dumps(secret)[1:-1], quote(secret, safe="")):
                    if encoded and encoded != secret:
                        value = value.replace(encoded, "[REDACTED]")
            return value
        if isinstance(value, list):
            return [self.redact_browser_output(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self.redact_browser_output(item) for item in value)
        if isinstance(value, dict):
            return {key: self.redact_browser_output(item) for key, item in value.items()}
        return value

    def _redact_browser_event(self, event: DshEvent) -> DshEvent:
        redacted = self.redact_browser_output(event.raw)
        if not self._browser_sensitive_values or redacted == event.raw:
            return event
        return DshEvent(
            type=event.type, raw=redacted, session_id=event.session_id,
            tool_name=event.tool_name, tool_name_correlated=event.tool_name_correlated,
            text=self.redact_browser_output(event.text),
            usage=self.redact_browser_output(event.usage),
            error=self.redact_browser_output(event.error),
        )

    def _prepare_runtime_dirs(self) -> None:
        """Validate every run-owned path before building and spawning the CLI."""
        self.cfg.dsh_home.mkdir(parents=True, exist_ok=True)
        self.cfg.cwd.mkdir(parents=True, exist_ok=True)
        if not self.cfg.dsh_bin.exists():
            raise FileNotFoundError(f"dsh vendor 不存在: {self.cfg.dsh_bin}, 先跑 scripts/vendor_dsh_full.sh")
        if not self.cfg.dsh_patch.exists():
            raise FileNotFoundError(f"dsh patch 不存在: {self.cfg.dsh_patch}")

    def build_cmd(
        self,
        task_text: str,
        session_id: Optional[str] = None,
        extra_args: Optional[list[str]] = None,
    ) -> list[str]:
        """生成完整 dsh headless 命令"""
        if self.cfg.preload_script is not None and not self.cfg.preload_script.is_file():
            raise FileNotFoundError("平台生成的 dsh 环境预加载脚本不存在")
        cmd = [
            self.cfg.node_bin,
            *(["--require", str(self.cfg.preload_script)] if self.cfg.preload_script else []),
            str(self.cfg.dsh_bin),
            "--profile", self.cfg.profile,
            "--patch", str(self.cfg.dsh_patch),
            "--json",  # 我们总是用 --json 方便程序解析
        ]
        if session_id:
            cmd += ["--session-id", session_id]
        if extra_args:
            cmd += extra_args
        cmd.append(task_text)
        return cmd

    async def stream_chat(
        self,
        task_text: str,
        session_id: Optional[str] = None,
        extra_args: Optional[list[str]] = None,
        extra_env: Optional[dict[str, str]] = None,
    ) -> AsyncIterator[DshEvent]:
        """spawn dsh headless, yield DshEvent 流式回.

        一定要 aiter 完才能保证 proc 资源回收。最终一个 type="final" event 是答案总结.

        Windows SelectorEventLoop 兼容: langgraph-api 在 Windows 强制
        WindowsSelectorEventLoopPolicy (psycopg 兼容), 不支持 asyncio
        subprocess. 这里改用同步 subprocess.Popen + asyncio.to_thread
        逐行读 stdout, 达到同样的流式效果且跨 event loop 兼容.
        """
        self._prepare_runtime_dirs()
        cmd = self.build_cmd(task_text, session_id=session_id, extra_args=extra_args)
        env = self.cfg.build_env()
        if extra_env:
            env.update(extra_env)

        logger.info(
            "[dsh-exec] spawn session_id=%s patch=%s profile=%s",
            session_id, self.cfg.dsh_patch.name, self.cfg.profile,
        )
        logger.debug("[dsh-exec] cmd=%s", cmd)
        # This check belongs at the actual spawn, not only in patch unit tests.
        # If an old worker or stale renderer is loaded, refuse to expose host tools.
        _assert_dangerous_host_tools_disabled(self.cfg.dsh_patch)
        tool_timeouts = _mcp_tool_timeouts(self.cfg.dsh_patch)
        model_step_timeout = _model_step_timeout(self.cfg.dsh_patch, self.cfg.model_step_timeout_s)

        import subprocess

        # A dedicated Windows job contains the CLI and only its descendants.
        # It prevents a timed-out browser/MCP child from outliving this run.
        job_handle = None
        kernel32 = None
        if os.name == "nt" and not self.cfg.isolate_process_tree:
            # Offline stream fakes do not own a real OS process. Real subprocess
            # tests retain the fail-closed job setup.
            job_handle = None
        elif os.name == "nt":
            try:
                import ctypes
                from ctypes import wintypes

                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.CreateJobObjectW.restype = wintypes.HANDLE
                kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
                kernel32.SetInformationJobObject.restype = wintypes.BOOL
                kernel32.SetInformationJobObject.argtypes = [
                    wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                ]
                kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
                kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
                kernel32.CloseHandle.restype = wintypes.BOOL
                kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
                kernel32.TerminateJobObject.restype = wintypes.BOOL
                kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
                kernel32.OpenProcess.restype = wintypes.HANDLE
                kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
                job_handle = kernel32.CreateJobObjectW(None, None)
                if not job_handle:
                    raise OSError(ctypes.get_last_error(), "CreateJobObjectW failed")

                class IO_COUNTERS(ctypes.Structure):
                    _fields_ = [(name, ctypes.c_uint64) for name in (
                        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
                    )]

                class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
                    _fields_ = [
                        ("PerProcessUserTimeLimit", ctypes.c_int64),
                        ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD),
                        ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t),
                        ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t),
                        ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD),
                    ]

                class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
                    _fields_ = [
                        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                        ("IoInfo", IO_COUNTERS),
                        ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t),
                    ]

                limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
                # KILL_ON_JOB_CLOSE only. Both BREAKAWAY_OK (0x800) and
                # SILENT_BREAKAWAY_OK (0x1000) must remain unset to contain
                # npx/Playwright descendants. 0x10000 is not a valid limit.
                limits.BasicLimitInformation.LimitFlags = 0x2000
                if not kernel32.SetInformationJobObject(
                    job_handle, 9, ctypes.byref(limits), ctypes.sizeof(limits),
                ):
                    raise OSError(ctypes.get_last_error(), "SetInformationJobObject failed")
            except (OSError, AttributeError) as exc:
                raise RuntimeError("无法创建 dsh 的隔离进程回收边界，拒绝启动") from exc

        sensitive_values = (*self._browser_sensitive_values, *(
            value.strip()
            for key, value in env.items()
            # Boolean flags and short sentinel values are not useful raw-secret
            # substitutes: replacing "1" would corrupt line numbers, dates,
            # HTTP versions, and exit codes. Key/value and Bearer redaction
            # above still protects short credentials in their actual context.
            if _SECRET_ENV_NAME.search(key) and value.strip() and len(value.strip()) >= 8
        ))
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                cwd=str(self.cfg.cwd),
                env=env,
                text=False,
                bufsize=0,
                creationflags=(
                    subprocess.CREATE_NEW_PROCESS_GROUP if job_handle is not None else 0
                ) if os.name == "nt" else 0,
                # POSIX needs its own group too; otherwise killpg() below could
                # target the worker's whole process group instead of this run.
                start_new_session=os.name == "posix",
            )
            if job_handle is not None:
                process_handle = kernel32.OpenProcess(0x1F0FFF, False, proc.pid)
                try:
                    if not process_handle or not kernel32.AssignProcessToJobObject(job_handle, process_handle):
                        raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject failed")
                finally:
                    if process_handle:
                        kernel32.CloseHandle(process_handle)
        except BaseException:
            if job_handle is not None:
                kernel32.TerminateJobObject(job_handle, 1)
                kernel32.CloseHandle(job_handle)
            raise

        start = time.monotonic()
        last_io_at = time.monotonic()  # stdout 最近一次有任何字节的时间
        wall_timeout = self.cfg.wall_timeout_s
        wall_not_before = start + wall_timeout
        silence_timeout = self.cfg.silence_timeout_s

        # A wait timeout wakes only the event loop; the underlying blocking read
        # survives in its worker thread. The single task is deliberately reused.
        poll_s = min(max(self.cfg.poll_interval_s, 0.001), 5.0)

        if proc.stdout is None:
            raise RuntimeError("dsh stdout pipe 未创建")
        # Exactly one OS reader owns stdout. The event loop consumes its queue;
        # cancelling a wait cannot cancel that reader or deliver a line twice.
        import queue
        import threading

        lines: queue.Queue[bytes] = queue.Queue()
        def _pump_stdout() -> None:
            try:
                for line in iter(proc.stdout.readline, b""):
                    lines.put(line)
            except (OSError, ValueError):
                pass
            finally:
                lines.put(b"")

        reader = threading.Thread(
            target=_pump_stdout, name=f"dsh-stdout-{proc.pid}", daemon=True,
        )
        reader.start()
        cleanup_started = False

        async def _readline_nonblocking(timeout: Optional[float] = None) -> Optional[bytes]:
            """The single reader stays independent of timed-out event waits."""
            try:
                return await asyncio.to_thread(
                    lines.get, True, poll_s if timeout is None else max(0.001, timeout),
                )
            except queue.Empty:
                return None

        def _kill_dsh(reason: str) -> None:
            logger.warning("[dsh-exec] %s, terminating process tree for pid=%s", reason, proc.pid)
            try:
                if job_handle is not None:
                    if not kernel32.TerminateJobObject(job_handle, 1):
                        raise OSError(ctypes.get_last_error(), "TerminateJobObject failed")
                elif proc.poll() is not None:
                    return
                elif os.name == "posix":
                    import signal

                    os.killpg(proc.pid, signal.SIGKILL)
                else:
                    proc.kill()
            except (OSError, ProcessLookupError):
                if proc.poll() is None:
                    proc.kill()

        timed_out: Optional[str] = None
        drain_deadline: Optional[float] = None
        startup_diagnostics: deque[str] = deque(maxlen=20)
        active_calls: dict[str, tuple[str, float, float]] = {}
        # The runtime phase makes an ordinary reasoning stall diagnosable without
        # lifting the bounded silence/tool/wall watchdogs. A tool_result can use
        # an opaque callId; it must not echo that id as a fabricated tool name.
        last_phase = "awaiting-first-model-step"
        last_event_type = "process-start"
        unpaired_tool_results: list[str] = []
        last_turn: object = None
        last_step: object = None
        phase_started_at = start
        final_received_at: Optional[float] = None
        terminal_reason: Optional[dict[str, Any]] = None
        pending_turn: Optional[int] = None

        def _exit_failure(returncode: int) -> str:
            """Expose the protocol outcome, not a misleading SQL/MCP log tail."""
            reason = terminal_reason or {}
            kind = reason.get("kind") if isinstance(reason, dict) else None
            if kind == "error" and isinstance(reason.get("error"), dict):
                error = reason["error"]
                detail = f"{error.get('code') or 'unknown'}: {error.get('message') or '未提供错误详情'}"
            elif kind:
                detail = str(reason.get("message") or reason.get("detail") or "未提供终态详情")
            else:
                detail = "未提供终态原因"
            pending = f"，未结束轮次={pending_turn}" if pending_turn is not None else ""
            explanation = (
                "可能是自动续轮没有结束或宿主提前结束；请检查目标/续轮装配"
                if pending_turn is not None else "请查看 final.reason 和历史执行证据"
            )
            return (
                f"dsh exited {returncode}: 终态={kind or 'missing'}{pending}，"
                f"原因={_redact_dsh_diagnostic(str(detail), sensitive_values)}；{explanation}"
            )

        # Keep names after a call completes so bounded drain can still label
        # its real late result. _finish_call() gates emission via active_calls.
        call_names: dict[str, str] = {}

        def _observe_progress(event: DshEvent, now: float) -> None:
            """Track the actual model/step protocol without inferring child work."""
            nonlocal last_phase, last_event_type, last_turn, last_step
            nonlocal phase_started_at, final_received_at, terminal_reason, pending_turn
            last_event_type = event.type
            previous_phase = last_phase
            phase = event.raw.get("phase") if event.type == "status" else None
            if isinstance(event.raw.get("turn"), int):
                last_turn = event.raw["turn"]
            if isinstance(event.raw.get("step"), int):
                last_step = event.raw["step"]
            if phase == "turn_start":
                last_phase = "turn-start"
                pending_turn = event.raw.get("turn") if isinstance(event.raw.get("turn"), int) else None
                terminal_reason = None
                last_step = None
            elif phase == "step_start":
                last_phase = "model-response"
            elif phase == "step_end":
                last_phase = "step-settlement"
            elif phase == "turn_end":
                last_phase = "continuation-settlement"
                pending_turn = None
                if isinstance(event.raw.get("reason"), dict):
                    terminal_reason = dict(event.raw["reason"])
                last_step = None
            elif event.type == "tool_call":
                last_phase = "tool-call"
            elif event.type == "tool_result":
                last_phase = "step-settlement"
            elif event.type == "final":
                last_phase = "process-exit"
                last_step = None
                final_received_at = now
                if isinstance(event.raw.get("reason"), dict):
                    terminal_reason = dict(event.raw["reason"])
            elif event.type in ("thinking", "text") and last_phase == "model-response":
                # Content belongs to the current model step. It proves neither a
                # step boundary nor completion of provider retries, so retain
                # the model-step budget until an explicit protocol transition.
                last_phase = "model-response"
            if previous_phase != last_phase:
                phase_started_at = now

        def _wait_budget() -> tuple[str, float]:
            """No stage is infinite; the global wall guard is checked first."""
            if final_received_at is not None:
                return "process-exit-timeout", self.cfg.process_exit_timeout_s
            if active_calls:
                return "", 0
            if last_phase == "model-response":
                return "model-step-timeout", model_step_timeout
            # A committed message, step_end or tool_result does not prove that
            # another provider attempt is active. Only step_start earns the
            # hidden retry/backoff budget; inter-step work keeps the short guard.
            if last_phase in ("continuation-settlement", "turn-start"):
                return "continuation-settlement-timeout", self.cfg.continuation_timeout_s
            return "silence-timeout", silence_timeout

        def _phase_diagnostics(now: float) -> str:
            """Protocol metadata only: never include task text or tool payloads."""
            return "; ".join((
                f"phase={last_phase}",
                f"event={last_event_type}",
                f"turn={last_turn if last_turn is not None else '-'}",
                f"step={last_step if last_step is not None else '-'}",
                f"no-stdout-for={now - last_io_at:.0f}s",
                f"phase-for={now - phase_started_at:.0f}s",
                "active-tools=" + (",".join(sorted({
                    item[0] for item in active_calls.values()
                })) if active_calls else "-"),
                f"unpaired-results={len(unpaired_tool_results)}",
            ))

        def _timeout_error(reason: str, budget: float, now: float) -> str:
            duration = f"{budget:g}"
            return f"{reason} after {duration}s (" + _phase_diagnostics(now) + ")"

        def _finish_call(event: DshEvent) -> None:
            call_id = str(event.raw.get("callId") or "")
            if call_id not in active_calls:
                if event.type == "tool_result":
                    unpaired_tool_results.append(call_id[:80])
                return
            if event.type == "tool_result":
                active_calls.pop(call_id, None)

        cleanup_finished = False

        async def _cleanup_and_status() -> Optional[str]:
            """Finish owned OS resources before any final consumer-side yield."""
            nonlocal cleanup_finished, timed_out, job_handle
            if cleanup_finished:
                return None
            cleanup_finished = True
            if not cleanup_started and proc.poll() is None:
                _kill_dsh(timed_out or "dsh stdio closing")
            try:
                await asyncio.to_thread(lambda: proc.wait(timeout=5))
            except subprocess.TimeoutExpired:
                if timed_out is None:
                    timed_out = "process-cleanup-timeout after tree termination"
            if proc.stdout is not None:
                await asyncio.to_thread(proc.stdout.close)
            await asyncio.to_thread(reader.join, 5)
            if job_handle is not None:
                kernel32.CloseHandle(job_handle)
                job_handle = None
            return f"dsh exited {proc.returncode}" if proc.returncode else None

        try:
            while True:
                now = time.monotonic()
                silence_age = now - last_io_at
                if drain_deadline is not None:
                    if now >= drain_deadline:
                        cleanup_started = True
                        _kill_dsh(timed_out or "bounded drain expired")
                elif now > wall_not_before:
                    timed_out = f"wall-timeout after {wall_timeout}s (" + _phase_diagnostics(now) + ")"
                    drain_deadline = now + self.cfg.drain_timeout_s
                    continue
                overdue = [] if drain_deadline is not None else [
                    (name, started_at, budget)
                    for name, started_at, budget in active_calls.values()
                    if now - started_at > budget
                ]
                if overdue:
                    name, _, budget = max(overdue, key=lambda item: now - item[1])
                    timed_out = (
                        f"tool-timeout: {name} exceeded {budget:.0f}s "
                        "from actual MCP configuration (" + _phase_diagnostics(now) + ")"
                    )
                    drain_deadline = now + self.cfg.drain_timeout_s
                    continue
                wait_reason, wait_budget = _wait_budget()
                if (
                    drain_deadline is None and wait_budget > 0
                    and now - phase_started_at > wait_budget
                ):
                    timed_out = _timeout_error(wait_reason, wait_budget, now)
                    drain_deadline = now + self.cfg.drain_timeout_s
                    continue

                try:
                    if drain_deadline is None:
                        line_b = await _readline_nonblocking()
                    else:
                        # The sole existing read may hold a response already queued
                        # in the OS pipe. The timeout belongs to the overall drain,
                        # not to a second stdout reader.
                        line_b = await _readline_nonblocking(
                            max(0.01, drain_deadline - time.monotonic())
                        )
                except GeneratorExit:
                    await asyncio.shield(_cleanup_and_status())
                    raise
                if line_b is None:
                    continue
                if line_b == b"":
                    break
                last_io_at = time.monotonic()
                if len(line_b) > self.cfg.max_line_bytes:
                    logger.warning("[dsh-exec] line too large (%d bytes), dropped", len(line_b))
                    continue
                ev = DshEvent.from_json_line(line_b.decode("utf-8", errors="replace").strip())
                if ev is None:
                    # dsh combines stderr with this JSONL stream. Preserve a
                    # bounded, redacted tail for a failed start instead of
                    # returning only "dsh exited 1" to the caller.
                    diagnostic = _redact_dsh_diagnostic(
                        line_b.decode("utf-8", errors="replace").strip(),
                        sensitive_values,
                    )
                    if diagnostic:
                        startup_diagnostics.append(diagnostic)
                        logger.warning("[dsh-exec] diagnostic: %s", diagnostic)
                    continue
                call_id = str(ev.raw.get("callId") or "")
                if ev.type == "tool_result":
                    # Only a same-call execution may inherit a name. An explicit
                    # raw result "tool" is untrusted and cannot affect preview.
                    ev.tool_name = call_names.get(call_id)
                    ev.tool_name_correlated = ev.tool_name is not None
                elif ev.type == "tool_call" and ev.tool_name and call_id:
                    call_names[call_id] = ev.tool_name
                if ev.type == "tool_call" and ev.tool_name:
                    budget = next(
                        (value for prefix, value in tool_timeouts.items() if ev.tool_name.startswith(prefix)),
                        float(silence_timeout),
                    )
                    if call_id and call_id not in active_calls:
                        started_at = time.monotonic()
                        active_calls[call_id] = (ev.tool_name, started_at, budget)
                        # 合法长工具优先于整会话墙钟：工具自身预算仍先到，
                        # 墙钟只在其后保留一段收尾宽限，绝不提前截断执行。
                        wall_not_before = max(
                            wall_not_before,
                            started_at + budget + self.cfg.wall_finalization_grace_s,
                        )
                _finish_call(ev)
                _observe_progress(ev, time.monotonic())
                # Redact before yielding: raw dsh JSONL still exists only on
                # trusted disk, whereas every LangGraph/session consumer here
                # receives the boundary-protected event and its nested result.
                protected = self._redact_browser_event(ev)
                if protected.type == "error" and protected.error:
                    message = _redact_dsh_diagnostic(protected.error, sensitive_values)
                    raw = dict(protected.raw)
                    for key in ("error", "message"):
                        if isinstance(raw.get(key), str):
                            raw[key] = _redact_dsh_diagnostic(raw[key], sensitive_values)
                    protected = DshEvent(
                        type=protected.type, raw=raw, session_id=protected.session_id,
                        tool_name=protected.tool_name,
                        tool_name_correlated=protected.tool_name_correlated, text=protected.text,
                        usage=protected.usage, error=message,
                    )
                yield protected

            await _cleanup_and_status()
            if timed_out is not None:
                logger.error("[dsh-exec] %s, terminated pid=%s", timed_out, proc.pid)
                yield DshEvent(type="error", error=timed_out)
            elif active_calls:
                pending = ", ".join(sorted({name for name, _, _ in active_calls.values()}))
                yield DshEvent(type="error", error=f"dsh exited without tool_result: {pending}")
            elif proc.returncode:
                for diagnostic in startup_diagnostics:
                    yield DshEvent(type="diagnostic", text=diagnostic)
                yield DshEvent(type="error", error=_exit_failure(proc.returncode))
            else:
                logger.info("[dsh-exec] completed rc=0 in %.1fs", time.monotonic() - start)
        finally:
            if not cleanup_finished:
                await asyncio.shield(_cleanup_and_status())

    async def prepare_new_session(
        self, *, session_id: Optional[str] = None,
        extra_env: Optional[dict[str, str]] = None,
        inspect_domain: Optional[str] = None,
    ) -> tuple[str, Path] | tuple[str, Path, TestcaseSessionEvidence]:
        """Assemble an exact Session without driving a model or a domain tool."""
        allowed_environment = {
            "TESTLAB_DSH_TESTCASE_PROVIDER_TOKEN",
            "TESTLAB_DSH_TESTCASE_BRIDGE_TOKEN",
        }
        if extra_env is not None and (
            set(extra_env) - allowed_environment
            or (inspect_domain != "testcase" and bool(extra_env))
        ):
            raise ValueError("create-only 只接受两个已登记的 testcase 授权变量")
        if (
            inspect_domain not in (None, "testcase")
            or (inspect_domain == "testcase" and set(extra_env or {}) != allowed_environment)
        ):
            raise ValueError("testcase 创建检查必须绑定预生成 Session 和完整授权")
        if session_id is None:
            session_id = f"session-{uuid.uuid4()}"
        elif not re.fullmatch(r"session-[0-9a-fA-F-]{36}", session_id):
            raise ValueError("create-only Session ID 不符合 DSH 持久身份格式")

        if self.cfg.preload_script is not None and not self.cfg.preload_script.is_file():
            raise FileNotFoundError("平台生成的 dsh 会话预加载脚本不存在")
        import subprocess
        detected = subprocess.run([self.cfg.node_bin, "--version"], capture_output=True,
                                  text=True, check=False)
        if detected.returncode or detected.stdout.strip() != "v24.9.0":
            raise RuntimeError("真实 DSH 会话工厂只接受当前验收基线 Node 24.9.0")
        self._prepare_runtime_dirs()
        _assert_dangerous_host_tools_disabled(self.cfg.dsh_patch)
        factory = Path(__file__).with_name("dsh_session_factory.mjs")
        if not factory.is_file():
            raise FileNotFoundError("DSH 会话创建适配器不存在")
        env = {**self.cfg.build_env(), **(extra_env or {})}
        for key in list(env):
            if key.upper().endswith("PROXY"):
                env.pop(key)
        import subprocess

        def create() -> subprocess.CompletedProcess[str]:
            return subprocess.run([
                self.cfg.node_bin,
                *(["--require", str(self.cfg.preload_script)] if self.cfg.preload_script else []),
                str(factory), json.dumps({
                    "dshHome": str(self.cfg.dsh_home.resolve()),
                    "patch": str(self.cfg.dsh_patch.resolve()),
                    "cliBin": str(self.cfg.dsh_bin.resolve()),
                    **({"newSessionId": session_id} if session_id is not None else {}),
                    **({"inspectDomain": inspect_domain} if inspect_domain is not None else {}),
                }),
            ], cwd=self.cfg.cwd, env=env, check=False, capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=120)

        result = await asyncio.to_thread(create)
        if result.returncode:
            diagnostic = _redact_dsh_diagnostic(
                (result.stdout + "\n" + result.stderr)[-8000:],
                tuple(value for key, value in env.items()
                      if _SECRET_ENV_NAME.search(key) and len(value) >= 8),
            )
            raise RuntimeError("DSH 空会话创建失败: " + diagnostic)
        documents = [line for line in result.stdout.splitlines() if line.strip()]
        if len(documents) != 1:
            raise RuntimeError("DSH 空会话创建结果包含非预期的附加输出")
        try:
            payload = json.loads(documents[0])
            created_session_id = payload["sessionId"]
            cwd = Path(payload["cwd"])
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError("DSH 空会话创建结果不符合契约") from error
        expected_keys = {"sessionId", "cwd"} | (
            {"domainEvidence"} if inspect_domain is not None else set()
        )
        if (set(payload) != expected_keys
                or not isinstance(created_session_id, str)
                or not re.fullmatch(r"session-[0-9a-fA-F-]{36}", created_session_id)
                or (session_id is not None and created_session_id != session_id)
                or cwd != self.cfg.cwd.resolve()):
            raise RuntimeError("DSH 空会话 ID 或原始 cwd 未通过归属校验")
        if inspect_domain is None:
            return created_session_id, cwd
        evidence = TestcaseSessionEvidence.from_payload(payload["domainEvidence"])
        return created_session_id, cwd, evidence

    async def run_and_collect(
        self,
        task_text: str,
        session_id: Optional[str] = None,
        extra_args: Optional[list[str]] = None,
        extra_env: Optional[dict[str, str]] = None,
    ) -> dict[str, Any]:
        """一次性跑完,聚合 metrics 返回(非流式,用于单测/eval)"""
        t0 = time.monotonic()
        session_id_out: Optional[str] = None
        texts: list[str] = []
        thinkings: list[str] = []
        tool_calls: list[dict] = []
        tool_names: dict[str, int] = {}
        final_text: str = ""
        error_str: Optional[str] = None
        usage_acc: dict[str, int] = {"inputTokens": 0, "outputTokens": 0, "totalTokens": 0}

        async for ev in self.stream_chat(task_text, session_id=session_id, extra_args=extra_args, extra_env=extra_env):
            if ev.session_id:
                session_id_out = ev.session_id
            if ev.type == "text" and ev.text:
                texts.append(ev.text)
            elif ev.type == "thinking" and ev.text:
                thinkings.append(ev.text)
            elif ev.type == "tool_call" and ev.tool_name:
                tool_calls.append(ev.raw)
                tool_names[ev.tool_name] = tool_names.get(ev.tool_name, 0) + 1
            elif ev.type == "final":
                if ev.text:
                    final_text = ev.text
                # usage 在 dsh final event 上(fallback 路径,大多数时间 dsh 不上报 usage 字段)
                if ev.usage:
                    for k, v in ev.usage.items():
                        if isinstance(v, (int, float)):
                            usage_acc[k] = usage_acc.get(k, 0) + int(v)
            elif ev.type == "error":
                error_str = ev.error or "unknown"

        return {
            "session_id": session_id_out,
            "duration_s": round(time.monotonic() - t0, 2),
            "text_segments": len(texts),
            "thinking_segments": len(thinkings),
            "tool_call_count": len(tool_calls),
            "tool_calls_by_name": tool_names,
            "token_usage": usage_acc,
            "final_text": final_text,
            "error": error_str,
            "ok": error_str is None,
        }


# ===================================================================== 可选运行经验捕获


def _disabled_dsh_capture(
    agent: str, thread_id: str, execution_id: str,
    artifact_dir: Path, origin: str,
):
    from deeptutor.testlab_backend.agents.web_mcp.dsh_run_capture import DshRunCapture

    return DshRunCapture(
        agent=agent, thread_id=thread_id, execution_id=execution_id,
        artifact_dir=artifact_dir, origin=origin, enabled=False,
    )


def skill_manifest_sha256(skill_roots: list[Path]) -> str:
    digest = hashlib.sha256()
    for index, root in enumerate(sorted(skill_roots, key=lambda path: path.as_posix())):
        for skill_file in sorted(root.rglob("SKILL.md")):
            relative = skill_file.relative_to(root).as_posix().encode("utf-8")
            digest.update(index.to_bytes(2, "big") + relative + b"\0" + skill_file.read_bytes())
    return digest.hexdigest()


async def begin_dsh_capture(
    *, agent: str, thread_id: str, execution_id: str,
    artifact_dir: Path, origin: str = "production",
    skill_manifest_sha256: str = "", learning_active: bool = False,
):
    """学习副作用失败不得阻断主对话，且评估永远直接禁用。"""
    if origin != "production" or not learning_active:
        return _disabled_dsh_capture(agent, thread_id, execution_id, artifact_dir, origin)
    from deeptutor.testlab_backend.agents.web_mcp.dsh_run_capture import DshRunCapture

    try:
        return await DshRunCapture.begin(
            agent=agent, thread_id=thread_id, execution_id=execution_id,
            artifact_dir=artifact_dir, origin=origin,
            skill_manifest_sha256=skill_manifest_sha256,
        )
    except Exception:
        logger.warning(
            "[dsh-exec] 无法开始经验捕获，继续普通对话: execution=%s",
            execution_id, exc_info=True,
        )
        return _disabled_dsh_capture(agent, thread_id, execution_id, artifact_dir, origin)


async def finish_dsh_capture(capture: Any, **kwargs) -> None:
    """进程清理后只结束一次；记录与入队异常仅告警并保留主回答。"""
    try:
        await capture.finish(**kwargs)
    except Exception:
        logger.warning(
            "[dsh-exec] 无法完成经验捕获，保留普通对话结果: execution=%s",
            getattr(capture, "execution_id", ""), exc_info=True,
        )


# ===================================================================== 单测/手测入口

async def _demo() -> None:
    """手测运行: python -m deeptutor.testlab_backend.agents.web_mcp.dsh_executor '打开 example.com 截图'"""
    import sys
    if len(sys.argv) < 2:
        print("usage: python -m deeptutor.testlab_backend.agents.web_mcp.dsh_executor '<task>'")
        return
    task = sys.argv[1]
    executor = DshWebAgentExecutor()
    async for ev in executor.stream_chat(task):
        print(f"[{ev.type}] {ev.tool_name or ev.text or ev.raw}", flush=True)


if __name__ == "__main__":
    asyncio.run(_demo())
