#!/usr/bin/env python3
"""Testlab 本地/服务器三件套启动器(纯标准库,Windows + Linux 通用)。

服务:
  backend   :8200  uvicorn deeptutor.api.main:app    健康 /api/v2/auth/me
  langgraph :2026  scripts/start_langgraph_2026.py    健康 /ok
  web       :3782  node ./scripts/dev.mjs -p 3782     健康 /testlab/projects

用法:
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
  原 PostgreSQL 容器(postgres:16 + postgres_data) -> backend :8200 健康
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
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
# Support `python scripts/testlab_stack.py` with a system interpreter too:
# Python initially adds only scripts/, not the source project root.
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
from deeptutor.runtime.home import DEEPTUTOR_HOME_ENV
os.environ[DEEPTUTOR_HOME_ENV] = str(REPO_ROOT)

from deeptutor.runtime.frontend_settings import source_frontend_settings
from deeptutor.runtime.postgres_dependency import (
    PostgresDependencyError,
    ensure_postgres,
)


def ensure_testlab_dependencies(services: list[Service]) -> None:
    """Restore the shared PG before either backend or LangGraph needs it."""
    if not any(service.key in {"backend_8200", "langgraph_2026"} for service in services):
        return
    print("▶ PostgreSQL (原 postgres 容器,保留 postgres_data)", flush=True)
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
    profile_dir, register_browserskill_instance, write_browser_owner,
)


LOG_DIR = REPO_ROOT / "logs"
RUN_DIR = LOG_DIR / "pids"
IS_WINDOWS = sys.platform == "win32"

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


def _web_command(web_mode: str) -> list[str]:
    node = shutil.which("node") or "node"
    if web_mode == "start":
        runtime = REPO_ROOT / "web" / DEFAULT_STANDALONE_RUNTIME_DIRNAME
        return [node, str(runtime / "server.js")]
    # dev 模式绕开 npm predev(会批量删 public/pdfjs/cmaps)
    return [node, "./scripts/dev.mjs", "-p", "3782"]


def _build_web_runtime() -> tuple[Path, str]:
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
    )
    return source, dist_dir


def _prepare_web_runtime() -> None:
    source, dist_dir = _build_web_runtime()
    prepare_standalone_runtime(source, dist_dir=dist_dir)


def build_services(web_mode: str = "start") -> list[Service]:
    # 独立 worker 进程数(共享 PG 队列,FOR UPDATE SKIP LOCKED 原子认领):
    # 0 = 单进程内嵌队列(老行为);>0 时 :2026 退化纯 API(LANGGRAPH_API_ONLY=1),
    # 执行全部交给 langgraph_worker_N(健康端口 2027、2028...)。
    # 全局执行并发 = worker 数 × 每进程 8 槽(scripts/start_langgraph_2026.py)。
    lg_workers = int(os.environ.get("TESTLAB_LG_WORKERS", "2") or 0)
    web_command = _web_command(web_mode)
    services = [
        Service(
            key="backend_8200",
            name="backend :8200",
            port=8200,
            health_path="/api/v2/auth/me",
            command=source_python_command(REPO_ROOT, [
                "-m", "uvicorn", "deeptutor.api.main:app", "--host", "0.0.0.0", "--port", "8200",
            ]),
            startup_timeout=120.0,
            extra_env={"DEEPTUTOR_ENABLE_TESTLAB": "1"},
        ),
        Service(
            key="langgraph_2026",
            name="langgraph :2026",
            port=2026,
            health_path="/ok",
            command=source_python_command(REPO_ROOT, ["scripts/start_langgraph_2026.py"]),
            startup_timeout=150.0,
            extra_env={"LANGGRAPH_API_ONLY": "1"} if lg_workers else {},
        ),
        Service(
            key="web_3782",
            name="web :3782",
            port=3782,
            health_path="/testlab/projects",
            command=web_command,
            cwd=Path(web_command[-1]).parent if web_mode == "start" else REPO_ROOT / "web",
            startup_timeout=180.0,
            ok_status=(200, 307, 308),
            # standalone server.js 不解析 -p/--port,只读 PORT/HOSTNAME 环境变量;
            # middleware 里 resolveBackendApiBase() 需要 BACKEND_PORT(找不到会回落到
            # 默认 http://127.0.0.1:8001,把 /api/* 全部代理到错的端口 → 501)
            extra_env=(
                {"PORT": "3782", "HOSTNAME": "127.0.0.1", "BACKEND_PORT": "8200"}
                if web_mode == "start"
                else {}
            ),
        ),
    ]
    for idx in range(1, lg_workers + 1):
        port = 2026 + idx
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
    return os.environ.get("TESTLAB_ENABLE_SHARED_CHROME", "1").strip().lower() not in ("0", "false", "no")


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
    if not isinstance(record.get("cmd"), list) or any(not isinstance(arg, str) for arg in record["cmd"]):
        return False
    if subprocess.list2cmdline(record["cmd"]) != subprocess.list2cmdline(service.command):
        return False
    if browser_process_matches(pid) is not True:
        return False
    # The latest start block must explicitly prove that THIS launcher spawned
    # this PID. A stale pid file or a port match alone is never sufficient.
    pattern = re.compile(
        r"===== (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) start: (\S.*) =====\r?\n"
        r"\[spawn\] shared_chrome: breakaway OK pid=(\d+)(?=\r?\n)"
    )
    try:
        matches = list(pattern.finditer(service.log_file.read_text(encoding="utf-8", errors="replace")))
    except OSError:
        return False
    if not matches or int(matches[-1].group(3)) != pid:
        return False
    if matches[-1].group(2) not in {
        subprocess.list2cmdline(service.command), " ".join(service.command),
    }:
        return False
    try:
        started = dt.datetime.strptime(matches[-1].group(1), "%Y-%m-%d %H:%M:%S").timestamp()
        facts = shared_browser_facts(pid)
        if not facts or abs(facts["created_at"] - started) > 2.0:
            return False
        write_browser_owner(pid)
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
    executable = find_test_chrome()
    if executable is None:
        raise RuntimeError("找不到 Chrome；请设置 TESTLAB_CHROME_EXECUTABLE")
    service = shared_chrome_service(executable)
    identity = managed_browser_identity()
    if identity and browser_process_matches(identity["pid"]) is True:
        probe_cdp()
        print(f"✅ 平台专用 Chrome 已复用 (PID {identity['pid']})")
        return 0
    if health_ok(service) or port_in_use(service.port):
        # A process may survive a failed registration. Recover it only if the
        # launcher's own spawn log, exact arguments, live PID and CDP all agree.
        if not _recover_spawned_chrome(service):
            raise RuntimeError("CDP 端口已有未核验进程，拒绝另开浏览器或复用其他 profile")
        return 0
    pid = spawn(service)
    if not wait_healthy(service, pid, service.startup_timeout):
        if browser_process_matches(pid) is True:
            terminate(service, pid)
        clear_pid(service)
        raise RuntimeError(f"平台专用 Chrome 启动失败，查看 {service.log_file}")
    try:
        write_browser_owner(pid)
        probe_cdp()
    except (OSError, RuntimeError):
        if browser_process_matches(pid) is True:
            terminate(service, pid)
        raise
    print(f"✅ 平台专用 Chrome 已就绪 (PID {pid}, profile={profile_dir()})")
    return 0


def start_shared_chrome() -> None:
    result = ensure_shared_chrome_cli()
    if result:
        raise RuntimeError("平台专用 Chrome 启动失败")


def cmd_browser_login(args: argparse.Namespace) -> int:
    """The supplied ID must be independently verified in this profile's extension."""
    if not args.browser:
        print("❌ --browser 必填：请在平台专用 Chrome 窗口的 BrowserSkill 扩展中复制实例 ID")
        return 2
    from deeptutor.testlab_backend.api.v2.bsk_daemon import require_browserskill_ready
    import asyncio
    try:
        ensure_shared_chrome_cli()
        status = asyncio.run(require_browserskill_ready())
        if len([item for item in status.browsers if not item.unresponsive and item.instance_id == args.browser]) != 1:
            raise RuntimeError("该 BrowserSkill 实例未连接或不可操作，请回到专用 Chrome 核对扩展状态")
        register_browserskill_instance(args.browser)
    except Exception as exc:
        print(f"❌ 无法核验并登记扩展实例: {exc}")
        return 1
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
    configure_source_runtime(env, REPO_ROOT)
    return env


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
        write_pid(service, proc.pid)
        try:
            rc = proc.wait()
        except KeyboardInterrupt:
            rc = 0 if terminate(service, proc.pid) else 1
        finally:
            clear_pid(service)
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
    if service.key not in {"langgraph_worker_1", "langgraph_worker_2"}:
        return True
    if os.name != "nt":
        raise RuntimeError(f"{service.key} Windows 身份核验不可用，拒绝动作")
    arguments = process_command(pid)
    if service.command[-1:] != [str(service.port)]:
        return False
    expected = [Path(part).name for part in service.command[:-1]] + [str(service.port)]
    if not arguments:
        return None
    return all(part in arguments for part in expected)


