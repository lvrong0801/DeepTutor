"""MCP 服务进程托管

给 mcp_servers 里配置了 command 的远程服务(sse/streamable_http)提供
「从前端一键拉起/回收本机进程」能力(跨平台,Windows/Linux 通用):

- start: 解析命令 → 独立会话拉起(存活于 uvicorn 重启之外) → pidfile 登记
  → 轮询 url 端口直到就绪(默认 45s)。
- stop: 优先按 pidfile 杀整棵进程树(Windows taskkill /F /T,Linux killpg),
  pidfile 缺失时按 url 端口反查 LISTENING PID(覆盖从 shell 手动拉起的服务)。
- alive: pidfile 存活 或 url 端口 TCP 连通;仅「远程 transport + 有 command + 有 url」
  的行返回布尔值,其余(stdio / 无 command)返回 None 表示不可托管,前端不显示开关。

command/args 支持占位符(启动时替换为运行环境真实路径,DB 数据可跨机器迁移):
  {python}      当前后端进程的 Python 解释器(sys.executable)
  {backend_dir} backend 源码目录
  {repo_dir}    仓库根目录

平台知识库(「rag」 slug)已由 DeepTutor 基座自带检索能力接管(见
agents/tools/mcp_plugins.py 中的 PLATFORM_KB_TOOLS),不再拉起外挂 MCP 进程;
BUILTIN_LAUNCH_SPECS 保留给确实需要本机托管的外部 stdio/streamable_http MCP。
ensure_builtin_launch_specs 幂等回填 command/args/env(为空或路径已失效时),
换机器(含 Linux)部署无需手工修数据。

stdio 类 MCP 由 MultiServerMCPClient 按会话自建进程,不参与本模块管理。
pidfile 记 "<pid> <create_time>",回收前比对 create_time 防 Windows PID 复用误杀。
"""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

try:
    import psutil  # langgraph-api 依赖链自带
except ImportError:  # pragma: no cover
    psutil = None

BACKEND_DIR = Path(__file__).resolve().parents[2]
WORKSPACE_DIR = BACKEND_DIR / "workspace"
LOGS_DIR = WORKSPACE_DIR / "logs"

_REMOTE_TRANSPORTS = ("sse", "streamable_http")
START_READY_TIMEOUT_S = 45

# 反查端口 / pidfile 回收时要求的进程镜像名白名单(防误杀无关进程)
# 收录 Windows 与 Linux 常见名;镜像名恒走小写
_KILLABLE_IMAGES = {
    "cmd.exe", "node.exe", "python.exe", "pythonw.exe", "pwsh.exe", "sh.exe", "bash.exe",
    "node", "npm", "npx", "python", "python3", "python3.11", "python3.12", "python3.13", "pythonw", "sh", "bash",
}

# 内置服务的标准启动命令(平台拥有);写入 DB 用占位符,启动时解析,跨机器可迁移
# 「rag」 slug 已由 DeepTutor 基座自带知识库接管,不再拉起外挂 MCP 进程;
# 这份映射只留给确实需要本机托管的外部 stdio/streamable_http MCP。
BUILTIN_LAUNCH_SPECS: dict[str, dict] = {}

# 内置服务在启动时从平台配置补齐的运行期环境变量(LightRAG 地址/凭据随「知识库」页走,
# 不写死在代码或 DB 里;换机器只需在平台重新登记知识库)
_KB_CONFIG = BACKEND_DIR.parent / "data" / "knowledge_bases" / "kb_config.json"


