#!/usr/bin/env python3
"""Testlab 本地/服务器三件套启动器(纯标准库,Windows + Linux 通用)。

服务:
  backend   :8200  uvicorn deeptutor.api.main:app    健康 /api/v2/auth/me
  langgraph :2026  scripts/start_langgraph_2026.py    健康 /ok
  web       :3782  node ./scripts/dev.mjs -p 3782     健康 /testlab/projects

端口来自 .env 的 TESTLAB_BACKEND_PORT、TESTLAB_LANGGRAPH_PORT、
TESTLAB_FRONTEND_PORT、TESTLAB_LG_WORKER_PORT（默认如下；.env 优先于临时环境，未配置时环境可补充）。
worker 健康端口从基准值依次递增，默认 2027、2028。

用法:
  python scripts/testlab_stack.py prepare [准备参数]   # 首次部署；参数见 prepare --help
  python scripts/testlab_stack.py start                 # 后台起全部(已在跑的自动跳过)
  python scripts/testlab_stack.py start --only 8200     # 只起某一个;完整流程用 start 不带 --only
  python scripts/testlab_stack.py start --no-mcp        # 显式跳过 MCP 编排,最终状态标记降级
  python scripts/testlab_stack.py start --foreground    # 前台起并跟随日志,Ctrl+C 一起停
  python scripts/testlab_stack.py status                # 进程 + 健康检查
  python scripts/testlab_stack.py stop                  # 停全部
  python scripts/testlab_stack.py restart               # 全停再起

DeepSeek Harness headless 入口(B 档 A/B 试验):
  python scripts/testlab_stack.py dsh "用一句话列出你的工具"
  python scripts/testlab_stack.py dsh "打开 https://www.baidu.com 截首屏存 baidu_home.png"
  → 直接调 vendor/deepseek-harness/apps/cli/lib/bin.js, profile=headless,
    patch=data/dsh_profile_web_agent/cordis.patch.yml,
    DSH_HOME=data/dsh_profile_web_agent/home。
  → 网关/key 由 .credentials.yaml 与 .env 提供(KIMI_K3_API_KEY)。

默认启动链:
  .env 指定的 PostgreSQL（新部署隔离资源，或显式迁移的旧部署）-> backend :8200 健康
  -> 前端依赖/构建/standalone -> enabled MCP -> LangGraph :2026 -> queue workers。
  web_mode=start 时,若需要启动新前端,自动安装缺失的
  web 依赖,按源码与公开环境 fingerprint 复用或构建生产产物,再发布到
  web/.next-web。健康前端直接复用,不替换其运行目录。

  rag 是平台内置 rag_kb_query 能力,不启动旧的 8008 FastMCP,只登记其原生工具;
  真实检索属于 agent 执行域,不是 MCP transport 握手。
  process_alive 仅代表 MCP 进程/端口状态,不代表工具调用已验收。stdio、
  没有 command 的远程服务不需要 launcher 拉起;所有 enabled 项都要通过
  客户端连接并读取工具列表。该握手不等于业务工具调用已验收。
  MCP 注册表不可读、已启用托管项启动或工具握手失败时完整 start 返回非零,不继续
  启动 LangGraph/worker。status 同时呈现 HTTP 服务与 enabled MCP。

Linux 部署提示:
  - 首次启动自动执行 npm run build;无需手工预制生产 frontend;
  - 需要开机自启时把 `start --foreground` 交给 systemd/supervisor 托管即可。

补充:
  - --web-mode dev 才使用 Next 开发服务器,仅建议前端调试使用;
  - 构建只写 web/.next-build，不修改 web/.next-web 中运行的 standalone；
  - restart --only 3782 按需构建并把 standalone 复制到 .next-web 再启动。
"""

from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import signal
import shlex
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from contextlib import contextmanager

REPO_ROOT = Path(__file__).resolve().parent.parent
# Preparation must reach its stdlib-only CLI before application imports. This
# also makes `prepare --help` work in a fresh checkout without a .venv.
if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "prepare":
    raise SystemExit(subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "prepare_testlab.py"), *sys.argv[2:]],
        cwd=REPO_ROOT,
        check=False,
    ).returncode)
PROJECT_TEMP = REPO_ROOT / "data" / "tmp"
PROJECT_TEMP.mkdir(parents=True, exist_ok=True)
# Set a writable temp root before importing service modules. Windows launcher
# helpers may create locks or IPC state during import or PID-record cleanup.
os.environ["TEMP"] = str(PROJECT_TEMP)
os.environ["TMP"] = str(PROJECT_TEMP)
# Support `python scripts/testlab_stack.py` with a system interpreter too:
# Python initially adds only scripts/, not the source project root.
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
from deeptutor.runtime.home import DEEPTUTOR_HOME_ENV
os.environ[DEEPTUTOR_HOME_ENV] = str(REPO_ROOT)

from deeptutor.runtime.frontend_settings import source_frontend_settings
from deeptutor.runtime.testlab_env import read_public_env, testlab_env_file, testlab_ports
_DEPLOYMENT_ENV_KEYS = (
    "AUTH_ENABLED", "DEEPTUTOR_AUTH_ENABLED", "NEXT_PUBLIC_AUTH_ENABLED",
    "AUTH_DISABLED", "NEXT_PUBLIC_AUTH_DISABLED", "SECRET_KEY",
    "POSTGRES_HOST", "POSTGRES_PORT", "POSTGRES_USER", "POSTGRES_PASSWORD",
    "POSTGRES_DB", "POSTGRES_URI", "DATABASE_URI", "REDIS_URI",
    "PLATFORM_REST_URL", "LANGGRAPH_API_URL", "LANGGRAPH_API_EXTERNAL_URL",
    "NEXT_PUBLIC_API_BASE_EXTERNAL", "NEXT_PUBLIC_API_BASE",
    "TESTLAB_BACKEND_PORT", "TESTLAB_LANGGRAPH_PORT",
    "TESTLAB_FRONTEND_PORT", "TESTLAB_LG_WORKER_PORT", "TESTLAB_LG_WORKERS",
    "TESTLAB_POSTGRES_CONTAINER", "TESTLAB_PREPARED_SERVICES",
)
_saved_deployment_environment = read_public_env(testlab_env_file(REPO_ROOT))
for _key in _DEPLOYMENT_ENV_KEYS:
    if _key in _saved_deployment_environment:
        os.environ[_key] = _saved_deployment_environment[_key]
from deeptutor.runtime.postgres_dependency import (
    PostgresDependencyError,
    configured_target,
    ensure_postgres,
)


def ensure_testlab_dependencies(services: list[Service]) -> None:
    """Restore the shared PG before either backend or LangGraph needs it."""
    if not any(service.key in {"backend_8200", "langgraph_2026"} for service in services):
        return
    print(f"▶ PostgreSQL ({configured_target()})", flush=True)
    target, message = ensure_postgres()
    print(f"  ✅ {target}: {message}", flush=True)


def _ensure_web_dependencies(source: Path, npm: str) -> None:
    """Install only missing Node dependencies, regardless of caller Python."""
    if (source / "node_modules").exists():
        return
    if not (source / "package.json").is_file():
        raise RuntimeError(f"前端源码不完整，缺少 {source / 'package.json'}")
    action = "ci" if (source / "package-lock.json").is_file() else "install"
    print(f"  ▶ web/node_modules 不存在，执行 npm {action}", flush=True)
    result = subprocess.run([npm, action], cwd=source, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"npm {action} 失败，退出码 {result.returncode}")


def _run_web_build(
    source: Path,
    npm: str,
    *,
    api_base: str,
    auth_enabled: bool,
    dist_dir: str,
    foreground: bool = False,
) -> None:
    """Load full application dependencies only in the project interpreter."""
    command = source_python_command(
        REPO_ROOT, ["-m", "deeptutor.runtime.production_build"]
    )
    command += [
        str(source), npm, api_base, "true" if auth_enabled else "false", dist_dir,
    ]
    env = dict(os.environ, PYTHONUTF8="1")
    configure_source_runtime(env, REPO_ROOT)
    if foreground:
        # A hosted foreground build keeps compiler diagnostics on the same
        # redirected output. This governs creation flags, never detachment.
        env["DEEPTUTOR_FOREGROUND_LAUNCH"] = "1"
    result = subprocess.run(command, cwd=REPO_ROOT, env=env, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"生产前端构建失败，退出码 {result.returncode}")


from deeptutor.runtime.standalone_runtime import (
    DEFAULT_PRODUCTION_DIST_DIR,
    DEFAULT_STANDALONE_RUNTIME_DIRNAME,
    prepare_standalone_runtime,
)
from deeptutor.runtime.source_python import (
    configure_source_runtime,
    source_python,
    source_python_command,
)
from deeptutor.testlab_backend.agents.web_mcp.shared_browser import (
    browser_process_facts as shared_browser_facts,
    browser_process_matches, browser_root, managed_browser_identity, probe_cdp,
    _process_query as shared_browser_process_query,
    profile_dir, register_browserskill_instance, write_browser_owner,
)


def reexec_in_project_runtime(argv: list[str] | None = None) -> None:
    """Always enter the base interpreter before importing application packages.

    The bootstrap above deliberately uses only the standard library. This keeps
    the documented command independent of a globally activated venv, preserves
    its existing dependencies, and avoids the Windows venv trampoline.
    """
    if os.environ.get("DEEPTUTOR_TESTLAB_RUNTIME_READY") == "1":
        return
    # The explicit marker prevents recursion even when the host has a
    # PYTHONPATH override; normal status/start tests never enter this branch.
    command = source_python_command(REPO_ROOT, [str(Path(__file__).resolve()), *(argv or sys.argv[1:])])
    env = dict(os.environ)
    configure_source_runtime(env, REPO_ROOT)
    env["DEEPTUTOR_TESTLAB_RUNTIME_READY"] = "1"
    temp_root = REPO_ROOT / "data" / "tmp"
    temp_root.mkdir(parents=True, exist_ok=True)
    env["TEMP"] = str(temp_root)
    env["TMP"] = str(temp_root)
    raise SystemExit(subprocess.run(command, cwd=REPO_ROOT, env=env, check=False).returncode)


LOG_DIR = REPO_ROOT / "logs"
RUN_DIR = LOG_DIR / "pids"
IS_WINDOWS = sys.platform == "win32"
# 需要先优雅关闭再强杀的服务:后端 lifespan 收尾要落库释放宿主租约
GRACEFUL_STOP_KEYS = frozenset({"backend_8200"})
GRACEFUL_STOP_SECONDS = 12.0
if __name__ == "__main__":
    reexec_in_project_runtime()

# 沙箱/代理环境常把请求劫持走代理,本地探活必须绕开
PROXY_ENV_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "NO_PROXY",
    "no_proxy",
)


def _venv_python() -> Path:
    """Use the host-token-preserving base interpreter with the existing venv."""
    return source_python(REPO_ROOT)[0]


@dataclass
class Service:
    key: str
    name: str
    port: int
    health_path: str
    command: list[str] = field(default_factory=list)
    log_path: Path | None = field(default=None, repr=False)
    cwd: Path = REPO_ROOT
    startup_timeout: float = 90.0
    # 307/302 也算活着(前端根路径会重定向)
    ok_status: tuple[int, ...] = (200,)
    # 追加注入子进程的环境变量(如 LANGGRAPH_API_ONLY)
    extra_env: dict[str, str] = field(default_factory=dict)

    @property
    def pid_file(self) -> Path:
        return RUN_DIR / f"{self.key}.pid"

    @property
    def log_file(self) -> Path:
        return self.log_path or LOG_DIR / f"{self.key}.log"

    @property
    def health_url(self) -> str:
        return f"http://127.0.0.1:{self.port}{self.health_path}"


def _web_command(web_mode: str, frontend_port: int = 3782) -> list[str]:
    node = shutil.which("node") or "node"
    if web_mode == "start":
        runtime = REPO_ROOT / "web" / DEFAULT_STANDALONE_RUNTIME_DIRNAME
        return [node, str(runtime / "server.js")]
    # dev 模式绕开 npm predev(会批量删 public/pdfjs/cmaps)
    return [node, "./scripts/dev.mjs", "-p", str(frontend_port)]


def _build_web_runtime(*, foreground: bool = False) -> tuple[Path, str]:
    """Prepare dependencies and a completed build without touching the live web."""
    source = REPO_ROOT / "web"
    dist_dir = os.environ.get("DEEPTUTOR_NEXT_DIST_DIR", DEFAULT_PRODUCTION_DIST_DIR)
    npm = shutil.which("npm")
    node = shutil.which("node")
    if not npm or not node:
        raise RuntimeError("生产前端需要 Node.js 20+ 与 npm 在 PATH 中")
    print("  ▶ 检查前端依赖与生产构建 fingerprint", flush=True)
    _ensure_web_dependencies(source, npm)
    api_base, auth_enabled = source_frontend_settings(REPO_ROOT)
    _run_web_build(
        source, npm, api_base=api_base, auth_enabled=auth_enabled, dist_dir=dist_dir,
        foreground=foreground,
    )
    return source, dist_dir