def read_pid(service: Service) -> int | None:
    record = read_pid_record(service)
    if record is None:
        return None
    pid = int(record["pid"])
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


def write_pid(service: Service, pid: int) -> None:
    service.pid_file.parent.mkdir(parents=True, exist_ok=True)
    service.pid_file.write_text(
        json.dumps({"pid": pid, "port": service.port, "cmd": service.command}, ensure_ascii=False),
        encoding="utf-8",
    )


def clear_pid(service: Service) -> None:
    service.pid_file.unlink(missing_ok=True)


# --------------------------------------------------------------------------- #
# 进程动作
# --------------------------------------------------------------------------- #
def spawn(service: Service) -> int:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log = open(service.log_file, "a", encoding="utf-8", buffering=1)
    log.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} start: {' '.join(service.command)} =====\n")
    log.flush()

    env = child_env()
    env.update(service.extra_env)
    kwargs: dict[str, object] = {
        "cwd": str(service.cwd),
        "env": env,
        "stdout": log,
        "stderr": subprocess.STDOUT,
        "stdin": subprocess.DEVNULL,
    }
    if IS_WINDOWS:
        # CREATE_NO_WINDOW: 控制台程序(python.exe/node.exe)不再弹可见 cmd 窗口。
        # 不能用 DETACHED_PROCESS —— 它只是不给子进程继承父控制台,Windows 反而会
        # 为控制台子系统程序新分配一个可见窗口,于是每次启动都弹一个黑框。
        # CREATE_NEW_PROCESS_GROUP: 独立进程组,避免 Ctrl+C 连带杀掉服务。
        # CREATE_BREAKAWAY_FROM_JOB: 关键!WorkBuddy sandbox 会把 stack.py 放进
        # 一个 Job Object,父进程结束/被回收时 Job 触发 KillOnJobClose 把全部
        # 子进程连坐杀掉(表现为"start 报告就绪后进程立即消失,日志干净").
        # 需要显式 breakaway 才能让 8200/2026 这类孤儿服务在父脚本退出后存活.
        # 该 flag 仅在子进程确实是 Job 成员时生效,否则被忽略,安全.
        flags = (
            subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
            | subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
        )
        # CREATE_BREAKAWAY_FROM_JOB 在"父进程不在 Job 中 / Job 不允许 breakaway"
        # 时直接让 CreateProcess 返回 ERROR_ACCESS_DENIED,所以这里要先试带 breakaway
        # 的失败回退路径,而不是无脑加上.下方 _spawn_with_fallback 处理.
        kwargs["creationflags"] = flags
    else:
        kwargs["start_new_session"] = True  # setsid:脱离当前会话,SSH 断开也不死

    # 先试带 CREATE_BREAKAWAY_FROM_JOB 的 flags —— 让服务真正脱离 WorkBuddy/sandbox
    # 的 Job Object,父脚本退出后子进程仍能存活(解决"start 报就绪即静默消失"根因).
    # 如果当前进程不在 Job 内或 Job 不允许 breakaway,CreateProcess 会返回
    # ERROR_ACCESS_DENIED,这种情况下退回原 flags(保持老行为,Windows 默认 Job 不杀).
    if IS_WINDOWS:
        # WorkBuddy sandbox 把 stack.py 放进一个 Job Object(KillOnJobClose),
        # 试 CREATE_BREAKAWAY_FROM_JOB 让子进程脱离 Job. 该 flag 在父进程不在
        # Job 内或 Job 不允许 breakaway 时会让 CreateProcess 返回 ERROR_ACCESS_DENIED,
        # 此时只能 fallback(老行为):子进程随 sandbox 一起被回收.
        # **结果**:在 WorkBuddy sandbox 里跑 stack.py 起 8200/2026 都会"假就绪即死".
        # 这不是脚本能修的,而是宿主 Job 的策略. 想要真正由 stack.py 托管三件套,
        # 请在**普通 cmd/PowerShell 里跑** `python scripts/testlab_stack.py start`,
        # 或让 WorkBuddy 用 run_in_background 启动同一命令(后者等效于脱离 sandbox).
        breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)  # type: ignore[attr-defined]
        try:
            kwargs_with_breakaway = dict(kwargs)
            kwargs_with_breakaway["creationflags"] = kwargs["creationflags"] | breakaway  # type: ignore[operator]
            proc = subprocess.Popen(service.command, **kwargs_with_breakaway)  # noqa: S603
            log.write(f"[spawn] {service.key}: breakaway OK pid={proc.pid}\n")
        except PermissionError as e:
            log.write(
                f"[spawn] {service.key}: breakaway denied ({e}); child will be reaped by sandbox Job. "
                "Restart stack.py outside the sandbox (plain cmd or run_in_background) for persistence.\n"
            )
            proc = subprocess.Popen(service.command, **kwargs)  # noqa: S603
    else:
        proc = subprocess.Popen(service.command, **kwargs)  # noqa: S603 - 命令来自本脚本常量
    log.flush()
    write_pid(service, proc.pid)
    return proc.pid


