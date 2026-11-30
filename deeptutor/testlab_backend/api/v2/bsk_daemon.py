"""BrowserSkill daemon 控制路由

为何独立成 API：WorkBuddy 沙箱的 Job Object 不允许 breakaway，因而后台起的
bsk daemon 在沙箱里约 10–12 分钟必被 reaper 收割。`/start` 走 scripts/bsk_daemon.py，
其内部用 CREATE_BREAKAWAY_FROM_JOB + DETACHED_PROCESS 起独立 Windows 进程——
但**调用本端点的人必须不在受限 Job 里**（如手起后端的 Terminal、将来
testlab 前端按钮直连本机后端），若还在沙箱/容器里则返回 rc=3 + 引导文案。

后续前端按钮约定：
    POST /api/v2/bsk-daemon/start   启动
    POST /api/v2/bsk-daemon/stop    停止
    POST /api/v2/bsk-daemon/restart 重启
    GET  /api/v2/bsk-daemon/status  状态（含扩展连接数）

启动/停止/重启的 stdout 一并回吐，便于前端 inline 展示错误指引。
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from deeptutor.testlab_backend.api.deps import CurrentUserIdDep

router = APIRouter()

# 脚本与项目根的相对路径：scripts/bsk_daemon.py
_REPO_ROOT = Path(__file__).resolve().parents[4]
_DAEMON_SCRIPT = _REPO_ROOT / "scripts" / "bsk_daemon.py"

# 给子命令的 timeout（秒）。
# start 等待 daemon ready 上限 30s(spawn 失败/lock 冲突时还要轮询回退),所以这套上限
# 给 45s 留 buffer。stop/status 本身很快。
_CMD_TIMEOUT = 45


class DaemonActionResult(BaseModel):
    action: str = Field(description="start / stop / restart")
    returncode: int
    ok: bool
    stdout: str = ""
    stderr: str = ""


class DaemonBrowserStatus(BaseModel):
    instance_id: str
    browser_name: str = ""
    browser_version: str = ""
    extension_version: str = ""
    unresponsive: bool = True
    version_skew: bool = False


class DaemonStatusResult(BaseModel):
    alive: bool = Field(description="BrowserSkill daemon 是否已运行")
    ready: bool = Field(description="daemon 可用且至少一个 Chrome 扩展可操作")
    returncode: int
    stdout: str = ""
    stderr: str = ""
    message: str = ""
    status_error: str = Field(default="", description="状态读取失败，不能据此推断扩展未连接")
    browsers: list[DaemonBrowserStatus] = Field(default_factory=list)


def _status_payload(out: subprocess.CompletedProcess) -> dict:
    """The JSON status flag has no human prefix; accept the legacy last line too."""
    lines = [line.strip() for line in (out.stdout or "").splitlines() if line.strip()]
    for raw in [*reversed(lines), out.stdout or ""]:
        try:
            payload = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(payload, dict):
            return payload
    return {}


def _inherited_ipc_denied(out: subprocess.CompletedProcess, payload: dict) -> bool:
    error = payload.get("status_error")
    diagnostic = "\n".join([
        out.stdout or "", out.stderr or "",
        str(error.get("message") or "") if isinstance(error, dict) else "",
    ]).lower()
    permission = any(text in diagnostic for text in ("access denied", "os error 5", "拒绝访问"))
    return out.returncode != 0 and permission and ("named pipe" in diagnostic or "ipc" in diagnostic)


# ShellExecuteExW cannot bypass BrowserSkill's private named-pipe ACL.
# Keep the real IPC error visible instead of relaying arbitrary desktop commands.

async def read_browserskill_status() -> DaemonStatusResult:
    """读取 BrowserSkill 结构化状态，只承接本任务可见探索的最低前置能力。

    52800 监听不能证明 Chrome 扩展可用。状态查询禁止自动拉起 daemon，
    也绝不为了恢复连接重启用户正在使用的 Chrome 或 BrowserSkill。
    """
    pid = _daemon_listening()
    if pid is None:
        return DaemonStatusResult(
            alive=False, ready=False, returncode=1,
            stdout="daemon: DOWN (52800 not listening)",
            message="BrowserSkill 未运行，请先启动并连接 Chrome 扩展",
        )
    out = await asyncio.to_thread(_run_daemon_script, "status", ["--json"])
    payload = _status_payload(out)
    # A private named-pipe permission error is an infrastructure result, not
    # proof that the daemon or extension is absent. Do not bypass its ACL.
    status_error = payload.get("status_error")
    error_text = ""
    if isinstance(status_error, dict):
        error_text = str(status_error.get("message") or "BrowserSkill 状态读取失败")
    elif out.returncode != 0:
        error_text = (out.stderr or "").strip() or "BrowserSkill 状态读取失败，未获得有效 JSON"
    browsers = []
    for item in payload.get("browsers") or []:
        if not isinstance(item, dict) or not item.get("instance_id"):
            continue
        browsers.append(DaemonBrowserStatus(
            instance_id=str(item["instance_id"]),
            browser_name=str(item.get("browser_name") or ""),
            browser_version=str(item.get("browser_version") or ""),
            extension_version=str(item.get("extension_version") or ""),
            unresponsive=bool(item.get("unresponsive", True)),
            version_skew=bool(item.get("version_skew", False)),
        ))
    usable = next((browser for browser in browsers if not browser.unresponsive), None)
    ready = out.returncode == 0 and usable is not None
    if ready and usable.version_skew:
        message = "Chrome 扩展已连接，版本存在偏差，仍需受控页面验证"
    elif ready:
        message = "BrowserSkill daemon 与 Chrome 扩展已就绪"
    elif error_text:
        # Never turn an unreadable status into the actionable but incorrect
        # claim that the user's extension is disconnected.
        message = f"BrowserSkill 已运行，但状态读取失败：{error_text}。请重试状态查询；不会自动停止或重启浏览器服务"
    elif not browsers:
        message = "BrowserSkill 已运行，但 Chrome 扩展未连接。请连接 Chrome 扩展后重试状态查询"
    else:
        message = "Chrome 扩展已连接但当前失去响应，请检查扩展后重试状态查询"
    return DaemonStatusResult(
        alive=True, ready=ready, returncode=out.returncode,
        stdout=f"daemon: UP pid={pid} (52800 listen)\n" + (out.stdout or ""),
        stderr=out.stderr or "", message=message, status_error=error_text, browsers=browsers,
    )


async def require_browserskill_ready(wait_timeout: float = 0.0) -> DaemonStatusResult:
    """Bound read of a just-launched extension; never starts a daemon or browser."""
    deadline = asyncio.get_running_loop().time() + max(0.0, wait_timeout)
    while True:
        status = await read_browserskill_status()
        if status.ready:
            return status
        if asyncio.get_running_loop().time() >= deadline:
            raise HTTPException(503, status.message)
        await asyncio.sleep(0.5)


def _run_daemon_script(action: str, extra: list[str] | None = None) -> subprocess.CompletedProcess:
    if not _DAEMON_SCRIPT.exists():
        raise HTTPException(500, f"找不到脚本: {_DAEMON_SCRIPT}")
    cmd = [sys.executable, str(_DAEMON_SCRIPT), action]
    if extra:
        cmd.extend(extra)
    try:
        # text=True + encoding="utf-8" + errors="replace" 避免子进程打印 GBK
        # (如 taskkill 的中文输出) 时 decoding 爆掉。
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_CMD_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise HTTPException(504, f"{action} 超过 {_CMD_TIMEOUT}s 未返回")


def _daemon_listening() -> int | None:
    """通过本机 52800 listening socket автомат化判定 daemon 是否活着，
    比 `bsk status --json` 可靠（后者走 named-pipe IPC，跨 Job Object 偶发不通）。
    返回 Listening 进程 pid 或 None。"""
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "$c = Get-NetTCPConnection -LocalPort 52800 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1; if ($c) { $c.OwningProcess }"],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    s = (out.stdout or "").strip()
    try:
        return int(s) if s else None
    except ValueError:
        return None


@router.post("/start", response_model=DaemonActionResult)
async def start_daemon(_: CurrentUserIdDep):
    """start：在调用者（必须是非 WorkBuddy 的进程树）里 detached 启动 bsk daemon。

    若后端本身跑在 WorkBuddy 沙箱里，会返回 rc=3 + 引导文案，此时前端应提示
    用户改用桌面 start-bsk-daemon.bat 或独立 PowerShell 跑 `python scripts/bsk_daemon.py start`。
    """
    out = _run_daemon_script("start")
    return DaemonActionResult(
        action="start",
        returncode=out.returncode,
        ok=out.returncode == 0,
        stdout=out.stdout,
        stderr=out.stderr,
    )


@router.post("/stop", response_model=DaemonActionResult)
async def stop_daemon(_: CurrentUserIdDep):
    """stop：taskkill /T /F 终止 daemon 进程树；正常返回 rc=0。"""
    out = _run_daemon_script("stop")
    return DaemonActionResult(
        action="stop",
        returncode=out.returncode,
        ok=out.returncode == 0,
        stdout=out.stdout,
        stderr=out.stderr,
    )


@router.post("/restart", response_model=DaemonActionResult)
async def restart_daemon(_: CurrentUserIdDep):
    """restart：先 stop 再 start。"""
    out = _run_daemon_script("restart")
    return DaemonActionResult(
        action="restart",
        returncode=out.returncode,
        ok=out.returncode == 0,
        stdout=out.stdout,
        stderr=out.stderr,
    )


@router.get("/status", response_model=DaemonStatusResult)
async def daemon_status(_: CurrentUserIdDep):
    """端口仅代表 daemon 存活；可见探索必须同时有可操作的 Chrome 扩展。"""
    return await read_browserskill_status()