def _prepare_web_runtime(*, foreground: bool = False) -> None:
    source, dist_dir = _build_web_runtime(foreground=foreground)
    prepare_standalone_runtime(source, dist_dir=dist_dir)


def build_services(web_mode: str = "start") -> list[Service]:
    # 独立 worker 进程数(共享 PG 队列,FOR UPDATE SKIP LOCKED 原子认领):
    # 0 = 单进程内嵌队列(老行为);>0 时 :2026 退化纯 API(LANGGRAPH_API_ONLY=1),
    # 执行全部交给 langgraph_worker_N(健康端口 2027、2028...)。
    # 全局执行并发 = worker 数 × 每进程 8 槽(scripts/start_langgraph_2026.py)。
    ports = testlab_ports(REPO_ROOT)
    backend_port = ports["backend"]
    langgraph_port = ports["langgraph"]
    frontend_port = ports["frontend"]
    raw_workers = read_public_env(testlab_env_file(REPO_ROOT)).get("TESTLAB_LG_WORKERS") or "2"
    try:
        lg_workers = int(raw_workers)
    except ValueError as exc:
        raise RuntimeError("TESTLAB_LG_WORKERS 必须是非负整数") from exc
    if lg_workers < 0 or lg_workers > 2:
        raise RuntimeError("TESTLAB_LG_WORKERS 当前仅支持 0、1、2 个 worker")
    web_command = _web_command(web_mode, frontend_port)
    services = [
        Service(
            key="backend_8200",
            name=f"backend :{backend_port}",
            port=backend_port,
            health_path="/api/v2/auth/me",
            command=source_python_command(REPO_ROOT, [
                "-m", "uvicorn", "deeptutor.api.main:app", "--host", "0.0.0.0",
                "--port", str(backend_port),
            ]),
            startup_timeout=120.0,
            extra_env={"DEEPTUTOR_ENABLE_TESTLAB": "1"},
        ),
        Service(
            key="langgraph_2026",
            name=f"langgraph :{langgraph_port}",
            port=langgraph_port,
            health_path="/ok",
            command=source_python_command(REPO_ROOT, ["scripts/start_langgraph_2026.py"]),
            startup_timeout=150.0,
            extra_env={
                "TESTLAB_LANGGRAPH_PORT": str(langgraph_port),
                "TESTLAB_FRONTEND_PORT": str(frontend_port),
                **({"LANGGRAPH_API_ONLY": "1"} if lg_workers else {}),
            },
        ),
        Service(
            key="web_3782",
            name=f"web :{frontend_port}",
            port=frontend_port,
            health_path="/testlab/projects",
            command=web_command,
            cwd=Path(web_command[-1]).parent if web_mode == "start" else REPO_ROOT / "web",
            startup_timeout=180.0,
            ok_status=(200, 307, 308),
            # standalone server.js 不解析 -p/--port,只读 PORT/HOSTNAME 环境变量;
            # middleware 里 resolveBackendApiBase() 需要 BACKEND_PORT(找不到会回落到
            # 默认 http://127.0.0.1:8001,把 /api/* 全部代理到错的端口 → 501)
            extra_env=(
                {"PORT": str(frontend_port), "HOSTNAME": "127.0.0.1", "BACKEND_PORT": str(backend_port)}
                if web_mode == "start"
                else {}
            ),
        ),
    ]
    for idx in range(1, lg_workers + 1):
        port = ports["worker"] + idx - 1
        if port > 65535 or port in {
            ports["backend"], ports["langgraph"], ports["frontend"],
        }:
            raise RuntimeError("queue worker 端口越界或与其他 TestLab 服务重复")
        services.append(
            Service(
                key=f"langgraph_worker_{idx}",
                name=f"lg-worker :{port}",
                port=port,
                health_path="/ok",
                command=source_python_command(
                    REPO_ROOT, ["scripts/start_langgraph_worker.py", str(port)],
                ),
                startup_timeout=150.0,
            )
        )
    return services


def shared_chrome_enabled() -> bool:
    # Browser creation belongs to a concrete Web run, not platform boot. Explicit
    # legacy browser-login can still opt into the separate management command.
    return os.environ.get("TESTLAB_ENABLE_SHARED_CHROME", "0").strip().lower() not in ("0", "false", "no")


def chrome_cdp_port() -> int:
    from deeptutor.testlab_backend.agents.web_mcp.shared_browser import cdp_endpoint
    from urllib.parse import urlparse
    return int(urlparse(cdp_endpoint()).port)


def find_test_chrome() -> Path | None:
    configured = os.environ.get("TESTLAB_CHROME_EXECUTABLE", "").strip()
    if configured:
        path = Path(configured)
        if not path.is_file():
            raise RuntimeError("TESTLAB_CHROME_EXECUTABLE 不是有效的 Chrome 可执行文件")
        if path.name.lower() not in {"chrome.exe", "chrome", "chromium", "chromium-browser"}:
            raise RuntimeError(
                f"TESTLAB_CHROME_EXECUTABLE 不是 Chrome 浏览器程序: {path.name}；"
                "不得把脚本宿主或进程查看器当作测试浏览器"
            )
        return path
    candidates = [shutil.which(name) for name in ("chrome", "google-chrome", "chromium", "chromium-browser")]
    if os.name == "nt":
        for variable in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            root = os.environ.get(variable)
            if root:
                candidates.append(str(Path(root) / "Google" / "Chrome" / "Application" / "chrome.exe"))
    paths = [Path(item) for item in candidates if item and Path(item).is_file()]
    return paths[0] if paths else None


def shared_chrome_service(executable: Path) -> Service:
    return Service(
        key="shared_chrome", name=f"test Chrome :{chrome_cdp_port()}",
        port=chrome_cdp_port(), health_path="/json/version",
        command=[str(executable), f"--remote-debugging-port={chrome_cdp_port()}",
                 "--remote-debugging-address=127.0.0.1", f"--user-data-dir={profile_dir()}",
                 "--no-first-run", "--no-default-browser-check", "--new-window", "about:blank"],
        startup_timeout=30.0,
    )


def _recover_spawned_chrome(service: Service) -> bool:
    """Finish a failed registration without adopting arbitrary CDP listeners."""
    import datetime as dt
    import re

    record = read_pid_record(service)
    if not record or not isinstance(record.get("pid"), int) or record["pid"] <= 0:
        return False
    pid = record["pid"]
    launch_id = record.get("launch_id")
    if (not isinstance(launch_id, str) or not launch_id
            or not isinstance(record.get("cmd"), list)
            or any(not isinstance(arg, str) for arg in record["cmd"])):
        return False
    if subprocess.list2cmdline(record["cmd"]) != subprocess.list2cmdline(service.command):
        return False
    query = shared_browser_process_query(pid)
    if query.error or query.facts is None:
        print(f"  · Chrome 恢复查询未完成: {query.error or 'process_absent'}", flush=True)
        return False
    created_at = query.facts.get("created_at")
    if (not isinstance(created_at, (int, float))
            or abs(float(record.get("created_at", 0)) - created_at) > 1.0
            or browser_process_matches(pid, owner=query.facts, facts=query.facts) is not True):
        return False
    # A bare wall-clock block is insufficient for Shell hosts: milliseconds are
    # necessary to bind the child snapshot to the generation journal.
    launches = []
    try:
        for line in (browser_root() / "chrome-launches.jsonl").read_text(
            encoding="utf-8", errors="replace",
        ).splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if (event.get("launch_id") == launch_id and event.get("pid") == pid
                    and event.get("phase") == "spawned"
                    and abs(float(event.get("created_at", 0)) - created_at) <= 1.0):
                launches.append(event)
    except (OSError, TypeError, ValueError):
        return False
    if len(launches) != 1:
        return False
    # Retain the paired low-level start/spawn log as a second, separate proof;
    # the launch journal provides the generation ID absent from legacy records.
    pattern = re.compile(
        r"===== \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} start: (\S.*) =====\r?\n"
        r"\[spawn\] shared_chrome: (?:Windows Shell|breakaway OK) pid=(\d+)(?=\r?\n)"
    )
    try:
        matches = list(pattern.finditer(service.log_file.read_text(encoding="utf-8", errors="replace")))
    except OSError:
        return False
    if not matches or int(matches[-1].group(2)) != pid:
        return False
    if matches[-1].group(1) not in {
        subprocess.list2cmdline(service.command), " ".join(service.command),
    }:
        return False
    try:
        write_pid(service, pid, facts=query.facts, launch_id=launch_id)
        write_browser_owner(pid, facts=query.facts, launch_id=launch_id)
        verified = managed_browser_identity()
        if (not verified or verified["pid"] != pid
                or verified.get("launch_id") != launch_id
                or abs(float(verified["created_at"]) - created_at) > 1.0):
            return False
        probe_cdp()
    except KeyError:
        return False
    except (ValueError, OSError, RuntimeError) as exc:
        try:
            with service.log_file.open("a", encoding="utf-8") as log:
                log.write(f"[registration-failed] pid={pid}: {type(exc).__name__}: {exc}\n")
        except OSError:
            pass
        return False
    print(f"✅ 平台专用 Chrome 已补登记并复用 (PID {pid})")
    return True


def ensure_shared_chrome_cli() -> int:
    """Only this module launches/reuses the one managed test Chrome."""
    chrome_ownership_lock()
    try:
        return ensure_shared_chrome_unlocked()
    finally:
        chrome_ownership_release()


def _owned_chrome_snapshot(pid: int) -> dict:
    query = shared_browser_process_query(pid)
    if query.error or query.facts is None:
        raise RuntimeError(f"Chrome PID {pid} 已退出或身份查询未完成，拒绝登记")
    if browser_process_matches(pid, owner=query.facts, facts=query.facts) is not True:
        raise RuntimeError(f"Chrome PID {pid} 不是预期的根进程/专用 profile，拒绝登记")
    return query.facts


class LaunchedChrome:
    """A process handle for the real Chrome, not the short-lived Node runner."""

    def __init__(
        self, pid: int, runner: subprocess.Popen | None = None,
        acknowledgement_file: Path | None = None,
    ):
        self.pid = pid
        self.runner = runner
        self.acknowledgement_file = acknowledgement_file
        self.returncode = None
        self.committed = False
        self.closed = False

    def poll(self) -> int | None:
        if self.returncode is not None:
            return self.returncode
        if not pid_alive(self.pid):
            self.returncode = 0
        return self.returncode

    def commit(self) -> None:
        """Release only after this exact Chrome generation is registered."""
        self._signal("committed")
        self.committed = True

    def abort(self) -> None:
        self._signal("aborted")

    def _signal(self, phase: str) -> None:
        if self.acknowledgement_file is None:
            return
        path = self.acknowledgement_file
        temporary = path.with_name(path.name + ".tmp")
        try:
            temporary.write_text(json.dumps({"phase": phase, "pid": self.pid}))
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def close(self) -> None:
        # Idempotent: exception and finalization can share the same release.
        if self.closed:
            return
        self.closed = True
        # The failure path also releases the short-lived Node helper without
        # killing an unidentified process. Runner result cleanup is separate.
        if not self.committed and self.acknowledgement_file is not None:
            self.abort()
        if self.runner is not None:
            close = getattr(self.runner, "close", None)
            if close is not None:
                close()
            elif self.runner.stdout is not None:
                self.runner.stdout.close()
        if self.acknowledgement_file is not None and (
            self.runner is None or getattr(self.runner, "returncode", None) is not None
        ):
            self.acknowledgement_file.unlink(missing_ok=True)