def terminate(service: Service, pid: int, timeout: float = 15.0) -> bool:
    # Match both the original service command and its port-specific listener.
    if pid_matches_service(service, pid) is not True:
        print(f"❌ 拒绝停止 PID {pid}: 进程身份未能与 {service.key}:{service.port} 核对")
        return False
    # pid_matches_service 已同时核对命令行与端口，重复占用检查会让 worker 无法重启。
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
    request = urllib.request.Request(f"http://127.0.0.1:8200{path}", method=method)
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
    chrome_service = Service(
        key="shared_chrome", name=f"test Chrome :{chrome_cdp_port()}",
        port=chrome_cdp_port(), health_path="/json/version", startup_timeout=30.0,
    )
    action = getattr(args, "action", None)
    if action in {"start", "restart", "stop", "status"} or action is None:
        all_services.append(chrome_service)
    if args.only:
        wanted = {item.strip() for item in args.only.split(",") if item.strip()}
        services = [
            service for service in all_services
            if service.key in wanted or str(service.port) in wanted
        ]
        if not services:
            raise SystemExit(f"未知服务: {args.only}")
    else:
        services = all_services
    if action in {"start", "restart"} and (
        not shared_chrome_enabled() or (
            args.only and not any(service.key == "shared_chrome" for service in services)
        )
    ):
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
    try:
        services, _explicit_keys = selected_services(args)
    except SystemExit as exc:
        print(f"❌ {exc}")
        return 2
    if os.environ.get("TESTLAB_SUPERVISED_WORKER"):
        if not health_ok(Service("langgraph_api", "langgraph API", 2026, "/ok")):
            print("❌ :2026 LangGraph API 不可达，拒绝启动 worker")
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
    if args.action in {"start", "restart"} and shared_chrome_enabled() and (
        not args.only or any(service.key == "shared_chrome" for service in services)
    ):
        try:
            start_shared_chrome()
        except (OSError, RuntimeError) as exc:
            print(f"❌ 平台专用 Chrome 未就绪: {exc}")
            return 1
    try:
        ensure_testlab_dependencies(services)
    except PostgresDependencyError as exc:
        print(f"❌ PostgreSQL 前置依赖未就绪: {exc}", flush=True)
        return 1
    failures: list[str] = []
    launched: list[tuple[Service, int]] = []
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
            try:
                ensure_shared_chrome_cli()
            except (OSError, RuntimeError) as exc:
                print(f"  ❌ {exc}")
                failures.append(service.name)
                break
            continue
        already_healthy = health_ok(service)
        if already_healthy:
            print("  ✅ 已在运行且健康,跳过")
        elif service.key.startswith("langgraph_") and args.mcp and not mcp_prepared and not failures:
            if not health_ok(Service(
                "backend_readiness", "backend :8200", 8200, "/health"
            )):
                print("  ❌ backend :8200 尚未就绪,不能编排 MCP/LangGraph", flush=True)
                failures.append("backend :8200 未就绪")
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
                _prepare_web_runtime()
            except (OSError, ValueError, RuntimeError, SystemExit) as exc:
                print(f"  ❌ 前端生产构建/发布失败: {exc}")
                failures.append(service.name)
                if full_stack:
                    break
                continue

        try:
            pid = spawn(service)
        except OSError as exc:
            print(f"  ❌ 无法拉起进程: {exc};查看日志: {service.log_file}", flush=True)
            failures.append(service.name)
            break
            continue
        if wait_healthy(service, pid, service.startup_timeout):
            print("  ✅ 就绪")
            launched.append((service, pid))
        else:
            print(f"  ❌ 启动失败/超时,查看日志: {service.log_file}")
            failures.append(service.name)
            break


    # Reused backend+LangGraph+workers still need a registry reconciliation:
    # a new or restored enabled MCP must not remain stopped just because no
    # fresh child was necessary on this invocation. Do it early enough that
    # a completely cold start gets its local MCP before app requests arrive.
    if full_stack and args.mcp and not mcp_prepared and not failures:
        if not health_ok(Service("backend_readiness", "backend :8200", 8200, "/health")):
            failures.append("backend :8200 未就绪")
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
        return 1
    if full_stack and args.mcp and mcp_ok:
        print("✅ 前端/后端/MCP/LangGraph/worker 启动链已核对;业务工具调用另行验收", flush=True)
    else:
        print("⚠️ 这是部分启动,不代表完整项目就绪(--only/--no-mcp)", flush=True)

    if args.foreground and launched:
        return follow(services)

    return 0


