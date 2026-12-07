#!/usr/bin/env python3
"""Explicit interactive-session hosts, not boot/logon auto-start.

Run this entry point in an ordinary PowerShell. ``start`` creates and runs a
manual Windows task; ``status`` reads the task and original health interfaces;
``stop`` ends only this entry's named task. Existing healthy application
services are never silently adopted. A daemon is not stopped when stopping the
application stack: use the independently explicit ``stop daemon`` if needed.
"""
from __future__ import annotations

import argparse
import csv
import io
import os
from pathlib import Path
import subprocess
import sys
import time

if str(Path(__file__).resolve().parent.parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

ROOT = Path(__file__).resolve().parent.parent
STACK = ROOT / "scripts" / "testlab_stack.py"
TEMP = ROOT / "data" / "tmp"
HOSTS = {
    "stack": "DeepTutor-TestLab-Interactive",
    "daemon": "DeepTutor-BrowserSkill-Interactive",
}


def prepare_environment(host: str) -> dict[str, str]:
    TEMP.mkdir(parents=True, exist_ok=True)
    environment = dict(os.environ, TEMP=str(TEMP), TMP=str(TEMP), PYTHONUTF8="1")
    if host == "stack":
        environment["TESTLAB_EXTERNAL_MANAGEMENT"] = "1"
    else:
        environment["BSK_AUTO_START"] = "0"
    return environment


def source_command(arguments: list[str]) -> list[str]:
    from deeptutor.runtime.source_python import source_python_command

    return source_python_command(ROOT, arguments)


def host_command(host: str) -> list[str]:
    if host == "stack":
        return source_command([str(STACK), "start", "--foreground"])
    executable = Path(os.environ.get("BSK_EXE", str(Path.home() / ".local" / "bin" / "bsk.exe")))
    return [str(executable), "daemon", "start", "--foreground"]


def scheduled(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["schtasks.exe", *arguments], stdin=subprocess.DEVNULL,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=False, timeout=30,
    )


def task_state(host: str) -> dict[str, str | bool]:
    """An absent definition is distinct from an inaccessible host query."""
    try:
        query = scheduled("/Query", "/TN", HOSTS[host], "/FO", "CSV", "/V")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {
            "host": host, "present": None, "state": "查询失败", "query_ok": False,
            "error": f"{type(exc).__name__}: {exc}"[:800],
        }
    if query.returncode:
        return {
            "host": host, "present": False, "state": "未注册" if query.returncode == 1 else "查询失败",
            "query_ok": query.returncode == 1,
            "error": (query.stderr or query.stdout).strip()[:800],
        }
    rows = list(csv.DictReader(io.StringIO(query.stdout)))
    if len(rows) != 1:
        return {"host": host, "present": None, "state": "查询失败", "query_ok": False, "error": "任务定义数量异常"}
    task = rows[0]
    return {
        "host": host, "present": True, "state": task.get("Status", task.get("状态", task.get("状态:", "未知"))),
        "last_result": task.get("Last Result", task.get("上次运行结果", "")),
        "query_ok": True, "log": str(TEMP / f"hosted-{host}.log"),
    }


def daemon_status() -> subprocess.CompletedProcess[str]:
    executable = host_command("daemon")[0]
    if not Path(executable).is_file():
        raise RuntimeError(f"BrowserSkill CLI 不存在: {executable}")
    return subprocess.run(
        [executable, "status", "--json"], env=prepare_environment("daemon"),
        stdin=subprocess.DEVNULL, capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=False, timeout=8,
    )


def run_host(host: str) -> int:
    """Private child invoked only by the fixed task definition created below."""
    path = TEMP / f"hosted-{host}.log"
    TEMP.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", buffering=1) as log:
        process = subprocess.Popen(
            host_command(host), cwd=ROOT, env=prepare_environment(host),
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
        )
        return process.wait()


def start_host(host: str) -> int:
    state = task_state(host)
    if not state["query_ok"]:
        print(f"无法查询 {HOSTS[host]}，拒绝创建第二个宿主: {state['error']}", flush=True)
        return 1
    if state["present"]:
        print(f"{HOSTS[host]} 已存在（状态 {state['state']}），先 status 核对，不重复启动", flush=True)
        return 1
    if host == "daemon":
        try:
            existing = daemon_status()
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            print(f"daemon 状态未完成，不能据此创建第二实例: {exc}")
            return 1
        if existing.returncode == 0:
            print("BrowserSkill daemon 已可用，直接复用，不创建第二实例", flush=True)
            return 0
    command = (
        f'cmd.exe /d /s /c "cd /d {ROOT}&&'
        + subprocess.list2cmdline(source_command([str(Path(__file__).resolve()), "run-host", host])) + '"'
    )
    created = scheduled(
        "/Create", "/TN", HOSTS[host], "/SC", "ONCE", "/ST", "23:59",
        "/SD", "2099/01/01", "/RL", "LIMITED", "/IT", "/TR", command,
    )
    if created.returncode:
        print(created.stdout + created.stderr, flush=True)
        return created.returncode
    launched = scheduled("/Run", "/TN", HOSTS[host])
    if launched.returncode:
        print(launched.stdout + launched.stderr, flush=True)
        removed = scheduled("/Delete", "/F", "/TN", HOSTS[host])
        if removed.returncode:
            print("运行请求失败后任务定义清理未确认，请 status 核对，不再次创建", flush=True)
        return launched.returncode
    # Keep the manual definition for status/stop. It is never a boot or logon
    # trigger, and it will not automatically restart after the host exits.
    print(f"已请求 {HOSTS[host]} 独立交互宿主；日志 {TEMP / f'hosted-{host}.log'}", flush=True)
    return 0


def stop_host(host: str) -> int:
    state = task_state(host)
    if not state["query_ok"]:
        print(f"无法查询 {HOSTS[host]}，不按裸 PID 结束进程: {state['error']}", flush=True)
        return 1
    if not state["present"]:
        print(f"{HOSTS[host]} 未注册，不操作任何服务", flush=True)
        return 0
    ended = scheduled("/End", "/TN", HOSTS[host])
    if ended.returncode:
        print(ended.stdout + ended.stderr, flush=True)
        return ended.returncode
    removed = scheduled("/Delete", "/F", "/TN", HOSTS[host])
    if removed.returncode:
        print(removed.stdout + removed.stderr, flush=True)
        print("结束已请求但定义删除失败；请重新 status，不重复结束", flush=True)
        return removed.returncode
    print(f"已请求结束 {HOSTS[host]} 并删除其一次性定义；请 status 复核", flush=True)
    return 0


def show_status(host: str) -> None:
    import json

    print("HOST_STATUS", json.dumps(task_state(host), ensure_ascii=False), flush=True)
    if host == "stack":
        subprocess.run(
            source_command([str(STACK), "status"]),
            cwd=ROOT, env=prepare_environment(host), check=False,
        )
    else:
        try:
            result = daemon_status()
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            print(f"DAEMON_STATUS_UNKNOWN {exc}", flush=True)
        else:
            print(result.stdout or result.stderr, flush=True)


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if arguments[:1] == ["run-host"] and len(arguments) == 2 and arguments[1] in HOSTS:
        return run_host(arguments[1])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["start", "status", "stop"])
    parser.add_argument("host", choices=[*HOSTS, "all"], nargs="?", default="all")
    args = parser.parse_args(arguments)
    if os.name != "nt":
        print("此入口仅用于 Windows；Linux 请由 systemd 托管统一启动器")
        return 2
    selected = list(HOSTS) if args.host == "all" else [args.host]
    if args.action == "status":
        for host in selected:
            show_status(host)
        return 0
    if args.action == "stop":
        failed = False
        for host in selected:
            failed |= stop_host(host) != 0
        return int(failed)
    started: list[str] = []
    for host in selected:
        result = start_host(host)
        if result:
            for previous in started:
                rollback = stop_host(previous)
                print(f"第二阶段失败后，前序宿主 {previous} 的清理返回 {rollback}", flush=True)
            return result
        started.append(host)
        time.sleep(1)
    print("显式宿主创建完成；请 status 核验，再运行 python scripts/testlab_acceptance.py", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