class WindowsChromeLaunchRunner:
    """Wait for one result file from a WMI-hosted one-shot Node runner.

    WMI hosts the one-shot runner outside the caller's Job, as in the MIT
    SawyerHood/dev-browser Windows daemon fallback. The argument list is quoted
    by subprocess.list2cmdline, never pasted into an interpolated command.
    Closing this object never terminates Chrome; identity checks remain in
    ensure_shared_chrome_unlocked after the bounded JSON result is returned.
    """

    def __init__(self, command: list[str], cwd: Path, result_file: Path):
        self.command = command
        self.result_file = result_file
        self.stdout = io.StringIO()
        self.returncode: int | None = None
        self.pid = 0
        quoted = subprocess.list2cmdline(command).replace("'", "''")
        directory = str(cwd).replace("'", "''")
        self._creation_log = LOG_DIR / "chrome-launcher-wmi.log"
        log_path = str(self._creation_log).replace("'", "''")
        script = (
            "$ErrorActionPreference='Stop';"
            "$s=([wmiclass]'Win32_ProcessStartup').CreateInstance();$s.ShowWindow=0;"
            f"$r=([wmiclass]'Win32_Process').Create('{quoted}','{directory}',$s);"
            "if($null -eq $r -or [int]$r.ReturnValue -ne 0){"
            "if($null -eq $r){exit 1}else{exit ([int]$r.ReturnValue)}};"
            f"Add-Content -LiteralPath '{log_path}' -Encoding UTF8 "
            "-Value ('{pid=' + [string]$r.ProcessId + '}');"
            "$o=[ordered]@{pid=[int]$r.ProcessId};$o|ConvertTo-Json -Compress"
        )
        try:
            checkout = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "-"],
                input=script.encode("utf-8"), capture_output=True, timeout=15, check=False,
            )
        except OSError as exc:
            raise RuntimeError(f"无法调用本机 WMI 启动 Chrome: {exc}") from exc
        if checkout.returncode != 0:
            detail = checkout.stderr.decode("utf-8", errors="replace").strip()[-500:]
            raise RuntimeError(f"本机 WMI 创建 Chrome 启动器失败（{checkout.returncode}）: {detail}")
        try:
            lines = checkout.stdout.decode("utf-8-sig").strip().splitlines()
            value = json.loads(lines[-1])
            if type(value.get("pid")) is not int or value["pid"] <= 0:
                raise ValueError("invalid runner pid")
            self.pid = value["pid"]
        except (ValueError, TypeError, KeyError, IndexError, json.JSONDecodeError) as exc:
            raise RuntimeError("本机 WMI 未返回可核验的 Node 启动器 PID") from exc

    def _poll(self) -> int | None:
        if self.returncode is not None:
            return self.returncode
        query = shared_browser_process_query(self.pid)
        if query.error:
            # Never turn an unavailable system query into permission to adopt
            # or kill a different PID. The outer deadline still bounds a wait.
            return None
        if query.facts is None:
            self.returncode = 1
            return self.returncode
        expected = str(self.result_file)
        if "--result-file" not in query.facts.get("command_line", "") \
                or expected not in query.facts.get("command_line", ""):
            self.returncode = 1
        return None

    def communicate(self, timeout: float | None = None) -> tuple[str, None]:
        deadline = time.monotonic() + (30.0 if timeout is None else timeout)
        while True:
            if self.result_file.is_file():
                output = self.result_file.read_text(encoding="utf-8")
                # WMI does not return a child handle. The real Chrome identity
                # is checked below; the Node helper is not needed after output.
                return output, None
            if self._poll() is not None:
                return "", None
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(self.command, timeout)
            time.sleep(0.1)

    def close(self) -> None:
        if self.stdout.closed:
            return
        self.stdout.close()
        # The helper normally exits in <=50ms after the owner commit. Never
        # hold up a failed cleanup for more than two seconds if the OS query is
        # unavailable, and never terminate an unidentified process here.
        deadline = time.monotonic() + 2.0
        while self.returncode is None and time.monotonic() < deadline:
            if self._poll() is not None:
                break
            time.sleep(0.05)
        for path in self.result_file.parent.glob(self.result_file.name + "*"):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise RuntimeError(f"无法清理本轮 Chrome 启动结果文件 {path.name}: {exc}") from exc


def launch_shared_chrome(service: Service, timeout: float) -> LaunchedChrome:
    """Call the pinned open-source library exactly once, with a bounded result.

    CDP readiness here is only adapter output validation. Identity, owner and
    profile matching remain mandatory after spawn, before publishing readiness.
    """
    node = shutil.which("node")
    if not node:
        raise RuntimeError("Chrome 开源启动器需要 Node.js >= 14.8；请将 node 加入 PATH")
    root = REPO_ROOT / "scripts" / "chrome_launcher"
    entry = root / "launch.mjs"
    if not (root / "node_modules" / "chrome-launcher" / "package.json").is_file():
        raise RuntimeError("Chrome 启动依赖尚未安装：npm ci --prefix scripts/chrome_launcher")
    port_argument = f"--remote-debugging-port={service.port}"
    expected_profile = f"--user-data-dir={profile_dir()}"
    try:
        port_index = service.command.index(port_argument)
        profile_index = service.command.index(expected_profile)
    except ValueError as exc:
        raise RuntimeError("Chrome 服务缺少精确的 CDP 端口或唯一专用 profile，拒绝启动") from exc
    # The launcher supplies port and profile. Fixed address/first-run flags are
    # already in the adapter; only pass through the remaining Chrome-only flags.
    owned_flags = {port_argument, expected_profile, "--remote-debugging-address=127.0.0.1"}
    extra = [
        value for value in service.command[1:]
        if value not in owned_flags and value != "about:blank"
    ]
    if port_index >= profile_index:
        raise RuntimeError("Chrome 端口和 profile 的服务参数顺序不符合固定启动契约")
    result_file = PROJECT_TEMP / ("chrome-launch-" + uuid.uuid4().hex + ".json")
    command = [
        node, str(entry), "start", "--executable", str(service.command[0]),
        "--profile", str(profile_dir()), "--port", str(service.port),
        "--result-file", str(result_file), "--log-dir", str(LOG_DIR), "--", *extra,
    ]
    acknowledgement_file = PROJECT_TEMP / ("chrome-ack-" + uuid.uuid4().hex + ".json")
    if IS_WINDOWS:
        command[command.index("--"):command.index("--")] = ["--ack-file", str(acknowledgement_file)]
    runner = None
    try:
        if IS_WINDOWS:
            # Only this one-shot runner uses the existing interactive WMI provider.
            # No application service supervisor is introduced by this adapter.
            runner = WindowsChromeLaunchRunner(command, root, result_file)
        else:
            runner = subprocess.Popen(
                command, cwd=root, env=child_env(), stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                encoding="utf-8", errors="replace", bufsize=1,
            )
        output, _ = runner.communicate(timeout=timeout)
        lines = output.splitlines()
        if len(lines) != 1:
            raise RuntimeError("Chrome 启动适配器必须只返回一条 ready/error JSON")
        try:
            result = json.loads(lines[0])
        except json.JSONDecodeError as exc:
            raise RuntimeError("Chrome 启动适配器返回的不是 JSON") from exc
        if not isinstance(result, dict):
            raise RuntimeError("Chrome 启动适配器结果必须是 JSON 对象")
        if result.get("phase") == "error":
            message = result.get("error")
            if not isinstance(message, str) or not message.strip():
                raise RuntimeError("Chrome 启动失败，但未返回有效错误说明")
            raise RuntimeError(f"google/chrome-launcher 启动失败：{message[:2000]}")
        if (result.get("phase") != "ready"
                or type(result.get("pid")) is not int or result["pid"] <= 0
                or result.get("port") != service.port
                or Path(str(result.get("profile") or "")) != profile_dir()):
            raise RuntimeError("Chrome 启动适配器返回的 PID/profile/CDP 契约不一致")
        # Owner registration, not an arbitrary fixed delay, releases the helper.
        # Return the real Chrome PID, not the one-shot Node runner. Process
        # identity, creation time and profile are verified by the caller next.
        return LaunchedChrome(
            result["pid"], runner=runner if IS_WINDOWS else None,
            acknowledgement_file=acknowledgement_file if IS_WINDOWS else None,
        )
    except subprocess.TimeoutExpired as exc:
        # WMI returns a PID, not a child handle. The adapter's own result file
        # is disposable, but no unknown PID is killed in the timeout path.
        raise RuntimeError("google/chrome-launcher 等待结果超时；未登记任何 Chrome") from exc
    except OSError as exc:
        raise RuntimeError(f"无法运行 chrome-launcher: {exc}") from exc
    finally:
        # Keep the Windows helper in LaunchedChrome until owner commit. POSIX
        # reports ready only after its library poll, so its runner may exit now.
        if runner is not None:
            close = getattr(runner, "close", None)
            if close is not None:
                close()
            elif runner.stdout is not None:
                runner.stdout.close()
        try:
            result_file.unlink()
        except FileNotFoundError:
            pass


def terminate_owned_chrome(service: Service, launch: LaunchedChrome, timeout: float = 15.0) -> bool:
    """Explicit same-generation stop; never implicitly used by a foreground exit."""
    query = shared_browser_process_query(launch.pid)
    if query.error or query.facts is None or browser_process_matches(
        launch.pid, owner=query.facts, facts=query.facts,
    ) is not True:
        return False
    if IS_WINDOWS:
        subprocess.run(["taskkill", "/PID", str(launch.pid), "/T", "/F"], check=False)
    else:
        try:
            os.killpg(os.getpgid(launch.pid), signal.SIGTERM)
        except OSError:
            os.kill(launch.pid, signal.SIGTERM)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if launch.poll() is not None:
            return True
        time.sleep(0.2)
    return False


def ensure_shared_chrome_unlocked() -> int:
    executable = find_test_chrome()
    if executable is None:
        raise RuntimeError("找不到 Chrome；请设置 TESTLAB_CHROME_EXECUTABLE")
    service = shared_chrome_service(executable)
    identity = managed_browser_identity()
    if identity:
        query = shared_browser_process_query(identity["pid"])
        if query.error:
            raise RuntimeError(
                f"已登记 Chrome 的 PID {identity['pid']} 查询未完成（{query.error}），拒绝清理或替换"
            )
        if query.facts is not None and browser_process_matches(
            identity["pid"], owner=identity, facts=query.facts,
        ) is True:
            probe_cdp()
            print(f"✅ 平台专用 Chrome 已复用 (PID {identity['pid']})")
            return 0
        retire_chrome_owner(identity["pid"])
        clear_pid(service, expected_pid=identity["pid"])
    if health_ok(service) or port_in_use(service.port):
        # A process may survive a failed registration. Recover it only if the
        # launcher's own spawn log, exact arguments, live PID and CDP all agree.
        if not _recover_spawned_chrome(service):
            raise RuntimeError("CDP 端口已有未核验进程，拒绝另开浏览器或复用其他 profile")
        return 0
    launch_id = uuid.uuid4().hex
    proc = None
    pid = -1
    try:
        proc = launch_shared_chrome(service, service.startup_timeout)
        pid = proc.pid
        # Public launcher waits for CDP, not for a persistent Windows owner.
        # Its spawned PID can be a short-lived profile controller. Only a
        # proven alive, root Chrome process may be registered as this launch.
        facts = _owned_chrome_snapshot(pid)
        if proc.poll() is not None:
            raise RuntimeError("开源启动器返回的 Chrome 进程已退出，拒绝登记其他窗口")
        record = read_pid_record(service)
        if record is not None:
            if (record.get("launch_id") != launch_id
                    or not isinstance(record.get("created_at"), (int, float))
                    or abs(float(record["created_at"]) - float(facts["created_at"])) > 1.0):
                raise RuntimeError("Chrome 本轮启动代际与当前进程快照不一致")
        else:
            register_spawned_process(service, proc, launch_id=launch_id)
        probe_cdp()
        write_browser_owner(pid, facts=facts, launch_id=launch_id)
        # Read the exact generation back; never leave a newly published but
        # unverified owner behind if persistence or an IAM policy rejects it.
        verified = managed_browser_identity()
        if verified is None or verified["pid"] != pid or verified.get("launch_id") != launch_id:
            raise RuntimeError("平台专用 Chrome 的身份登记回读失败，拒绝宣告就绪")
        append_chrome_launch_record({
            "launch_id": launch_id, "phase": "ready", "pid": pid,
            "launcher_pid": os.getpid(), "created_at": verified["created_at"],
        })
        proc.commit()
    except BaseException as exc:
        append_chrome_launch_record({
            "launch_id": launch_id, "phase": "failed", "pid": pid,
            "error_type": type(exc).__name__, "error": str(exc),
        })
        if isinstance(proc, LaunchedChrome):
            terminate_owned_chrome(service, proc)
        elif browser_process_matches(pid) is True:
            terminate(service, pid)
        clear_pid(service, expected_pid=pid)
        retire_chrome_owner(pid, launch_id=launch_id)
        close = getattr(proc, "close", None) if proc is not None else None
        if close is not None:
            close()
        raise
    finally:
        if proc is not None:
            if not proc.committed:
                proc.abort()
            proc.close()
            # If this invocation created a child which disappears with its root,
            # release ownership before other launchers encounter an orphaned PID.
            if proc.poll() is not None:
                clear_pid(service, expected_pid=pid)
                retire_chrome_owner(pid, launch_id=launch_id)
                append_chrome_launch_record({
                    "launch_id": launch_id, "phase": "exited", "pid": pid,
                    "exit_code": proc.returncode,
                })
    print(f"✅ 平台专用 Chrome 已就绪 (PID {pid}, profile={profile_dir()})")
    return pid


_CHROME_OWNERSHIP_HANDLE = None
_CHROME_OWNERSHIP_DEPTH = 0


def chrome_ownership_lock() -> None:
    """One entry owns Chrome start/stop; internal delegation may be reentrant."""
    global _CHROME_OWNERSHIP_HANDLE, _CHROME_OWNERSHIP_DEPTH
    if not IS_WINDOWS:
        return
    if _CHROME_OWNERSHIP_HANDLE is not None:
        _CHROME_OWNERSHIP_DEPTH += 1
        return
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
    kernel32.ReleaseMutex.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.CreateMutexW(None, False, r"Local\DeepTutorManagedChromeLauncher")
    if not handle:
        raise RuntimeError(f"无法创建 Chrome 启动互斥锁: {ctypes.get_last_error()}")
    result = kernel32.WaitForSingleObject(handle, 300000)
    if result not in {0, 0x80}:  # A prior crashed launcher releases an abandoned mutex.
        kernel32.CloseHandle(handle)
        raise RuntimeError(f"等待其他平台启动器超时: {result:#x};拒绝并发覆盖 Chrome 身份")
    _CHROME_OWNERSHIP_HANDLE = (kernel32, handle)
    _CHROME_OWNERSHIP_DEPTH = 1