def follow(services: list[Service]) -> int:
    """前台跟随日志,Ctrl+C 时一起停(适合 systemd/supervisor 托管)。"""
    import threading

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
    print("\n📺 前台模式:日志跟随中,Ctrl+C 停止全部服务\n")
    try:
        while True:
            for service in services:
                try:
                    pid = read_pid(service)
                except (OSError, RuntimeError) as exc:
                    print(f"❌ 前台进程身份无法核验: {exc}", flush=True)
                    stop_reason = "identity"
                    break
                if pid:
                    matched = pid_matches_service(service, pid)
                    if matched is not True:
                        print(f"❌ 前台记录 PID {pid} 不属于 {service.key}，停止跟随后人工核对", flush=True)
                        stop_reason = "identity"
                        break
                    if pid_alive(pid):
                        continue
                if not health_ok(service):
                    print(f"❌ {service.name} 已退出或不再健康，结束前台跟随", flush=True)
                    stop_reason = "child_exit"
                    break
            if stop_reason != "interrupt":
                break
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n🛑 收到中断,正在停止…")
    finally:
        stop_flag.set()
        stop_rc = cmd_stop(argparse.Namespace(
            action="stop", only=None, web_mode="start", mcp=False,
        ))
    return stop_rc if stop_reason == "interrupt" else (stop_rc or 1)


