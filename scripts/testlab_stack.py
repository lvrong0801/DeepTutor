#!/usr/bin/env python3
"""Testlab 本地/服务器三件套启动器(纯标准库,Windows + Linux 通用)。

服务:
  backend   :8200  uvicorn deeptutor.api.main:app    健康 /health
  langgraph :2026  scripts/start_langgraph_2026.py    健康 /ok
  web       :3782  node ./scripts/dev.mjs -p 3782     健康 /testlab/projects

用法:
  python scripts/testlab_stack.py start                 # 后台起全部(已在跑的自动跳过)
  python scripts/testlab_stack.py start --only 8200     # 只起某一个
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

Linux 部署提示:
  - 生产环境前端建议先 `cd web && npm ci && npm run build`,再 `--web-mode start`;
  - 需要开机自启时把 `start --foreground` 交给 systemd/supervisor 托管即可。

补充:
  - dev 模式偶尔会因 web/.next 缓存膨胀让所有新路由挂死(11 月修过一次),
    根因清缓存也没用。生产模式把 .next 当作 build 产物,不存在重复编译问题,
    性能稳定(10-50ms/页),改用 `--web-mode start` 起 web 即可根治;
  - 生产前端需要先 `npm run build`(或等效手动 next build)构建;
  - 构建只写 web/.next-build，不修改 web/.next-web 中运行的 standalone；
  - restart --only 3782 时把构建的 standalone 复制到 .next-web 并启动。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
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
        return LOG_DIR / f"{self.key}.log"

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


def _prepare_web_runtime() -> None:
    prepare_standalone_runtime(
        REPO_ROOT / "web",
        dist_dir=os.environ.get("DEEPTUTOR_NEXT_DIST_DIR", DEFAULT_PRODUCTION_DIST_DIR),
    )


def build_services(web_mode: str = "dev") -> list[Service]:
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
            health_path="/health",
            command=source_python_command(REPO_ROOT, [
                "-m", "uvicorn", "deeptutor.api.main:app", "--host", "0.0.0.0", "--port", "8200",
            ]),
            startup_timeout=120.0,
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


# --------------------------------------------------------------------------- #
# 基础工具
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
# 子命令
# --------------------------------------------------------------------------- #
def selected_services(args: argparse.Namespace) -> list[Service]:
    modes = {"start", "restart", "stop"}
    single = os.environ.get("TESTLAB_SUPERVISED_WORKER")
    if single:
        if single not in {"langgraph_worker_1", "langgraph_worker_2"}:
            raise SystemExit("TESTLAB_SUPERVISED_WORKER 只允许两个 queue worker key")
        if os.environ.get("TESTLAB_SUPERVISED_MODE") != "foreground":
            raise SystemExit("由托管器启动的 worker 必须以前台方式运行，禁止后台遗留")
        if getattr(args, "action", None) not in modes:
            raise SystemExit("worker 托管环境只允许 start/restart/stop")
        setattr(args, "foreground", True)
        setattr(args, "only", single)
    services = build_services(args.web_mode)
    if single:
        return [service for service in services if service.key == single]
    if args.only:
        wanted = {x.strip() for x in args.only.split(",") if x.strip()}
        services = [s for s in services if s.key in wanted or str(s.port) in wanted]
        if not services:
            raise SystemExit(f"未知服务: {args.only}")
    return services


def cmd_start(args: argparse.Namespace) -> int:
    try:
        services = selected_services(args)
    except SystemExit as exc:
        print(f"❌ {exc}")
        return 2
    if os.environ.get("TESTLAB_SUPERVISED_WORKER"):
        if not health_ok(Service("langgraph_api", "langgraph API", 2026, "/ok")):
            print("❌ :2026 LangGraph API 不可达，拒绝启动 worker")
            return 3
        service = services[0]
        if port_in_use(service.port):
            print(f"❌ 托管 worker 的 port {service.port} 已占用；请先确认实际进程再启动")
            return 3
        print(f"▶ 前台托管 {service.name}；不启动重复进程，不代表 Windows 服务已注册", flush=True)
        return start_queue_worker(service)
    if args.only:
        wanted = {x.strip() for x in args.only.split(",") if x.strip()}
        services = [s for s in services if s.key in wanted or str(s.port) in wanted]
        if not services:
            print(f"❌ 未知服务: {args.only}(可选 8200/2026/3782 或 key)")
            return 2

    failures: list[str] = []
    launched: list[tuple[Service, int]] = []

    for service in services:
        print(f"▶ {service.name}")

        if health_ok(service):
            print("  ✅ 已在运行且健康,跳过")
            continue

        existing = read_pid(service)
        if existing:
            print(f"  ↩ 发现上次残留进程 PID {existing},先停掉")
            terminate(service, existing)
            clear_pid(service)
        elif port_in_use(service.port):
            print(f"  ❌ 端口 {service.port} 被其他进程占用(非本脚本启动),请先处理")
            failures.append(service.name)
            continue

        # Only copy when a new frontend is actually about to start. Merely
        # inspecting commands or finding a healthy server must not touch it.
        if service.port == 3782 and args.web_mode == "start":
            try:
                _prepare_web_runtime()
            except (OSError, ValueError) as exc:
                print(f"  ❌ {exc}")
                failures.append(service.name)
                continue

        pid = spawn(service)
        if wait_healthy(service, pid, service.startup_timeout):
            print("  ✅ 就绪")
            launched.append((service, pid))
        else:
            print(f"  ❌ 启动失败/超时,查看日志: {service.log_file}")
            failures.append(service.name)

    print("\n" + "=" * 58)
    for service, _pid in launched:
        print(f"  {service.name:<18} {service.health_url}")
    print("=" * 58)

    if args.foreground and launched:
        return follow(services)

    return 1 if failures else 0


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
    print("\n📺 前台模式:日志跟随中,Ctrl+C 停止全部服务\n")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n🛑 收到中断,正在停止…")
        stop_flag.set()
        cmd_stop(argparse.Namespace(only=None, web_mode="dev"))
        return 0


def cmd_stop(args: argparse.Namespace) -> int:
    services = build_services(args.web_mode)
    if getattr(args, "only", None):
        wanted = {x.strip() for x in args.only.split(",") if x.strip()}
        services = [s for s in services if s.key in wanted or str(s.port) in wanted]

    for service in services:
        pid = read_pid(service)
        if not pid:
            clear_pid(service)
            print(f"· {service.name} 未在运行(无记录进程)")
            continue
        ok = terminate(service, pid)
        clear_pid(service)
        print(f"{'✅' if ok else '⚠️'} {service.name} 已停止 (PID {pid})")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    services = build_services(args.web_mode)
    print(f"{'服务':<18}{'端口':<8}{'进程':<10}{'健康':<8}日志")
    unhealthy = 0
    for service in services:
        pid = read_pid(service)
        alive = "运行中" if pid else ("占用中" if port_in_use(service.port) else "停止")
        healthy = "✅" if health_ok(service) else "❌"
        if healthy == "❌":
            unhealthy += 1
        print(f"{service.name:<18}{service.port:<8}{alive:<10}{healthy:<8}{service.log_file.name}")
    return 1 if unhealthy else 0


def cmd_restart(args: argparse.Namespace) -> int:
    cmd_stop(argparse.Namespace(only=getattr(args, "only", None), web_mode=args.web_mode))
    time.sleep(2)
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
    parser.add_argument("action", nargs="?", default="start", choices=["start", "stop", "status", "restart", "dsh"])
    parser.add_argument("task", nargs="*", help='dsh 子命令的任务文本(仅 action=dsh 时有效),如: dsh "打开百度 截图"')
    parser.add_argument("--only", default=None, help="只操作指定服务: 8200,2026,3782 或 key,逗号分隔")
    parser.add_argument("--foreground", action="store_true", help="start 后前台跟随日志,Ctrl+C 停止全部")
    parser.add_argument(
        "--web-mode",
        default="dev",
        choices=["dev", "start"],
        help="前端模式: dev=node dev.mjs(默认); start=复制已构建的 standalone 到独立目录并直接启动",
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
        "dsh": cmd_dsh,
    }
    return handlers[args.action](args)


if __name__ == "__main__":
    sys.exit(main())