def chrome_ownership_release() -> None:
    global _CHROME_OWNERSHIP_HANDLE, _CHROME_OWNERSHIP_DEPTH
    if _CHROME_OWNERSHIP_HANDLE is None:
        return
    _CHROME_OWNERSHIP_DEPTH -= 1
    if _CHROME_OWNERSHIP_DEPTH:
        return
    kernel32, handle = _CHROME_OWNERSHIP_HANDLE
    _CHROME_OWNERSHIP_HANDLE = None
    kernel32.ReleaseMutex(handle)
    kernel32.CloseHandle(handle)


def start_shared_chrome() -> int:
    return ensure_shared_chrome_cli()


def cmd_browser_login(args: argparse.Namespace) -> int:
    """The supplied ID must be independently verified in this profile's extension."""
    if not args.browser:
        print("❌ --browser 必填：请在平台专用 Chrome 窗口的 BrowserSkill 扩展中复制实例 ID")
        return 2
    from deeptutor.testlab_backend.api.v2.bsk_daemon import require_browserskill_ready
    import asyncio
    chrome_ownership_lock()
    try:
        ensure_shared_chrome_unlocked()
        status = asyncio.run(require_browserskill_ready())
        if len([item for item in status.browsers if not item.unresponsive and item.instance_id == args.browser]) != 1:
            raise RuntimeError("该 BrowserSkill 实例未连接或不可操作，请回到专用 Chrome 核对扩展状态")
        register_browserskill_instance(args.browser)
    except Exception as exc:
        print(f"❌ 无法核验并登记扩展实例: {exc}")
        return 1
    finally:
        chrome_ownership_release()
    print("✅ 已登记你在专用 Chrome 扩展中核验的实例；普通 DOM 仍受扩展 Automation 设置约束")
    return 0
# --------------------------------------------------------------------------- #
def child_env() -> dict[str, str]:
    """子进程环境:去掉代理与 PYTHONPATH(PYTHONPATH 会触发基座 sitecustomize 探针)。

    2026-11-15: 沙箱对 venv 子进程的 C:\\Users\\*\\Temp 写入返回 Permission denied,
    导致 tempfile.gettempdir() 抛 FileNotFoundError("No usable temporary directory"),
    deeptutor.modules.lifecycle 的 environment_lease 拿不到 lock 路径、backend 直接退出。
    这里把 TEMP/TMP 强制指到项目内可写目录,绕开沙箱重定向。
    """
    env = dict(os.environ)
    for key in PROXY_ENV_KEYS:
        env.pop(key, None)
    env.pop("PYTHONPATH", None)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("PYTHONUNBUFFERED", "1")
    env[DEEPTUTOR_HOME_ENV] = str(REPO_ROOT)
    # 项目内可写的 temp 目录,避免沙箱对系统 Temp 的写限制
    proj_tmp = REPO_ROOT / "data" / "tmp"
    proj_tmp.mkdir(parents=True, exist_ok=True)
    env["TEMP"] = str(proj_tmp)
    env["TMP"] = str(proj_tmp)
    if "TESTLAB_DSH_NODE_BIN" not in env:
        # Never bake a developer's absolute Node path into a public checkout.
        node = shutil.which("node")
        if node:
            env["TESTLAB_DSH_NODE_BIN"] = node
    configure_source_runtime(env, REPO_ROOT)
    return env


def wait_foreground_chrome(service: Service, proc, launch_id: str) -> int:
    """Wait outside the global Chrome transaction mutex."""
    rc = 1
    try:
        rc = proc.wait()
    except KeyboardInterrupt:
        if proc.poll() is None and browser_process_matches(proc.pid) is not True:
            raise RuntimeError("中断时 Chrome 身份已不可核验，拒绝按裸 PID 停止")
        rc = 0 if proc.poll() is not None or terminate(service, proc.pid) else 1
    finally:
        clear_pid(service, expected_pid=proc.pid)
        with service.log_file.open("a", encoding="utf-8") as log:
            log.write(f"[foreground] pid={proc.pid} exit_code={proc.returncode}\n")
        close = getattr(proc, "close", None)
        if close is not None:
            close()
    retire_chrome_owner(proc.pid, launch_id=launch_id)
    append_chrome_launch_record({
        "launch_id": launch_id, "phase": "exited", "pid": proc.pid, "exit_code": rc,
    })
    return rc


def run_foreground_service(service: Service) -> int:
    """Retain one launch handle; a failed creation has nothing to clean up."""
    launch_id = uuid.uuid4().hex if service.key == "shared_chrome" else None
    proc = spawn_process(service, foreground=True)
    rc = 1
    try:
        register_spawned_process(service, proc, launch_id=launch_id)
        if service.key == "shared_chrome":
            wait_chrome_ready(service, proc, service.startup_timeout)
            facts = shared_browser_process_query(proc.pid)
            if facts.error or facts.facts is None:
                raise RuntimeError("登记前必须获得同一 Chrome 进程的有效快照")
            write_browser_owner(proc.pid, facts=facts.facts, launch_id=launch_id)
            verified = managed_browser_identity()
            if verified is None or verified["pid"] != proc.pid or verified.get("launch_id") != launch_id:
                raise RuntimeError("平台专用 Chrome 的身份登记回读失败")
            append_chrome_launch_record({
                "launch_id": launch_id, "phase": "ready", "pid": proc.pid,
                "launcher_pid": os.getpid(), "created_at": verified["created_at"],
            })
            print(f"✅ 平台专用 Chrome 已就绪 (PID {proc.pid}, profile={profile_dir()})", flush=True)
        rc = proc.wait()
    except KeyboardInterrupt:
        if proc.poll() is None and browser_process_matches(proc.pid) is not True:
            raise RuntimeError("中断时 Chrome 身份已不可核验，拒绝按裸 PID 停止")
        rc = 0 if proc.poll() is not None or terminate(service, proc.pid) else 1
    except BaseException as exc:
        # register_spawned_process has already cleaned its incomplete child.
        # Only a later, positively identified generation may be terminated here.
        if proc.poll() is None and browser_process_matches(proc.pid) is True:
            terminate(service, proc.pid)
        clear_pid(service, expected_pid=proc.pid)
        if service.key == "shared_chrome":
            retire_chrome_owner(proc.pid, launch_id=launch_id)
        append_chrome_launch_record({
            "launch_id": launch_id, "phase": "failed", "pid": proc.pid,
            "error_type": type(exc).__name__, "error": str(exc),
        })
        raise
    finally:
        clear_pid(service, expected_pid=proc.pid)
        with service.log_file.open("a", encoding="utf-8") as log:
            log.write(f"[foreground] pid={proc.pid} exit_code={proc.returncode}\n")
        close = getattr(proc, "close", None)
        if close is not None:
            close()
    if service.key == "shared_chrome":
        retire_chrome_owner(proc.pid, launch_id=launch_id)
        append_chrome_launch_record({
            "launch_id": launch_id, "phase": "exited", "pid": proc.pid,
            "exit_code": rc,
        })
    return rc


def start_queue_worker(service: Service) -> int:
    """Plain foreground child for an approved supervisor; not a service itself."""
    if service.key not in {"langgraph_worker_1", "langgraph_worker_2"}:
        raise ValueError("前台托管只允许 queue worker")
    env = child_env()
    env.update(service.extra_env)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with service.log_file.open("a", encoding="utf-8", buffering=1) as log:
        proc = subprocess.Popen(
            service.command, cwd=str(service.cwd), env=env,
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
        )
        write_pid(service, proc.pid, fresh=True)
        try:
            rc = proc.wait()
        except KeyboardInterrupt:
            rc = 0 if terminate(service, proc.pid) else 1
        finally:
            clear_pid(service, expected_pid=proc.pid)
            log.write(f"[foreground] pid={proc.pid} exit_code={proc.returncode}\n")
        return rc


def port_in_use(port: int, timeout: float = 1.0) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def health_ok(service: Service, timeout: float = 3.0) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(service.health_url, timeout=timeout) as resp:
            return resp.status in service.ok_status
    except urllib.error.HTTPError as exc:  # 有状态码说明服务活着
        return exc.code in service.ok_status
    except Exception:  # noqa: BLE001 - 连不上/超时/证书错误都算不健康
        return False


def read_pid_record(service: Service) -> dict | None:
    try:
        payload = json.loads(service.pid_file.read_text(encoding="utf-8"))
        if isinstance(payload, dict) and int(payload["pid"]) > 0:
            return payload
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        pass
    return None


def process_command(pid: int) -> str:
    if os.name != "nt":
        return ""
    script = (
        "(Get-CimInstance Win32_Process -Filter 'ProcessId="
        + str(int(pid)) + "').CommandLine"
    )
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def pid_matches_service(service: Service, pid: int) -> bool | None:
    """Fail closed when identity cannot be verified; never kill by stale PID."""
    if not pid_alive(pid):
        return False
    if service.key == "shared_chrome":
        identity = managed_browser_identity()
        if identity is None or identity["pid"] != pid:
            return False
        return browser_process_matches(pid)
    record = read_pid_record(service) or {}
    if IS_WINDOWS:
        created_at = record.get("created_at")
        facts = shared_browser_facts(pid)
        if not facts:
            return None
        if created_at is None or abs(facts["created_at"] - float(created_at)) > 1.0:
            return False
    elif os.name == "nt" and os.environ.get("TESTLAB_STRICT_PROCESS_IDENTITY") == "1":
        raise RuntimeError(f"{service.key} Windows 身份核验不可用，拒绝动作")
    if service.key not in {"langgraph_worker_1", "langgraph_worker_2"}:
        return True
    if os.name != "nt":
        raise RuntimeError(f"{service.key} Windows 身份核验不可用，拒绝动作")
    arguments = process_command(pid)
    if service.command[-1:] != [str(service.port)]:
        return False
    if not arguments:
        return None
    # Existing platform records are themselves exact-argument contracts.
    return service_command_matches(service, arguments)


def listening_pid(port: int) -> int | None:
    """Resolve a listener without treating the port itself as process identity."""
    if not IS_WINDOWS:
        return None
    script = (
        "$OutputEncoding = [Console]::OutputEncoding = [Text.Encoding]::UTF8; "
        "$addresses = @('127.0.0.1', '::1', '0.0.0.0', '::'); "
        f"$connections = Get-NetTCPConnection -LocalPort {int(port)} -State Listen "
        "-ErrorAction SilentlyContinue | Where-Object { $_.LocalAddress -in $addresses }; "
        "$owners = @($connections | Select-Object -ExpandProperty OwningProcess -Unique); "
        "if ($owners.Count -eq 1) { $owners[0] }"
    ).encode("utf-8")
    try:
        checked = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "-"],
            input=script, capture_output=True, timeout=5, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if checked.returncode != 0:
        return None
    try:
        pid = int(checked.stdout.decode("utf-8-sig").strip())
        return pid if pid > 0 else None
    except (UnicodeDecodeError, ValueError):
        return None


def service_command_matches(service: Service, arguments: str) -> bool | None:
    """One exact command line, not substrings such as 2027 matching another PID."""
    if not arguments:
        return None
    try:
        expected = subprocess.list2cmdline(service.command)
        return arguments.strip() == expected
    except (TypeError, ValueError):
        return False


def read_pid(service: Service) -> int | None:
    """Read only a current-generation identity, never implicitly adopt an old PID.

    Missing creation time is a management-readiness failure, not proof that the
    process is absent. Recovery/rotation must make an explicit verified choice.
    """
    record = read_pid_record(service)
    if record is None:
        return None
    pid = int(record["pid"])
    if (
        service.key.startswith("langgraph_")
        and IS_WINDOWS and record.get("created_at") is None and pid_alive(pid)
    ):
        raise RuntimeError(
            f"{service.key} PID {pid} 是缺少进程创建时间的旧代记录；"
            "restart 可核验接管，普通 start/status 不把旧进程视作新代码"
        )
    return pid if pid_matches_service(service, pid) else None


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if IS_WINDOWS:
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        ).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def write_pid(
    service: Service, pid: int, *, facts: dict | None = None, fresh: bool = False,
    launch_id: str | None = None,
) -> None:
    # Spawn callers pass the query which published the child. ``fresh=True``
    # explicitly requests a new classified CIM query for an immediate child;
    # neither mode accepts a bare live PID or silently rewrites a legacy record.
    created_at = None
    if IS_WINDOWS:
        if fresh:
            if facts is not None:
                raise ValueError("fresh=true 与既有 facts 不可混用，以免混淆进程快照")
            observed = shared_browser_process_query(pid)
            if observed.error or observed.facts is None:
                raise RuntimeError(f"新启动 {service.key} 的 PID {pid} 无法核验即时身份")
            facts = observed.facts
        if facts is None:
            raise RuntimeError(f"登记 {service.key} 必须提供当前进程快照或 fresh=True")
        try:
            observed_pid = int(facts.get("pid", pid))
            created_at = facts.get("created_at")
        except (TypeError, ValueError, AttributeError) as exc:
            raise RuntimeError(f"登记 {service.key} 的进程快照格式无效") from exc
        if observed_pid != pid:
            raise RuntimeError(f"拒绝登记 {service.key}：PID 快照不一致")
        if not isinstance(created_at, (int, float)) or created_at <= 0:
            raise RuntimeError(f"新启动 {service.key} 缺少有效创建时间，拒绝登记")
    service.pid_file.parent.mkdir(parents=True, exist_ok=True)
    temporary = service.pid_file.with_name(
        f".{service.pid_file.name}.{launch_id or uuid.uuid4().hex}.tmp"
    )
    try:
        temporary.write_text(json.dumps({
            "pid": pid, "port": service.port, "cmd": service.command,
            "created_at": created_at, "launch_id": launch_id,
        }, ensure_ascii=False), encoding="utf-8")
        temporary.replace(service.pid_file)
    finally:
        temporary.unlink(missing_ok=True)