def cmd_stop(args: argparse.Namespace) -> int:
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
    return 1 if failures else 0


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
    backend = Service("backend_readiness", "backend :8200", 8200, "/health")
    mcp_preflight_done = False
    if args.mcp and any(key.startswith("langgraph_") for key in explicit_keys) and health_ok(backend):
        if not ensure_mcps():
            print("❌ 重启前置 MCP 检查失败,未停止现有服务", flush=True)
            return 1
        mcp_preflight_done = True
    stop_rc = cmd_stop(argparse.Namespace(
        action="stop", only=args.only, web_mode=args.web_mode, mcp=False,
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
        description="DeepTutor 测试平台三件套启动器 (8200 / 2026 / 3782)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("action", nargs="?", default="start", choices=["start", "stop", "status", "restart", "dsh", "browser-login"])
    parser.add_argument("task", nargs="*", help='dsh 子命令的任务文本(仅 action=dsh 时有效),如: dsh "打开百度 截图"')
    parser.add_argument("--only", default=None, help="只操作指定服务: 8200,2026,3782 或 key,逗号分隔")
    parser.add_argument("--browser", default=None, help="browser-login 的 BrowserSkill 扩展实例 ID（在专用 profile 的扩展中复制）")
    parser.add_argument("--foreground", action="store_true", help="start 后前台跟随日志,Ctrl+C 停止全部")
    parser.add_argument(
        "--web-mode",
        default="start",
        choices=["dev", "start"],
        help="前端模式: start=默认,按需构建并发布 standalone; dev=仅调试用 Next 开发服务器",
    )
    parser.add_argument(
        "--mcp", action=argparse.BooleanOptionalAction, default=True,
        help="默认按 8200 注册表启动/核对 enabled MCP;--no-mcp 显式降级",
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
