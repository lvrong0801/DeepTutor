"""Dev 编译缓存清理服务(系统驻留任务)。

背景:Turbopack 把 web/.next 当作增量编译缓存,长期累积后会损坏(9-11 月曾因此让
所有未编译路由挂死,"点资料没反应")。这里实现"超过阈值才清,清了自动起 dev"的
幂等逻辑,供 APScheduler 每周一 06:30 调用。

只清理 web/.next 这一个路径,任何其他文件/目录都不触碰。
"""

from __future__ import annotations

import asyncio
import errno
import http.client
import logging
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

logger = logging.getLogger(__name__)

# 清理阈值:低于此大小不动手,只在日志写一行"skip"
THRESHOLD_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB

NEXT_CACHE_DIR = Path("web") / ".next"
STACK_SCRIPT = Path("scripts") / "testlab_stack.py"
DEV_HEALTH_URL = ("127.0.0.1", 3782, "/chat")  # host, port, path
DEV_PORT = 3782


def _dir_size(path: Path) -> int:
    """累加目录下所有文件大小,忽略无法读取的文件(不中断)。"""
    total = 0
    try:
        for entry in os.scandir(path):
            try:
                if entry.is_file(follow_symlinks=False):
                    total += entry.stat(follow_symlinks=False).st_size
                elif entry.is_dir(follow_symlinks=False):
                    total += _dir_size(Path(entry.path))
            except OSError:
                continue
    except OSError:
        return 0
    return total


def _human(size: int) -> str:
    if size >= 1024 ** 3:
        return f"{size / (1024**3):.1f} GB"
    if size >= 1024 ** 2:
        return f"{size / (1024**2):.1f} MB"
    return f"{size} B"


def _dev_server_pid() -> int | None:
    """从 logs/pids/web_3782.pid 里读记录的 dev server pid,没有则 None。"""
    pid_file = Path("logs") / "pids" / "web_3782.pid"
    try:
        data = __import__("json").loads(pid_file.read_text(encoding="utf-8"))
        pid = int(data.get("pid") or 0)
        return pid if pid > 0 else None
    except (OSError, ValueError, TypeError):
        return None


def _http_get(host: str, port: int, path: str, timeout: int = 5) -> int | None:
    """直接 http.get,绕过系统代理;返回状态码或 None。"""
    try:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        conn.request("GET", path)
        resp = conn.getresponse()
        resp.read()
        return resp.status
    except Exception:  # noqa: BLE001
        return None


def _port_open(port: int, host: str = "127.0.0.1", timeout: int = 2) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _venv_python() -> str:
    for rel in (".venv/Scripts/python.exe", ".venv/bin/python"):
        p = Path(rel)
        if p.exists():
            return str(p.resolve())
    return sys.executable


def _stack_command(action: str) -> list[str]:
    # The shared default is production; cache maintenance explicitly restores dev.
    return [
        _venv_python(), str(STACK_SCRIPT), action,
        "--only", str(DEV_PORT), "--web-mode", "dev",
    ]


def _stop_dev_server() -> bool:
    """停 dev server(优先栈脚本;查无进程时退到 pid 文件)。"""
    result = subprocess.run(_stack_command("stop"), capture_output=True, timeout=60)
    if result.returncode == 0:
        return True
    # 栈脚本不知道进程在跑:用 pid 文件兜底
    pid = _dev_server_pid()
    if pid:
        try:
            os.kill(pid, 9 if os.name == "nt" else 15)
            time.sleep(1)
        except OSError:
            pass
    return not _port_open(DEV_PORT)


def _start_dev_server(timeout_seconds: int = 150) -> bool:
    """后台拉起 dev server,轮询 /chat 直到 200 或超时。"""
    kwargs: dict = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | \
            getattr(subprocess, "DETACHED_PROCESS", 0)
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen(_stack_command("start"), **kwargs)
    except Exception:  # noqa: BLE001
        logger.exception("[dev_cache_cleaner] 启动 dev server 失败")
        return False

    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        host, port, path = DEV_HEALTH_URL
        if _http_get(host, port, path) == 200:
            return True
        time.sleep(3)
    return False