def _lightrag_env() -> dict[str, str]:
    """从平台知识库配置推导 rag MCP 的连接参数(LIGHTRAG_BASE_URL / LIGHTRAG_API_KEY)。

    内置 rag MCP 只是 LightRAG 的查询代理,真正的知识库由平台「知识库」页维护;
    这里取 kb_config.json 中第一条可用(ready 优先)的 lightrag_server 记录。
    读不到就返回空表,让脚本走自己的默认值,不影响进程拉起。
    """
    try:
        data = json.loads(_KB_CONFIG.read_text(encoding="utf-8"))
    except Exception:
        return {}
    entries = list((data.get("knowledge_bases") or {}).items())
    entries.sort(key=lambda kv: 0 if (kv[1] or {}).get("status") == "ready" else 1)
    for _name, cfg in entries:
        cfg = cfg or {}
        if str(cfg.get("type") or "") != "lightrag_server":
            continue
        url = str(cfg.get("server_url") or "").strip()
        if not url:
            continue
        env = {"LIGHTRAG_BASE_URL": url}
        if cfg.get("api_key"):
            env["LIGHTRAG_API_KEY"] = str(cfg["api_key"])
        return env
    return {}


def _builtin_runtime_env(slug: str) -> dict[str, str]:
    if slug == "rag":
        return _lightrag_env()
    return {}


def _resolve_placeholders(value: object) -> str:
    """command/args 元素中的 {python}/{backend_dir}/{repo_dir} 替换为运行环境路径"""
    text = str(value or "")
    return (
        text.replace("{python}", sys.executable)
        .replace("{backend_dir}", str(BACKEND_DIR))
        .replace("{repo_dir}", str(BACKEND_DIR.parent))
    )


def _pidfile(slug: str) -> Path:
    return LOGS_DIR / f"mcp-{slug}.pid"


def _logfile(slug: str) -> Path:
    return LOGS_DIR / f"mcp-{slug}.log"


def manageable(server) -> bool:
    """该记录是否支持进程托管(决定前端是否显示运行开关)。

    ``rag`` has migrated to ``PLATFORM_KB_TOOLS``; its legacy 8008 command is
    retained as a migration marker only. Never treat slug-only exceptions as a
    new launcher: start_server and process_alive go through this same guard.
    """
    if getattr(server, "slug", "") == "rag":
        return False
    return (
        bool((getattr(server, "command", None) or "").strip())
        and getattr(server, "transport", "") in _REMOTE_TRANSPORTS
        and bool((getattr(server, "url", None) or "").strip())
    )


def _url_host_port(url: str) -> tuple[str, int] | None:
    try:
        parsed = urlparse(url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        return host, port
    except Exception:
        return None


def _port_open(url: str, timeout: float = 0.5) -> bool:
    hp = _url_host_port(url)
    if not hp:
        return False
    try:
        with socket.create_connection(hp, timeout=timeout):
            return True
    except OSError:
        return False


def _pid_alive(pid: int) -> bool:
    if psutil is not None:
        return psutil.pid_exists(pid)
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _process_image(pid: int) -> str:
    if psutil is not None:
        try:
            return (psutil.Process(pid).name() or "").lower()
        except psutil.Error:
            return ""
    return ""


def _read_pidfile(slug: str) -> tuple[int, float] | None:
    pf = _pidfile(slug)
    if not pf.exists():
        return None
    try:
        pid_s, ts_s = pf.read_text(encoding="utf-8").split()
        return int(pid_s), float(ts_s)
    except Exception:
        return None


def _pidfile_pid_valid(slug: str) -> int | None:
    """pidfile 指向的活 pid;过期(死/PID 复用)自清"""
    entry = _read_pidfile(slug)
    if not entry:
        return None
    pid, created = entry
    if not _pid_alive(pid):
        _pidfile(slug).unlink(missing_ok=True)
        return None
    # 防 PID 复用:进程创建时间必须等于登记值
    if psutil is not None:
        try:
            if abs(psutil.Process(pid).create_time() - created) > 1.0:
                _pidfile(slug).unlink(missing_ok=True)
                return None
        except psutil.Error:
            _pidfile(slug).unlink(missing_ok=True)
            return None
    return pid


def _listening_pid_by_port(port: int) -> int | None:
    """反查本地 LISTENING 该端口的 PID(覆盖手工/外部拉起的实例)。

    优先 psutil.net_connections(跨平台);Windows 无 psutil / 权限不足时退回 netstat 解析。
    """
    if psutil is not None:
        try:
            for conn in psutil.net_connections(kind="tcp"):
                if (
                    conn.status == "LISTEN"
                    and conn.laddr is not None
                    and conn.laddr.port == port
                    and conn.pid
                    and _pid_alive(conn.pid)
                ):
                    return conn.pid
        except (psutil.Error, OSError):
            pass
    if os.name != "nt":
        return None
    try:
        out = subprocess.run(
            ["netstat", "-ano", "-p", "tcp"],
            capture_output=True, text=True, encoding="gbk", errors="replace", timeout=15,
        ).stdout
    except Exception:
        return None
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        local, state = parts[1].lower(), parts[3]
        if local.endswith(f":{port}") and (state == "LISTENING" or state == "侦听"):
            try:
                pid = int(parts[-1])
            except ValueError:
                continue
            if _pid_alive(pid):
                return pid
    return None


def _kill_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=30)
    else:  # 非 Windows 环境仅尽力而为
        try:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        except Exception:
            try:
                os.kill(pid, signal.SIGKILL)
            except Exception:
                pass