def retire_chrome_owner(pid: int, *, launch_id: str | None = None) -> None:
    """Retire only the same browser generation; never erase a newer owner."""
    identity = managed_browser_identity()
    if identity is None or identity["pid"] != pid:
        return
    if launch_id is not None and identity.get("launch_id") not in {None, launch_id}:
        return
    path = browser_root() / "browser-owner.json"
    temporary = path.with_name(f".browser-owner.retired-{uuid.uuid4().hex}.json")
    temporary.write_text(json.dumps(identity, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def clear_pid(service: Service, expected_pid: int | None = None) -> None:
    """Retire a PID record without clearing a newer launcher's ownership."""
    if expected_pid is not None:
        record = read_pid_record(service)
        if record is None or int(record["pid"]) != expected_pid:
            return
    service.pid_file.unlink(missing_ok=True)


# --------------------------------------------------------------------------- #
# 进程动作
# --------------------------------------------------------------------------- #
def spawn_process(service: Service, *, foreground: bool = False):
    """Create exactly one child with an explicit foreground/background contract.

    Foreground services stay in their host job. A foreground Chrome uses a real
    Shell handle so its UI is created in the interactive desktop context.
    Background services retain the host-independent creation contract; denial
    fails closed and never creates a second weakly-owned child.
    """
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    if IS_WINDOWS:
        for key in PROXY_ENV_KEYS:
            if key.islower() and key.upper() in os.environ:
                os.environ.pop(key, None)
    log = open(service.log_file, "a", encoding="utf-8", buffering=1)
    try:
        log.write(
            f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} start: "
            f"{' '.join(service.command)} =====\n"
        )
        log.flush()
        env = child_env()
        env.update(service.extra_env)
        kwargs: dict[str, object] = {
            "cwd": str(service.cwd), "env": env, "stdout": log,
            "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL,
        }
        if IS_WINDOWS and service.key == "shared_chrome" and foreground:
            from deeptutor.runtime.windows_native_process import WindowsShellProcess
            proc = WindowsShellProcess(service.command, service.cwd)
            log.write(f"[spawn] {service.key}: Windows Shell pid={proc.pid}\n")
        elif IS_WINDOWS and foreground:
            kwargs["creationflags"] = 0
            proc = subprocess.Popen(service.command, **kwargs)  # noqa: S603
        elif IS_WINDOWS:
            flags = subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
            if service.key != "shared_chrome":
                flags |= subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
            kwargs["creationflags"] = flags
            breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)  # type: ignore[attr-defined]
            with_breakaway = dict(kwargs)
            with_breakaway["creationflags"] = flags | breakaway
            try:
                proc = subprocess.Popen(service.command, **with_breakaway)  # noqa: S603
                log.write(f"[spawn] {service.key}: breakaway OK pid={proc.pid}\n")
            except PermissionError as exc:
                log.write(f"[spawn] {service.key}: breakaway denied ({exc})\n")
                raise RuntimeError(
                    f"Windows 无法为后台 {service.key} 脱离当前宿主；拒绝返回后留下不可核验的孤儿进程。"
                    "请仅在当前宿主允许的后台会话中启动，或使用 --foreground 托管。"
                ) from exc
        else:
            kwargs["start_new_session"] = True
            proc = subprocess.Popen(service.command, **kwargs)  # noqa: S603
        log.flush()
        return proc
    finally:
        log.close()


def append_chrome_launch_record(record: dict) -> None:
    """Append this invocation's launch lifecycle; the journal never adopts a PID."""
    path = browser_root() / "chrome-launches.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        handle.flush()


def register_spawned_process(
    service: Service, proc: subprocess.Popen, *, launch_id: str | None = None,
) -> dict:
    """Publish a child only after a currently successful identity query."""
    try:
        query = shared_browser_process_query(proc.pid)
        if query.error:
            raise RuntimeError(
                f"新启动 {service.key} 的 PID {proc.pid} 进程查询未完成"
                f"（{query.error}），拒绝登记"
            )
        if query.facts is None:
            code = proc.poll()
            raise RuntimeError(
                f"新启动 {service.key} 的 PID {proc.pid} 已退出"
                + (f"（退出码 {code}）" if code is not None else "；退出码暂不可读取")
            )
        if service.key == "shared_chrome":
            append_chrome_launch_record({
                "launch_id": launch_id, "phase": "spawned", "pid": proc.pid,
                "launcher_pid": os.getpid(), "created_at": query.facts["created_at"],
                "executable_path": query.facts["executable_path"],
                "recorded_at": time.time(),
            })
        if service.key == "shared_chrome" and browser_process_matches(
            proc.pid, owner=query.facts, facts=query.facts,
        ) is not True:
            raise RuntimeError(f"新启动 Chrome PID {proc.pid} 不是已核验的专用 profile 根进程")
        write_pid(service, proc.pid, facts=query.facts, launch_id=launch_id)
        return query.facts
    except BaseException:
        query = shared_browser_process_query(proc.pid)
        if query.facts is not None and browser_process_matches(
            proc.pid, owner=query.facts, facts=query.facts,
        ) is True:
            if isinstance(proc, LaunchedChrome):
                terminate_owned_chrome(service, proc)
            else:
                terminate(service, proc.pid)
        clear_pid(service, expected_pid=proc.pid)
        raise


def spawn(
    service: Service, *, launch_id: str | None = None, foreground: bool = False,
) -> int:
    proc = spawn_process(service, foreground=foreground)
    return register_spawned_process(service, proc, launch_id=launch_id)["pid"]