def _remove_next_cache() -> tuple[bool, str]:
    """删 web/.next;返回 (ok, message)。"""
    if not NEXT_CACHE_DIR.exists():
        return True, "skip(目录不存在)"
    try:
        shutil.rmtree(NEXT_CACHE_DIR)
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            return True, "skip(目录不存在)"
        return False, f"删除失败: {exc}"
    return True, "deleted"


def clean_if_needed() -> dict:
    """主入口:超过阈值才清理,清了自动起 dev。

    返回字段:size_before/size_after(deleted_bytes)/action/was_running/restarted/healthy。
    """
    started_at = time.monotonic()
    size_before = _dir_size(NEXT_CACHE_DIR) if NEXT_CACHE_DIR.exists() else 0
    was_running = _port_open(DEV_PORT)

    # 生产模式防御:如果 .next 已经是 build 产物(standalone 存在),说明前端已切到
    # `next start` 模式——.next 不是"会膨胀的编译缓存"而是"要保留的发布产物",
    # 直接跳过清理,避免误杀生产资源。
    is_production_build = bool((NEXT_CACHE_DIR / "standalone" / "server.js").exists())

    if size_before < THRESHOLD_BYTES:
        return {
            "action": "skip",
            "size_before": size_before,
            "size_after": size_before,
            "was_running": was_running,
            "restarted": False,
            "healthy": was_running,
            "elapsed_s": round(time.monotonic() - started_at, 2),
            "is_production_build": is_production_build,
            "message": f"无需清理: web/.next = {_human(size_before)}, 低于阈值 {_human(THRESHOLD_BYTES)}",
        }

    if is_production_build:
        return {
            "action": "skip",
            "size_before": size_before,
            "size_after": size_before,
            "was_running": was_running,
            "restarted": False,
            "healthy": was_running,
            "elapsed_s": round(time.monotonic() - started_at, 2),
            "is_production_build": True,
            "message": (
                f"跳过清理: web/.next = {_human(size_before)}, 但 standalone/server.js 存在,"
                " 是生产 build 产物,不是 dev 膨胀缓存;如真要清请先确认前端已切换到 dev。"
            ),
        }

    if was_running and not _stop_dev_server():
        return {
            "action": "error",
            "size_before": size_before,
            "size_after": size_before,
            "was_running": was_running,
            "restarted": False,
            "healthy": False,
            "elapsed_s": round(time.monotonic() - started_at, 2),
            "message": "停止 dev server 失败,放弃清理(保守起见)",
        }

    ok, detail = _remove_next_cache()
    if not ok:
        # 尝试恢复 dev server(它在跑过)再返回
        restarted = False
        healthy = False
        if was_running:
            restarted = _start_dev_server()
            healthy = restarted
        return {
            "action": "error",
            "size_before": size_before,
            "size_after": _dir_size(NEXT_CACHE_DIR) if NEXT_CACHE_DIR.exists() else 0,
            "was_running": was_running,
            "restarted": restarted,
            "healthy": healthy,
            "elapsed_s": round(time.monotonic() - started_at, 2),
            "message": f"删除 web/.next 失败: {detail}",
        }

    restarted = False
    healthy = False
    if was_running:
        restarted = _start_dev_server()
        healthy = restarted
    else:
        healthy = _http_get(*DEV_HEALTH_URL) == 200

    return {
        "action": "cleaned",
        "size_before": size_before,
        "size_after": 0,
        "was_running": was_running,
        "restarted": restarted,
        "healthy": healthy,
        "elapsed_s": round(time.monotonic() - started_at, 2),
        "message": (
            f"已清理 web/.next {_human(size_before)}; "
            f"dev 由{'运行' if was_running else '未运行'} -> {'已拉起并健康' if healthy else '未起来'}"
        ),
    }


async def clean_if_needed_async() -> dict:
    """异步包装:防止 APScheduler async job 块死事件循环。"""
    return await asyncio.to_thread(clean_if_needed)
