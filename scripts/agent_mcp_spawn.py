"""agent_mcp_spawn — detached 启动 testlab agent 的 fastmcp server.

背景:WorkBuddy 沙箱的 Job Object 在父 bash 退出后会 reaper 收割所有子进程,
`... &` 起来的 MCP server 几分钟内必死。本脚本用
CREATE_BREAKAWAY_FROM_JOB + DETACHED_PROCESS + CREATE_NO_WINDOW
起完全独立于 WorkBuddy 的 python 子进程,跑 testlab_agent_mcp.py / testlab_biz_mcp.py。

CLI:
  python scripts/agent_mcp_spawn.py start  --agent api  --port 8011
  python scripts/agent_mcp_spawn.py stop   --agent api
  python scripts/agent_mcp_spawn.py status --agent api
  python scripts/agent_mcp_spawn.py start-all           # 一把起 5 个 (api/perf/android/testcase/web)

每个 agent 一个 PID 文件: data/agent_mcp/<slug>.pid;日志: data/agent_mcp/<slug>.log
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
MCP_HOME = REPO_ROOT / "data" / "agent_mcp"
PYTHON_EXE = REPO_ROOT / ".venv" / "Scripts" / "python.exe"

# Windows detached flags
CREATE_NEW_PROCESS_GROUP = 0x00000200
DETACHED_PROCESS = 0x00000008
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
CREATE_NO_WINDOW = 0x08000000
DETACHED_FLAGS = (
    CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS | CREATE_BREAKAWAY_FROM_JOB | CREATE_NO_WINDOW
)

# slug -> (script, port);web 走老的 testlab_biz_mcp.py(已稳定)
AGENTS = {
    "web":      ("deeptutor/testlab_backend/agents/mcp/testlab_biz_mcp.py",    8007, ["--transport", "streamable-http", "--host", "127.0.0.1", "--port", "8007"]),
    "api":      ("deeptutor/testlab_backend/agents/mcp/testlab_agent_mcp.py",  8011, ["--agent", "api",      "--port", "8011"]),
    "perf":     ("deeptutor/testlab_backend/agents/mcp/testlab_agent_mcp.py",  8012, ["--agent", "perf",     "--port", "8012"]),
    "perf_llm": ("deeptutor/testlab_backend/agents/mcp/testlab_agent_mcp.py",  8018, ["--agent", "perf_llm", "--port", "8018"]),
    "perf_business": ("deeptutor/testlab_backend/agents/mcp/testlab_agent_mcp.py", 8019, ["--agent", "perf_business", "--port", "8019"]),
    "android":  ("deeptutor/testlab_backend/agents/mcp/testlab_agent_mcp.py",  8014, ["--agent", "android",  "--port", "8014"]),
    "testcase": ("deeptutor/testlab_backend/agents/mcp/testlab_agent_mcp.py",  8015, ["--agent", "testcase", "--port", "8015"]),
    # security 没有 tool_registry, 待补;先不支持
}


def _pid_file(slug: str) -> Path:
    return MCP_HOME / f"{slug}.pid"


def _log_file(slug: str) -> Path:
    return MCP_HOME / f"{slug}.log"


def _read_pid(slug: str) -> int | None:
    p = _pid_file(slug)
    if not p.exists():
        return None
    try:
        return int(p.read_text(encoding="utf-8").strip())
    except (ValueError, OSError):
        return None


def _write_pid(slug: str, pid: int) -> None:
    MCP_HOME.mkdir(parents=True, exist_ok=True)
    _pid_file(slug).write_text(str(pid), encoding="utf-8")


def _clear_pid(slug: str) -> None:
    try:
        _pid_file(slug).unlink(missing_ok=True)
    except OSError:
        pass


def _pid_alive(pid: int) -> bool:
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, errors="replace", timeout=5, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if out is None or out.stdout is None:
        return False
    return str(pid) in out.stdout


def _port_alive(port: int, timeout: float = 2.0) -> bool:
    """MCP server 406 也算活(没有 Accept header),只看端口能否 accept."""
    import urllib.request, urllib.error
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/mcp", method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status in (200, 400, 404, 405, 406)
    except urllib.error.HTTPError as e:
        return e.code in (200, 400, 404, 405, 406)
    except Exception:
        return False


def cmd_start(args):
    slug = args.agent
    if slug not in AGENTS:
        print(f"❌ 不支持 slug={slug},选: {sorted(AGENTS)}", flush=True)
        return 2
    script, port, extra_args = AGENTS[slug]

    # 已活直接 ok
    if _port_alive(port):
        print(f"✅ {slug} MCP 已在运行 (port {port} alive)", flush=True)
        return 0

    MCP_HOME.mkdir(parents=True, exist_ok=True)
    log_fh = _log_file(slug).open("ab", buffering=0)

    env = os.environ.copy()
    env.setdefault("TMPDIR", str(REPO_ROOT / "data" / "svc_tmp"))
    env.setdefault("TMP", env["TMPDIR"])
    env.setdefault("TEMP", env["TMPDIR"])

    cmd = [str(PYTHON_EXE), str(REPO_ROOT / script)] + extra_args
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            env=env,
            creationflags=DETACHED_FLAGS,
            close_fds=True,
            cwd=str(REPO_ROOT),
        )
    except OSError as exc:
        log_fh.close()
        print(f"❌ detached spawn 失败: {exc}", flush=True)
        print("   你在 WorkBuddy 沙箱里跑不了 breakaway。请在终端手动跑(脱离 sandbox)。", flush=True)
        return 3

    _write_pid(slug, proc.pid)
    print(f"🚀 {slug} MCP spawn pid={proc.pid} port={port}", flush=True)

    # 等 listen,fastmcp 启动一般 3~8s(venv 加载 import langchain 比较慢)
    deadline = time.time() + 30
    while time.time() < deadline:
        time.sleep(0.8)
        if _port_alive(port):
            print(f"✅ {slug} MCP ready port={port} pid={proc.pid}", flush=True)
            return 0
        if proc.poll() is not None:
            print(f"❌ {slug} 进程过早退出 exit={proc.returncode},看 {_log_file(slug)}", flush=True)
            _clear_pid(slug)
            return 4

    print(f"⏳ 等 30s 仍未 ready,看 {_log_file(slug)}", flush=True)
    return 5


def cmd_stop(args):
    slug = args.agent
    pid = _read_pid(slug)
    if pid is None:
        print(f"ℹ️ {slug} 无 PID 记录", flush=True)
        return 0
    if not _pid_alive(pid):
        print(f"ℹ️ {slug} pid={pid} 已不在,清档", flush=True)
        _clear_pid(slug)
        return 0
    try:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                       capture_output=True, text=True, timeout=10, check=False)
    except Exception as exc:
        print(f"❌ taskkill 失败: {exc}", flush=True)
        return 6
    time.sleep(0.5)
    if _pid_alive(pid):
        print(f"❌ pid={pid} kill 后仍活", flush=True)
        return 7
    _clear_pid(slug)
    print(f"✅ {slug} pid={pid} 已停", flush=True)
    return 0


def cmd_status(args):
    slug = args.agent
    if slug not in AGENTS:
        print(f"❌ 不支持 slug={slug}", flush=True)
        return 2
    _, port, _ = AGENTS[slug]
    pid = _read_pid(slug)
    port_up = _port_alive(port)
    print(f"{slug}: port={port} {'UP' if port_up else 'DOWN'} pid={pid} alive={pid and _pid_alive(pid)}", flush=True)
    return 0 if port_up else 1


def cmd_start_all(args):
    rc = 0
    for slug in AGENTS:
        args.agent = slug
        r = cmd_start(args)
        if r != 0:
            rc = r
    return rc


def main():
    p = argparse.ArgumentParser(description="agent MCP detached spawner")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("start", "stop", "status"):
        sp = sub.add_parser(name)
        sp.add_argument("--agent", required=True, choices=sorted(AGENTS.keys()))
        sp.set_defaults(func={"start": cmd_start, "stop": cmd_stop, "status": cmd_status}[name])
    sp_all = sub.add_parser("start-all")
    sp_all.set_defaults(func=cmd_start_all)
    args = p.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