def wait_chrome_ready(service: Service, proc: subprocess.Popen, timeout: float) -> dict:
    """A listening port is not enough: require live identity and a CDP response."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        code = proc.poll()
        if code is not None:
            raise RuntimeError(f"专用 Chrome 启动进程 PID {proc.pid} 已退出，退出码 {code}")
        query = shared_browser_process_query(proc.pid)
        if query.error:
            raise RuntimeError(f"专用 Chrome 进程查询未完成（{query.error}），拒绝登记")
        if query.facts is None:
            raise RuntimeError(f"专用 Chrome 登记 PID {proc.pid} 已不存在；启动句柄尚未返回退出码")
        if browser_process_matches(proc.pid, owner=query.facts, facts=query.facts) is not True:
            raise RuntimeError(
                "新启动 Chrome 不是预期的专用 profile，拒绝登记或操作"
                f"（PID {proc.pid}，实际参数 {query.facts.get('command_line')!r}，"
                f"当时退出码 {proc.poll()!r}）"
            )
        try:
            return probe_cdp()
        except RuntimeError:
            time.sleep(0.25)
    raise RuntimeError(f"专用 Chrome 在 {timeout:g} 秒内未完成 CDP 就绪，查看 {service.log_file}")


def send_ctrl_break(pid: int) -> bool:
    """向 CREATE_NEW_PROCESS_GROUP 启动的子进程组发送 CTRL_BREAK。

    uvicorn 捕获 SIGBREAK 后会走优雅关闭,lifespan 收尾会释放 API 用例生成宿主租约。
    没有控制台(或进程组不匹配)时返回 False,由调用方回退到强制终止。
    """
    if not IS_WINDOWS:
        return False
    try:
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        return bool(kernel32.GenerateConsoleCtrlEvent(1, pid))  # CTRL_BREAK_EVENT
    except Exception:  # pragma: no cover - 平台/权限差异兜底
        return False


def terminate(service: Service, pid: int, timeout: float = 15.0) -> bool:
    # Match both the original service command and its port-specific listener.
    if pid_matches_service(service, pid) is not True:
        print(f"❌ 拒绝停止 PID {pid}: 进程身份未能与 {service.key}:{service.port} 核对")
        return False
    # pid_matches_service 已同时核对命令行与端口，重复占用检查会让 worker 无法重启。
    if IS_WINDOWS and service.key in GRACEFUL_STOP_KEYS and pid_alive(pid) and send_ctrl_break(pid):
        # 先给 lifespan 一个收尾窗口:后端关停钩子要释放 API 用例生成宿主租约,
        # 直接 taskkill /F 会让租约挂到过期,紧接着的 restart 必然启动失败。
        deadline = time.time() + min(timeout, GRACEFUL_STOP_SECONDS)
        while time.time() < deadline:
            if not pid_alive(pid):
                return True
            time.sleep(0.3)
        print(f"… {service.name} 未在 {GRACEFUL_STOP_SECONDS:.0f}s 内优雅退出，转为强制终止")
    if IS_WINDOWS:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    else:
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
        except OSError:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.3)
    if not IS_WINDOWS:
        try:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        except OSError:
            pass
    return not pid_alive(pid)


def wait_healthy(service: Service, pid: int | None, timeout: float) -> bool:
    deadline = time.time() + timeout
    started = time.time()
    while time.time() < deadline:
        if pid is not None and not pid_alive(pid):
            return False
        if health_ok(service):
            return True
        elapsed = int(time.time() - started)
        print(f"    … {service.name} 启动中 ({elapsed}s)", flush=True)
        time.sleep(3)
    return health_ok(service)


# --------------------------------------------------------------------------- #
# MCP 注册表编排(完整启动验证进程与工具握手;status 不发起新连接)
# --------------------------------------------------------------------------- #
def mcp_api(path: str, method: str = "GET", timeout: int = 30) -> dict | list:
    request = urllib.request.Request(
        f"http://127.0.0.1:{testlab_ports(REPO_ROOT)['backend']}{path}", method=method,
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _mcp_client_config(entry: dict) -> bool:
    transport = str(entry.get("transport") or "")
    if transport == "stdio":
        return bool(str(entry.get("command") or "").strip())
    return transport in ("sse", "streamable_http") and bool(
        str(entry.get("url") or "").strip()
    )


def _mcp_tool_connection_ok(entry: dict) -> bool:
    """The start endpoint only waits for a socket; MCP needs a real handshake."""
    slug = str(entry.get("slug") or entry.get("id") or "?")
    try:
        result = mcp_api(f"/api/v2/mcp-servers/{entry['id']}/test", "POST", 150)
    except Exception as exc:
        print(f"  ❌ {slug}: 客户端连接测试失败: {exc}", flush=True)
        return False
    if not isinstance(result, dict) or result.get("ok") is not True:
        error = result.get("error") if isinstance(result, dict) else result
        print(f"  ❌ {slug}: 工具列表读取失败: {error}", flush=True)
        return False
    print(f"  ✅ {slug}: 客户端工具连接成功 ({result.get('tools_count', '?')} 个工具)", flush=True)
    return True


def _platform_kb_ready(entry: dict) -> bool:
    """RAG is a native platform capability, not a legacy FastMCP process."""
    if entry.get("slug") != "rag" or entry.get("capability") != "platform_kb":
        return False
    try:
        result = mcp_api(f"/api/v2/mcp-servers/{entry['id']}/test", "POST", 30)
    except Exception as exc:
        print(f"  ❌ rag: 内置知识库工具注册检查失败: {exc}", flush=True)
        return False
    if not isinstance(result, dict) or result.get("ok") is not True \
            or result.get("capability") != "platform_kb" \
            or result.get("tools_count") != 1:
        error = result.get("error") if isinstance(result, dict) else result
        print(f"  ❌ rag: 内置知识库工具 rag_kb_query 未正确注册: {error}", flush=True)
        return False
    print("  ✅ rag: 平台内置知识库工具 rag_kb_query 已注册(不再启动旧 8008 MCP)", flush=True)
    return True


def ensure_mcps() -> bool:
    try:
        payload = mcp_api("/api/v2/mcp-servers", timeout=15)
    except Exception as exc:
        print(f"  ❌ MCP 注册表读取失败: {exc}", flush=True)
        return False
    items = payload.get("items", payload) if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        print("  ❌ MCP 注册表响应格式错误: items 必须是数组", flush=True)
        return False
    all_ok = True
    for entry in items:
        if not isinstance(entry, dict):
            print("  ❌ MCP 注册表包含非对象记录", flush=True)
            all_ok = False
            continue
        if not entry.get("enabled"):
            continue
        slug = str(entry.get("slug") or entry.get("id") or "?")
        if entry.get("slug") == "rag":
            # Agents obtain this exact native tool through PLATFORM_KB_TOOLS.
            # Its legacy DB command points at the retired FastMCP proxy; treating
            # it as an enabled remote MCP would reintroduce an obsolete dependency
            # even though mcp_launcher.manageable() intentionally rejects it.
            all_ok = _platform_kb_ready(entry) and all_ok
            continue
        if not _mcp_client_config(entry):
            print(f"  ❌ {slug}: transport/command/url 配置不完整", flush=True)
            all_ok = False
            continue
        if not str(entry.get("id") or "").strip():
            print(f"  ❌ {slug}: 注册表记录缺少 id", flush=True)
            all_ok = False
            continue
        process_alive = entry.get("process_alive")
        if process_alive is True:
            all_ok = _mcp_tool_connection_ok(entry) and all_ok
            continue
        if process_alive is None:
            # stdio is spawned by its client; a remote HTTP server has no
            # launcher-owned process. Neither is a reason to skip the handshake.
            all_ok = _mcp_tool_connection_ok(entry) and all_ok
            continue
        if process_alive is not False:
            print(f"  ❌ {slug}: process_alive 状态无效: {process_alive!r}", flush=True)
            all_ok = False
            continue
        try:
            result = mcp_api(f"/api/v2/mcp-servers/{entry['id']}/start", "POST", 75)
        except Exception as exc:
            print(f"  ❌ {slug}: 启动失败: {exc}", flush=True)
            all_ok = False
            continue
        if not isinstance(result, dict) or result.get("alive") is not True or result.get("ok") is not True:
            message = result.get("message") if isinstance(result, dict) else result
            print(f"  ❌ {slug}: 进程/端口未就绪: {message or '查看 MCP 日志'}", flush=True)
            all_ok = False
        else:
            print(f"  ✅ {slug}: 本机托管进程/端口已就绪 (PID {result.get('pid', '?')})", flush=True)
            all_ok = _mcp_tool_connection_ok(entry) and all_ok
    return all_ok


# --------------------------------------------------------------------------- #
# 子命令
# --------------------------------------------------------------------------- #
def requested_service_names(value: str | list[str] | tuple[str, ...] | None) -> list[str]:
    """Flatten repeated --only options without ever widening an empty selector."""
    if value is None:
        return []
    values = [value] if isinstance(value, str) else value
    if any(not isinstance(item, str) for item in values):
        raise SystemExit("--only 只能是端口或注册服务 key")
    return [item.strip() for item in values for item in item.split(",") if item.strip()]


def selected_services(
    args: argparse.Namespace, *, include_dependencies: bool = True
) -> tuple[list[Service], set[str]]:
    """Return ordered start targets and the user's explicit target keys.

    ``stop`` deliberately uses explicit targets only: restoring a dependency
    for one worker must not let its restart kill the shared backend or API.
    ``status`` has the same explicit-target rule, but skips process records.
    """
    single = os.environ.get("TESTLAB_SUPERVISED_WORKER")
    if single:
        if single not in {"langgraph_worker_1", "langgraph_worker_2"}:
            raise SystemExit("TESTLAB_SUPERVISED_WORKER 只允许两个 queue worker key")
        if os.environ.get("TESTLAB_SUPERVISED_MODE") != "foreground":
            raise SystemExit("由托管器启动的 worker 必须以前台方式运行，禁止后台遗留")
        if getattr(args, "action", None) not in {"start", "restart", "stop"}:
            raise SystemExit("worker 托管环境只允许 start/restart/stop")
        setattr(args, "foreground", True)
        setattr(args, "only", single)
    all_services = build_services(args.web_mode)
    # Stop/status need no executable. Start/restart must carry the complete
    # command; a metadata-only Service would make foreground Popen fail with
    # WinError 87 before Chrome is even created.
    requested = requested_service_names(args.only)
    if args.only is not None and not requested:
        raise SystemExit("--only 不能为空；省略该参数才会选择完整项目")
    executable = find_test_chrome() if (
        getattr(args, "action", "stop") in {"start", "restart"}
        and (not requested or "9222" in requested or "shared_chrome" in requested)
    ) else None
    chrome_service = shared_chrome_service(executable) if executable else Service(
        key="shared_chrome", name=f"test Chrome :{chrome_cdp_port()}",
        port=chrome_cdp_port(), health_path="/json/version", startup_timeout=30.0,
    )
    action = getattr(args, "action", None)
    if action in {"start", "restart", "stop"} or shared_chrome_enabled():
        all_services.append(chrome_service)
    if requested:
        wanted = set(requested)
        unknown = wanted - {
            alias for service in all_services for alias in (service.key, str(service.port))
        }
        if unknown:
            raise SystemExit(f"未知服务: {', '.join(sorted(unknown))};未操作任何服务")
        services = [
            service for service in all_services
            if service.key in wanted or str(service.port) in wanted
        ]
    else:
        services = all_services
    if action in {"start", "restart"} and not shared_chrome_enabled() and not (
        requested and any(service.key == "shared_chrome" for service in services)
    ):
        # Default boot never opens Chrome. An explicit --only shared_chrome is
        # instead an intentional operator command, separate from normal Web use.
        services = [service for service in services if service.key != "shared_chrome"]
    explicit_keys = {service.key for service in services}
    selected_keys = set(explicit_keys)
    if include_dependencies and getattr(args, "action", "start") in {"start", "restart"}:
        if any(key.startswith("langgraph_worker_") for key in selected_keys):
            selected_keys.add("langgraph_2026")
        if "langgraph_2026" in selected_keys:
            selected_keys.add("backend_8200")
    start_priority = {"shared_chrome": 0, "backend_8200": 1, "web_3782": 1, "langgraph_2026": 2}
    return sorted(
        (service for service in all_services if service.key in selected_keys),
        key=lambda item: start_priority.get(item.key, 3),
    ), explicit_keys


def cmd_start(args: argparse.Namespace) -> int:
    """Always validate the dedicated browser before validating the other services."""
    try:
        # Browser-only operations may explicitly run prepare_only, but must not
        # substitute a foreground process contract for the shared CDP contract.
        return cmd_start_unlocked(args)
    except SystemExit as exc:
        print(f"❌ {exc}")
        return 2


def cmd_start_unlocked(args: argparse.Namespace) -> int:
    try:
        services, _explicit_keys = selected_services(args)
    except SystemExit as exc:
        print(f"❌ {exc}")
        return 2
    stale_generations: set[str] = set()
    for service in services:
        if service.key.startswith("langgraph_"):
            try:
                read_pid(service)
            except RuntimeError as exc:
                stale_generations.add(service.key)
                print(f"  ⛔ {service.name}: {exc};健康端口不代表已装载新代码", flush=True)
    if os.environ.get("TESTLAB_SUPERVISED_WORKER"):
        port = testlab_ports(REPO_ROOT)["langgraph"]
        if not health_ok(Service("langgraph_api", "langgraph API", port, "/ok")):
            print(f"❌ :{port} LangGraph API 不可达，拒绝启动 worker")
            return 3
        service = next(
            service for service in services
            if service.key == os.environ["TESTLAB_SUPERVISED_WORKER"]
        )
        if port_in_use(service.port):
            print(f"❌ 托管 worker 的 port {service.port} 已占用；请先确认实际进程再启动")
            return 3
        print(f"▶ 前台托管 {service.name}；不启动重复进程，不代表 Windows 服务已注册", flush=True)
        return start_queue_worker(service)
    full_stack = not args.only
    external_management = (
        bool(args.foreground) and os.environ.get("TESTLAB_EXTERNAL_MANAGEMENT") == "1"
    )
    if external_management and args.action == "start":
        # Never silently transfer an already healthy service from a tool host
        # to a desktop supervisor. Its original owner may later reap that tree.
        already_managed = [service.name for service in services if health_ok(service)]
        if already_managed:
            print(
                "❌ 独立宿主不能直接接管仍在运行的服务: " + ", ".join(already_managed)
                + "。请先由原宿主明确停止，再运行 scripts/hosted_testlab.py start。", flush=True,
            )
            return 1
    launched: list[tuple[Service, int]] = []
    if args.action in {"start", "restart"} and shared_chrome_enabled() and (
        not args.only or any(service.key == "shared_chrome" for service in services)
    ):
        try:
            chrome_pid = start_shared_chrome()
            chrome_service = next(
                (svc for svc in services if svc.key == "shared_chrome"), None,
            )
            record = (
                read_pid_record(chrome_service)
                if chrome_service is not None and chrome_pid > 0 else None
            )
            if (
                chrome_service is not None and chrome_pid > 0 and record is not None
                and int(record["pid"]) == chrome_pid
            ):
                launched.append((chrome_service, chrome_pid))
        except (OSError, RuntimeError) as exc:
            print(f"❌ 平台专用 Chrome 未就绪: {exc}")
            return 1
    try:
        ensure_testlab_dependencies(services)
    except PostgresDependencyError as exc:
        print(f"❌ PostgreSQL 前置依赖未就绪: {exc}", flush=True)
        return 1
    failures: list[str] = []
    mcp_prepared = getattr(args, "_restart_mcp_preflight_done", False)
    mcp_ok = True
    if (
        full_stack
        and all(health_ok(service) for service in services)
        and args.mcp
    ):
        # A completely healthy stack must prove MCP readiness before declaring
        # success; prepare it before the per-service loop, not at its tail.
        mcp_ok = ensure_mcps()
        mcp_prepared = True
        failures.extend([] if mcp_ok else ["enabled MCP"])
    for service in services:
        print(f"▶ {service.name}")

        if failures:
            continue
        if service.key == "shared_chrome":
            # start_shared_chrome() already performed the complete locked
            # reuse-or-start transaction before the per-service loop. Calling
            # the same ensure entry twice could race the one-shot helper's exit.
            continue
        if service.key in stale_generations:
            failures.append(f"{service.name} 需 restart 核验旧代" if args.action == "start" else service.name)
            print("  ⛔ 旧代服务仍在运行，未宣称已装载新代码；请 restart 安全接管")
            continue
        already_healthy = health_ok(service)
        if already_healthy:
            print("  ✅ 已在运行且健康,跳过")
        elif service.key.startswith("langgraph_") and args.mcp and not mcp_prepared and not failures:
            if not health_ok(Service(
                "backend_readiness", "backend", testlab_ports(REPO_ROOT)["backend"], "/health"
            )):
                print("  ❌ backend 尚未就绪,不能编排 MCP/LangGraph", flush=True)
                failures.append(f"backend :{testlab_ports(REPO_ROOT)['backend']} 未就绪")
                break
            # Start/test MCP before the freshly needed agent child, never after.
            mcp_ok = ensure_mcps()
            mcp_prepared = True
            if not mcp_ok:
                print("  ❌ enabled MCP 未全部就绪;拒绝继续启动 LangGraph/worker", flush=True)
                failures.append("enabled MCP")
                break
        if already_healthy:
            continue

        # Refuse an unverified or unoccupied-by-us child before any spawn.
        try:
            existing = read_pid(service)
        except (OSError, RuntimeError) as exc:
            print(f"  ❌ 进程身份无法核验,拒绝拉起替代进程: {exc}", flush=True)
            failures.append(f"{service.name} 进程身份待核验")
            break
            continue
        if existing:
            print(f"  ↩ 发现上次残留进程 PID {existing},先停掉")
            if not terminate(service, existing):
                failures.append(f"{service.name} 残留 PID 未核实或未停止")
                if full_stack:
                    break
                continue
            clear_pid(service)
        elif port_in_use(service.port):
            print(f"  ❌ 端口 {service.port} 被其他进程占用(非本脚本启动),请先处理")
            failures.append(service.name)
            break
            continue

        if service.key == "web_3782" and args.web_mode == "start":
            try:
                _prepare_web_runtime(foreground=args.foreground)
            except (OSError, ValueError, RuntimeError, SystemExit) as exc:
                print(f"  ❌ 前端生产构建/发布失败: {exc}")
                failures.append(service.name)
                if full_stack:
                    break
                continue

        try:
            pid = spawn(
                service, foreground=True,
                launch_id="external-management" if external_management else None,
            ) if args.foreground else spawn(service)
        except (OSError, RuntimeError) as exc:
            print(f"  ❌ 无法拉起或登记进程: {exc};查看日志: {service.log_file}", flush=True)
            failures.append(service.name)
            break
            continue
        launched.append((service, pid))
        if wait_healthy(service, pid, service.startup_timeout):
            print("  ✅ 就绪")
        else:
            print(f"  ❌ 启动失败/超时,查看日志: {service.log_file}")
            failures.append(service.name)
            break


    # Reused backend+LangGraph+workers still need a registry reconciliation:
    # a new or restored enabled MCP must not remain stopped just because no
    # fresh child was necessary on this invocation. Do it early enough that
    # a completely cold start gets its local MCP before app requests arrive.
    if full_stack and args.mcp and not mcp_prepared and not failures:
        if not health_ok(Service(
            "backend_readiness", "backend", testlab_ports(REPO_ROOT)["backend"], "/health"
        )):
            failures.append("backend 未就绪")
        else:
            mcp_ok = ensure_mcps()
            mcp_prepared = True
            failures.extend([] if mcp_ok else ["enabled MCP"])

    print("\n" + "=" * 58)
    for service in services:
        if health_ok(service):
            print(f"  {service.name:<18} {service.health_url}")
    if not args.mcp or not full_stack:
        print("  enabled MCP           未完整编排(--no-mcp 或 --only)")
    if full_stack and not failures and args.mcp and mcp_ok:
        print("  enabled MCP           已按注册表核对;分类见上方日志")
    print("=" * 58)

    if failures:
        print("❌ 完整启动未就绪,失败项: " + "; ".join(failures), flush=True)
        for service, pid in launched:
            if not pid_alive(pid):
                print(f"  · {service.name} 本轮 PID {pid} 已退出", flush=True)
            else:
                print(f"  ⚠️ {service.name} 本轮 PID {pid} 仍存活但未完整就绪；保留现场，仅显式 stop 可清理", flush=True)
        return 1
    if full_stack and args.mcp and mcp_ok:
        print("✅ 前端/后端/MCP/LangGraph/worker 启动链已核对;业务工具调用另行验收", flush=True)
    else:
        print("⚠️ 这是部分启动,不代表完整项目就绪(--only/--no-mcp)", flush=True)

    ensure_bsk_daemon_best_effort(full_stack=full_stack)

    if args.foreground and launched:
        # A scoped supervisor contains only this invocation's children. Never
        # mix adopted old PIDs into its ownership set: their expected exit
        # during stop/restart must not reap or end the replacement host.
        owned = _active_launch_records(launched)
        if not owned:
            print("独立局部宿主未获得需要跟随的新进程，已完成交接", flush=True)
            return 0
        return follow([service for service, _pid in owned], owned)

    return 0


# ---------------------------------------------------------------------------
# BrowserSkill daemon ensure. The daemon is an external interactive-host
# service (see scripts/hosted_testlab.py and api/v2/bsk_daemon.py): the
# WorkBuddy sandbox Job Object reaps or rejects breakaway children, so only a
# clean desktop tree may register its hosted task. This step is advisory
# everywhere: an external browser service never adds to stack start failures.
# ---------------------------------------------------------------------------

BSK_DAEMON_GUIDANCE = "python scripts/hosted_testlab.py start daemon"


def _workbuddy_sandbox_ancestor(max_depth: int = 16) -> bool | None:
    """True: sandbox ancestor found; False: clean tree; None: undecidable.

    An undecidable ancestry is treated as restricted by the caller, so a
    daemon is never raised into a host that may reap it minutes later.
    """
    try:
        import psutil
    except ImportError:
        return None
    try:
        process = psutil.Process()
        for _ in range(max_depth):
            parent = process.parent()
            if parent is None:
                return False
            name = (parent.name() or "").lower()
            if "sandbox-cli" in name or "sandbox-center" in name:
                return True
            process = parent
        return False
    except Exception:  # NoSuchProcess / AccessDenied / ZombieProcess
        return None


def _bsk_daemon_alive() -> bool | None:
    """Structured daemon liveness; None means the probe itself cannot decide."""
    import asyncio

    from deeptutor.testlab_backend.api.v2.bsk_daemon import read_browserskill_status

    try:
        return asyncio.run(read_browserskill_status()).alive
    except Exception:  # probe infrastructure failure is not daemon evidence
        return None


def ensure_bsk_daemon_best_effort(*, full_stack: bool) -> bool:
    """Best-effort BrowserSkill daemon ensure at the end of a full start.

    Returns True only when a live daemon is confirmed after this step. Every
    other outcome is printed inline and never escalates into stack failures.
    """
    if not full_stack:
        return False
    alive = _bsk_daemon_alive()
    if alive is True:
        print("  ✅ BrowserSkill daemon 已在运行（复用现有实例，不重启浏览器服务）", flush=True)
        return True
    if alive is None:
        print(
            "  ⚠️ BrowserSkill daemon 状态不可确认；不自动启动或停止浏览器服务。"
            f"如需单跑，请在独立 PowerShell 执行: {BSK_DAEMON_GUIDANCE}",
            flush=True,
        )
        return False
    restricted = _workbuddy_sandbox_ancestor()
    if restricted is not False:
        reason = (
            "WorkBuddy 沙箱 Job 会收割其后代" if restricted
            else "当前宿主树不可判定（按受限处理）"
        )
        print(
            f"  ⚠️ BrowserSkill daemon 未运行；{reason}，本启动器不代拉。"
            f"请在独立 PowerShell 执行: {BSK_DAEMON_GUIDANCE}",
            flush=True,
        )
        return False
    print("  ▶ BrowserSkill daemon 未运行，经交互宿主注册拉起（ON_DEMAND，非开机自启）…", flush=True)
    command = source_python_command(REPO_ROOT, [
        str(REPO_ROOT / "scripts" / "hosted_testlab.py"), "start", "daemon",
    ])
    try:
        out = subprocess.run(
            command, cwd=REPO_ROOT, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=150, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(
            f"  ⚠️ BrowserSkill daemon 宿主注册未完成（{type(exc).__name__}: {exc}）；"
            f"请独立 PowerShell 执行: {BSK_DAEMON_GUIDANCE}",
            flush=True,
        )
        return False
    for line in (out.stdout or "").splitlines() + (out.stderr or "").splitlines():
        if line.strip():
            print(f"    {line}", flush=True)
    if out.returncode not in (0,):
        print(
            f"  ⚠️ BrowserSkill daemon 宿主注册返回 rc={out.returncode}；"
            f"按提示处理后可用 {BSK_DAEMON_GUIDANCE} 重试；应用栈启动不受影响",
            flush=True,
        )
        return False
    for _ in range(30):
        confirmed = _bsk_daemon_alive()
        if confirmed is True:
            print("  ✅ BrowserSkill daemon 已由交互宿主拉起并就绪", flush=True)
            return True
        time.sleep(1.0)
    print(
        "  ⚠️ daemon 宿主已注册但 30 秒内未确认就绪；"
        "请稍后状态查询或查看 data/browser-skill-control 与 hosted-daemon 日志",
        flush=True,
    )
    return False


def _active_launch_records(launched: list[tuple[Service, int]]) -> list[tuple[Service, int]]:
    """Keep identities proven to belong to the new child after startup hooks."""
    active: list[tuple[Service, int]] = []
    for service, pid in launched:
        if not pid_alive(pid):
            print(f"❌ {service.name} 启动记录 PID {pid} 已消失，拒绝跟随未知替代进程", flush=True)
            continue
        candidate = pid_matches_service(service, pid)
        if candidate is False:
            print(f"❌ {service.name} PID {pid} 身份已变化，交给独立宿主继续跟随", flush=True)
            continue
        if candidate is None:
            print(f"❌ {service.name} PID {pid} 暂不可核验，拒绝猜测其生命周期", flush=True)
            continue
        active.append((service, pid))
    return active


# The abandoned Shell supervisor was removed; use a service manager for the
# non-browser application stack instead. Browser launch is delegated to the
# open-source GoogleChrome/chrome-launcher adapter in scripts/chrome_launcher.


def follow(
    services: list[Service], launched: list[tuple[Service, int]] | None = None,
) -> int:
    """Manual foreground stops its children; deployment managers own the services.

    A child process ending its own lifecycle must not kill healthy siblings from
    this follow session. Only an explicit interrupt requests managed shutdown.
    """
    import threading

    owned = list(launched or [])

    stop_flag = threading.Event()
    offsets = {s.key: (s.log_file.stat().st_size if s.log_file.exists() else 0) for s in services}

    def _tail() -> None:
        while not stop_flag.is_set():
            for service in services:
                try:
                    with open(service.log_file, encoding="utf-8", errors="replace") as handle:
                        handle.seek(offsets[service.key])
                        chunk = handle.read()
                        offsets[service.key] = handle.tell()
                except FileNotFoundError:
                    continue
                for line in chunk.splitlines():
                    if line.strip():
                        print(f"[{service.key}] {line}", flush=True)
            time.sleep(1.0)

    thread = threading.Thread(target=_tail, daemon=True)
    thread.start()
    stop_reason = "interrupt"
    print("\n📺 前台模式:日志跟随中,Ctrl+C 停止本轮启动的进程\n")
    try:
        while True:
            for service, pid in owned:
                if pid_alive(pid):
                    continue
                current_record = read_pid_record(service) or {}
                if current_record.get("launch_id") != "external-management":
                    # The PID file is shared by launcher instances. Only an
                    # explicit external-ownership marker allows removing this
                    # PID from interrupt cleanup; another independently
                    # managed launcher is not evidence of external ownership.
                    print(f"❌ {service.name} 的本轮进程 PID {pid} 已退出，结束前台跟随", flush=True)
                    stop_reason = "child_exit"
                    break
                # A scoped restart can legitimately replace one service while
                # retaining this manager. Only accept the new PID through the
                # launcher-owned identity record AND a current health response;
                # a listening port alone must never transfer ownership.
                replacement = None
                if service.key != "shared_chrome" and health_ok(service):
                    try:
                        candidate = read_pid(service)
                    except (OSError, RuntimeError, ValueError) as exc:
                        print(f"❌ {service.name} 的替代进程身份不可核验: {exc}", flush=True)
                    else:
                        if candidate is not None and pid_matches_service(service, candidate) is True:
                            replacement = candidate
                        else:
                            print(f"❌ {service.name} 健康但替代 PID 未通过身份核验", flush=True)
                if replacement is not None:
                    owned.remove((service, pid))
                    if service.key != "web_3782":
                        # Frontend restarts have their own scoped supervisor.
                        # Other service types are not known to use one, so an
                        # adopted replacement is observational, never killed.
                        owned.append((service, replacement))
                    print(
                        f"↻ {service.name} 已由独立启动器替换 {pid} → {replacement}；"
                        "健康与身份核验通过，保持其余服务跟随（不接管健康进程的所有权）", flush=True,
                    )
                    continue
                print(f"❌ {service.name} 的本轮进程 PID {pid} 已退出，结束前台跟随", flush=True)
                stop_reason = "child_exit"
                break
            if stop_reason != "interrupt":
                break
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n🛑 收到中断,正在停止…")
    finally:
        stop_flag.set()
        stop_rc = 0
        for service, pid in owned:
            if not pid_alive(pid):
                print(f"· {service.name} 本轮进程 PID {pid} 已退出，无需重复终止", flush=True)
                clear_pid(service, expected_pid=pid)
            elif stop_reason != "interrupt":
                print(f"· {service.name} PID {pid} 仍存活；单次进程退出不连带终止", flush=True)
                continue
            elif pid_matches_service(service, pid) is not True:
                print(f"❌ {service.name} PID {pid} 不再属于本轮启动记录，拒绝停止", flush=True)
                stop_rc = 1
            elif terminate(service, pid):
                clear_pid(service, expected_pid=pid)
            else:
                print(f"❌ {service.name} 本轮进程 PID {pid} 未能停止", flush=True)
                stop_rc = 1
    return stop_rc if stop_reason == "interrupt" else (stop_rc or 1)


def cmd_stop(args: argparse.Namespace) -> int:
    wanted = set(requested_service_names(args.only))
    if "shared_chrome" not in wanted and "9222" not in wanted:
        return cmd_stop_unlocked(args)
    chrome_ownership_lock()
    try:
        return cmd_stop_unlocked(args)
    finally:
        chrome_ownership_release()


def cmd_stop_unlocked(args: argparse.Namespace) -> int:
    try:
        services, _ = selected_services(args, include_dependencies=False)
    except SystemExit as exc:
        print(f"❌ {exc}")
        return 2

    failures = 0
    for service in services:
        try:
            pid = read_pid(service)
        except (OSError, RuntimeError) as exc:
            print(f"❌ {service.name} 进程身份无法核验: {exc}")
            failures += 1
            continue
        if not pid:
            clear_pid(service)
            print(f"· {service.name} 未在运行(无记录进程)")
            continue
        ok = terminate(service, pid)
        if ok:
            clear_pid(service)
            print(f"✅ {service.name} 已停止 (PID {pid})")
        else:
            failures += 1
            print(f"❌ {service.name} 未停止;保留 PID 记录供人工核对")
    if any(service.key == "shared_chrome" for service in services):
        report_stopped_chrome_identity()
    return 1 if failures else 0


def report_stopped_chrome_identity() -> None:
    identity = managed_browser_identity()
    if identity is not None and browser_process_matches(identity["pid"]) is not True:
        print(f"  ⚠️ 平台专用 Chrome 的登记 PID {identity['pid']} 已失效；下次 start 需正式重登记")


def cmd_status(args: argparse.Namespace) -> int:
    try:
        services, _ = selected_services(args, include_dependencies=False)
    except SystemExit as exc:
        print(f"❌ {exc}")
        return 2
    print(f"{'服务':<18}{'端口':<8}{'进程':<10}{'健康':<8}日志")
    unhealthy = 0
    for service in services:
        try:
            pid = read_pid(service)
            alive = "运行中" if pid else ("占用中" if port_in_use(service.port) else "停止")
        except (OSError, RuntimeError) as exc:
            alive, unhealthy = "待核验", unhealthy + 1
            print(f"  ❌ {service.name} 进程身份核验失败: {exc}")
        healthy = "✅" if health_ok(service) else "❌"
        if healthy == "❌":
            unhealthy += 1
        print(f"{service.name:<18}{service.port:<8}{alive:<10}{healthy:<8}{service.log_file.name}")
    if args.mcp and not args.only:
        try:
            payload = mcp_api("/api/v2/mcp-servers", timeout=15)
            items = payload.get("items", payload) if isinstance(payload, dict) else payload
            if not isinstance(items, list):
                raise ValueError("MCP 注册表响应缺少 items 数组")
            print("--- enabled MCP (只读核对; 连接测试请在 MCP 服务页执行) ---")
            for entry in items:
                if not isinstance(entry, dict):
                    unhealthy += 1
                    print("  ❌ MCP 注册表包含非对象记录")
                    continue
                if not entry.get("enabled"):
                    continue
                if entry.get("capability") == "platform_kb":
                    print("  rag: 平台内置 rag_kb_query;不依赖旧 8008 进程,无需 MCP 握手")
                    continue
                process_alive = entry.get("process_alive")
                if process_alive is not None:
                    current = "进程就绪" if process_alive else "进程未就绪"
                    detail = "本机进程/端口"
                else:
                    current = "进程不托管"
                    detail = "客户端托管/外部服务"
                historical = (
                    "上次工具连接已验证" if entry.get("last_test_ok") is True
                    else "当前工具连接未确认"
                )
                print(f"  {entry.get('slug', '?')}: {current};{historical} ({detail})")
                if (
                    process_alive is False
                    or process_alive not in (True, False, None)
                    or (entry.get("capability") != "platform_kb" and not _mcp_client_config(entry))
                    or entry.get("last_test_ok") is not True
                ):
                    unhealthy += 1
            print("  · 工具状态来自上次连接测试,不是本次实时探测;上次成功也不代表本次仍连通")
        except Exception as exc:
            unhealthy += 1
            print(f"  ❌ MCP 注册表不可读: {exc}")
    elif args.mcp:
        print("· --only 只呈现指定 HTTP 服务,不代表完整 MCP 状态")
    else:
        print("· 已显式跳过 MCP 状态(--no-mcp);完整端到端就绪未确认")
    return 1 if unhealthy else 0


# Deliberately no auto-adoption of an old application process by matching a
# listening port. Its health does not prove that this checkout's code is loaded.

def verify_legacy_process(service: Service) -> int | None:
    """Explicitly adopt one old managed child to make a safe rotation possible.

    This is not code-reload evidence. It only binds a pre-existing PID to a
    *freshly observed* timestamp after its command and listening socket agree.
    A status request must not invoke this write-capable transition.
    """
    record = read_pid_record(service)
    if record is None:
        if service.key == "shared_chrome" or not IS_WINDOWS:
            return None
        # An old worker can outlive its PID file. An explicit restart may bind
        # it only when listener + live command + health all agree. Otherwise
        # leave it alone rather than stopping a bare PID or adopting a stranger.
        listener = listening_pid(service.port)
        if listener is None:
            return None
        query = shared_browser_process_query(listener)
        if query.error or query.facts is None:
            raise RuntimeError(
                f"{service.name} 监听 PID {listener} 的实时身份查询未完成，"
                "不能将健康端口误报为已重启的新代码"
            )
        record = {"pid": listener, "cmd": list(service.command)}
    if not IS_WINDOWS or service.key not in {
        "backend_8200", "web_3782", "langgraph_2026", "langgraph_worker_1", "langgraph_worker_2",
    }:
        raise RuntimeError(f"{service.key} 不支持旧代自动接管，请人工核验")
    pid = int(record["pid"])
    if record.get("created_at") is not None:
        return pid if pid_matches_service(service, pid) is True else None
    query = shared_browser_process_query(pid)
    if query.error or query.facts is None:
        raise RuntimeError(f"{service.name} 旧代 PID {pid} 的实时身份查询未完成")
    listener = listening_pid(service.port)
    if listener is None:
        raise RuntimeError(f"{service.name} 的监听进程不可读，拒绝升级旧代记录")
    if listener != pid:
        raise RuntimeError(f"{service.name} 的监听 PID {listener} 与记录 PID {pid} 不同，拒绝接管")
    if not isinstance(record.get("cmd"), list) or subprocess.list2cmdline(record["cmd"]) != (
        subprocess.list2cmdline(service.command)
    ):
        raise RuntimeError(f"{service.name} 的旧代启动命令与当前服务契约不一致")
    if service_command_matches(service, query.facts["command_line"]) is not True:
        raise RuntimeError(f"{service.name} 的旧代实时命令不匹配，拒绝停止或登记")
    if not health_ok(service):
        raise RuntimeError(f"{service.name} 的旧代健康接口不可达，拒绝登记")
    write_pid(service, pid, facts=query.facts)
    if read_pid_record(service) is None or read_pid(service) != pid:
        raise RuntimeError(f"{service.name} 的旧代进程记录回读不一致")
    print(f"  ↳ 已核验旧代服务 PID {pid} 的身份，仅为本轮受控轮换补全管理记录", flush=True)
    return pid


def cmd_restart(args: argparse.Namespace) -> int:
    try:
        services, explicit_keys = selected_services(args)
    except SystemExit as exc:
        print(f"❌ {exc}")
        return 2
    if os.environ.get("TESTLAB_SUPERVISED_WORKER"):
        return cmd_start(args)
    print("▶ 重启前置检查:先构建、再核对目标服务需要的 MCP,失败时保留现有服务", flush=True)
    os.environ[DEEPTUTOR_HOME_ENV] = str(REPO_ROOT)
    try:
        ensure_testlab_dependencies(services)
    except PostgresDependencyError as exc:
        print(f"❌ PostgreSQL 前置依赖未就绪,未停止现有服务: {exc}", flush=True)
        return 1

    if args.web_mode == "start" and "web_3782" in explicit_keys:
        try:
            _build_web_runtime()
        except (OSError, ValueError, RuntimeError, SystemExit) as exc:
            print(f"❌ 重启前置构建失败,未停止现有服务: {exc}", flush=True)
            return 1
    backend = Service("backend_readiness", "backend", testlab_ports(REPO_ROOT)["backend"], "/health")
    mcp_preflight_done = False
    if args.mcp and any(key.startswith("langgraph_") for key in explicit_keys) and health_ok(backend):
        if not ensure_mcps():
            print("❌ 重启前置 MCP 检查失败,未停止现有服务", flush=True)
            return 1
        mcp_preflight_done = True
    try:
        for service in services:
            if service.key in explicit_keys:
                verify_legacy_process(service)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"❌ 旧代进程无法安全交接，未停止现有服务: {exc}", flush=True)
        return 1
    stop_rc = cmd_stop(argparse.Namespace(
        action="stop", only=sorted(explicit_keys), web_mode=args.web_mode, mcp=False,
    ))
    if stop_rc != 0:
        print("❌ 未能完整停止旧进程,拒绝启动重复服务;请先核对 PID 和端口", flush=True)
        return stop_rc
    time.sleep(2)
    setattr(args, "_restart_mcp_preflight_done", mcp_preflight_done)
    return cmd_start(args)


# --------------------------------------------------------------------------- #
# DeepSeek Harness headless 一次性入口
# --------------------------------------------------------------------------- #
# dsh 三要素钦定位置(此后所有 dsh 调用统一从这里走):
#   vendor runtime : vendor/deepseek-harness/apps/cli/lib/bin.js
#   profile        : headless(一次性任务, stdout 拿答案, 退出码 0=成功)
#   patch          : data/dsh_profile_web_agent/cordis.patch.yml
#   DSH_HOME       : data/dsh_profile_web_agent/home(含 .env + .credentials.yaml)
DSH_REPO = REPO_ROOT / "vendor" / "deepseek-harness"
DSH_BIN = DSH_REPO / "apps" / "cli" / "lib" / "bin.js"
DSH_PROFILE_HOME = REPO_ROOT / "data" / "dsh_profile_web_agent" / "home"
DSH_PATCH = REPO_ROOT / "data" / "dsh_profile_web_agent" / "cordis.patch.yml"


def cmd_dsh(args: argparse.Namespace) -> int:
    """一次性调用 dsh headless 跑一个任务, stdout 透出, 退出码 = dsh 退出码。

    支持附加参数(经 argparse):
      --json                输出 newline-delimited JSON events (session/thinking/text/step_end.usage/final)
      --session-id <id>     resume 已有 session
      --permission-mode <preset>
      --approval-policy <ask|never>
      --add-dir <path>      额外授权目录(可叠加)
    """
    task = " ".join(args.task).strip()
    if not task:
        print('❌ dsh: 任务文本为空. 用法: python scripts/testlab_stack.py dsh [--json] "<任务>"')
        return 2
    if not DSH_BIN.exists():
        print(f"❌ dsh vendor 未落地: {DSH_BIN}")
        print("   先跑 bash scripts/vendor_dsh_full.sh 把 dsh 灌到 vendor/ 下")
        return 2
    if not DSH_PATCH.exists():
        print(f"❌ cordis.patch.yml 不在: {DSH_PATCH}")
        return 2
    DSH_PROFILE_HOME.mkdir(parents=True, exist_ok=True)

    passthrough: list[str] = []
    if getattr(args, "json", False):
        passthrough.append("--json")
    if getattr(args, "session_id", None):
        passthrough += ["--session-id", args.session_id]
    if getattr(args, "permission_mode", None):
        passthrough += ["--permission-mode", args.permission_mode]
    if getattr(args, "approval_policy", None):
        passthrough += ["--approval-policy", args.approval_policy]
    for d in (getattr(args, "add_dir", None) or []):
        passthrough += ["--add-dir", d]

    node = shutil.which("node") or "node"
    env = child_env()  # 自动去代理, 防 new-api 走代理被截胡
    env["DSH_HOME"] = str(DSH_PROFILE_HOME)
    cmd = [
        node,
        str(DSH_BIN),
        "--profile",
        "headless",
        "--patch",
        str(DSH_PATCH),
        *passthrough,
        task,
    ]
    is_json = "--json" in passthrough
    if not is_json:
        print(f"[dsh] bin    : {DSH_BIN}")
        print(f"[dsh] home   : {DSH_PROFILE_HOME}")
        print(f"[dsh] patch  : {DSH_PATCH}")
        print(f"[dsh] task   : {task}")
        print()  # 与 dsh stdout 分隔
    # 直接 exec, 让 dsh 的 stdout/stderr 透出到调用方 — 不开管道不被劫持
    proc = subprocess.run(cmd, cwd=str(REPO_ROOT), env=env, check=False)
    return proc.returncode


# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="DeepTutor 测试平台三件套启动器 (默认 8200 / 2026 / 3782)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    # `prepare` is forwarded to the stdlib-only script before application
    # imports; normal service management uses the arguments below.
    parser.add_argument("action", nargs="?", default="start", choices=["start", "stop", "status", "restart", "dsh", "browser-login"])
    parser.add_argument("task", nargs="*", help='dsh 子命令的任务文本(仅 action=dsh 时有效),如: dsh "打开百度 截图"')
    parser.add_argument(
        "--only", action="append", default=None,
        help="只操作指定服务: 默认 8200,2026,2027,2028,3782 或配置后的端口/key；可用逗号分隔或重复 --only",
    )
    parser.add_argument("--browser", default=None, help="browser-login 的 BrowserSkill 扩展实例 ID（在专用 profile 的扩展中复制）")
    parser.add_argument("--foreground", action="store_true", help="start 后前台跟随日志,Ctrl+C 只停止本轮启动的进程")
    # Service hosts must be supplied by the deployment supervisor, not an
    # implicit Python/Windows Shell delegation integrated into this command.
    parser.add_argument(
        "--web-mode",
        default="start",
        choices=["dev", "start"],
        help="前端模式: start=默认,按需构建并发布 standalone; dev=仅调试用 Next 开发服务器",
    )
    parser.add_argument(
        "--mcp", action=argparse.BooleanOptionalAction, default=True,
        help="默认按 TESTLAB_BACKEND_PORT（8200）的注册表启动/核对 enabled MCP;--no-mcp 显式降级",
    )
    # dsh 附加参数透传 — 这些 flag 只在 action=dsh 时生效, 不会污染 stack 主命令
    parser.add_argument("--json", action="store_true", help="[dsh] 输出 newline-delimited JSON events")
    parser.add_argument("--session-id", default=None, help="[dsh] resume 已有 session")
    parser.add_argument("--permission-mode", default=None, help="[dsh] 权限预设")
    parser.add_argument("--approval-policy", default=None, help="[dsh] approval policy")
    parser.add_argument("--add-dir", action="append", default=None, help="[dsh] +授权目录(可重复)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    handlers = {
        "start": cmd_start,
        "stop": cmd_stop,
        "status": cmd_status,
        "restart": cmd_restart,
        "browser-login": cmd_browser_login,
        "dsh": cmd_dsh,
    }
    return handlers[args.action](args)


if __name__ == "__main__":
    sys.exit(main())