def process_alive(server) -> bool | None:
    """None=不可托管;bool=运行状态(pidfile 存活优先,端口连通兜底)"""
    if not manageable(server):
        return None
    if _pidfile_pid_valid(server.slug) is not None:
        return True
    return _port_open(server.url)


def _log_tail(slug: str, limit: int = 600) -> str:
    """日志尾部若干字符,给启动失败的回执用(不抛异常)"""
    try:
        text = _logfile(slug).read_text(encoding="utf-8", errors="replace")
    except Exception:
        return "无日志"
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return " | ".join(lines[-3:])[-limit:]


def start_server(server) -> dict:
    """拉起进程;ValueError 由路由层转 400。返回 {ok, alive, pid, message}"""
    if not manageable(server):
        raise ValueError("该服务未配置启动命令(command),无法从平台启动")
    current = process_alive(server)
    if current:
        return {"ok": True, "alive": True, "pid": _pidfile_pid_valid(server.slug), "message": None}

    raw_command = _resolve_placeholders((server.command or "").strip())
    resolved = shutil.which(raw_command)
    if not resolved:
        raise ValueError(
            f"命令不存在: {raw_command}"
            "(command/args 支持 {python}/{backend_dir}/{repo_dir} 占位符)"
        )

    args = [_resolve_placeholders(a) for a in (server.args or [])]
    if os.name == "nt" and resolved.lower().endswith((".cmd", ".bat")):
        cmdline = ["cmd.exe", "/d", "/c", resolved, *args]
    else:
        cmdline = [resolved, *args]

    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    # 内置服务:先用平台配置(知识库地址/凭据)补齐,再让 DB 里的 env 覆盖
    env.update(_builtin_runtime_env(server.slug))
    env.update(server.env or {})

    log_fh = _logfile(server.slug).open("a", encoding="utf-8", errors="replace")
    try:
        log_fh.write(f"\n$ {json.dumps(cmdline, ensure_ascii=False)}\n")
        log_fh.flush()
        kwargs: dict = {"stdout": log_fh, "stderr": subprocess.STDOUT,
                        "stdin": subprocess.DEVNULL, "cwd": str(WORKSPACE_DIR), "env": env}
        if os.name == "nt":
            # CREATE_NO_WINDOW + CREATE_NEW_PROCESS_GROUP 与 stack.py 对齐。
            # 不要叠加 DETACHED_PROCESS——它会让 Windows 为 console subsystem
            # 子进程新分配一个空白 console 窗口(起 MCP server 时弹黑框)。
            # CREATE_NO_WINDOW 单独已能让子进程不显示窗口;NEW_PROCESS_GROUP
            # 让子进程脱离 Ctrl+C 连带,已经足够。
            kwargs["creationflags"] = (
                subprocess.CREATE_NO_WINDOW
                | subprocess.CREATE_NEW_PROCESS_GROUP
            )
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(cmdline, **kwargs)
    finally:
        log_fh.close()

    if psutil is not None:
        try:
            created = psutil.Process(proc.pid).create_time()
        except psutil.Error:
            created = time.time()
    else:
        created = time.time()
    _pidfile(server.slug).write_text(f"{proc.pid} {created}", encoding="utf-8")

    deadline = time.time() + START_READY_TIMEOUT_S
    while time.time() < deadline:
        if _port_open(server.url):
            return {"ok": True, "alive": True, "pid": proc.pid, "message": None}
        # 进程已退出就别干等 45s:直接带日志尾部返回,前端能立刻看到真正原因
        if proc.poll() is not None:
            _pidfile(server.slug).unlink(missing_ok=True)
            return {
                "ok": False,
                "alive": False,
                "pid": proc.pid,
                "message": f"进程启动后立即退出(exit={proc.returncode}):{_log_tail(server.slug)}",
            }
        time.sleep(0.5)
    return {
        "ok": True,
        "alive": False,
        "pid": proc.pid,
        "message": f"进程已启动但 {START_READY_TIMEOUT_S}s 内端口未就绪,请查看日志 workspace/logs/mcp-{server.slug}.log",
    }


def stop_server(server) -> dict:
    """回收进程也无妨;无 pidfile 时按 url 端口反查。返回 {ok, alive, message}"""
    pid = _pidfile_pid_valid(server.slug)
    if pid is None:
        hp = _url_host_port(getattr(server, "url", "") or "")
        if hp:
            pid = _listening_pid_by_port(hp[1])
    if pid is None:
        return {"ok": True, "alive": False, "message": "未发现运行中的进程"}

    image = _process_image(pid)
    if image and image not in _KILLABLE_IMAGES:
        return {"ok": False, "alive": True,
                "message": f"目标进程镜像为 {image},不在可终止白名单 {sorted(_KILLABLE_IMAGES)},拒绝操作"}

    _kill_tree(pid)
    _pidfile(server.slug).unlink(missing_ok=True)

    deadline = time.time() + 10
    while time.time() < deadline:
        if not _pid_alive(pid):
            break
        time.sleep(0.3)
    alive = _pid_alive(pid)
    return {"ok": not alive, "alive": alive, "message": None if not alive else "进程未在 10s 内退出"}


# ===================================================================== 内置服务确保

def _spec_fix_needed(command: str | None, args: list | None) -> bool:
    """内置行的启动命令缺失或解析后已失效(如换机器后残留旧绝对路径)"""
    raw = (command or "").strip()
    if not raw:
        return True
    resolved = _resolve_placeholders(raw)
    if shutil.which(resolved) is None and not Path(resolved).exists():
        return True
    first = (args or [None])[0]
    if isinstance(first, str) and first.endswith(".py") and not Path(_resolve_placeholders(first)).exists():
        return True
    return False


async def ensure_builtin_launch_specs() -> None:
    """启动钩子:内置 MCP 服务(目前 rag/LightRAG KB)的托管启动命令由代码维护。

    command 为空或解析后失效时改写为 BUILTIN_LAUNCH_SPECS 的占位符写法,
    跨机器(含 Linux)部署无需手工修库;用户自建的行不受影响。
    任何异常只记日志,不阻塞后端启动。
    """
    try:
        from sqlalchemy import select

        from deeptutor.testlab_backend.config.database import async_session_factory
        from deeptutor.testlab_backend.models.skill_package import MCPServer

        async with async_session_factory() as session:
            for slug, spec in BUILTIN_LAUNCH_SPECS.items():
                row = (
                    await session.execute(select(MCPServer).where(MCPServer.slug == slug))
                ).scalar_one_or_none()
                if row is None or not _spec_fix_needed(row.command, row.args):
                    continue
                row.command = spec["command"]
                row.args = list(spec["args"])
                row.env = dict(spec["env"])
                await session.commit()
                print(f"[OK] MCP '{slug}' launch command ensured: {row.command} {' '.join(row.args)}")
    except Exception as exc:  # 启动期兜底,勿抛
        print(f"[WARN] ensure_builtin_launch_specs skipped: {exc}")
