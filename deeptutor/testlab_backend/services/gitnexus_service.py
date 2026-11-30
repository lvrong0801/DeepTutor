"""gitnexus 全栈分析本地服务托管

全栈分析页(public/gitnexus-web)依赖本机 http://localhost:4747 的 `gitnexus serve`
(健康探测 GET /api/repos)。ensure 语义:未安装则 `npm i -g gitnexus` 永久全局安装(仅首次),
随后以分离后台进程启动 `gitnexus serve` 并健康轮询;重复调用幂等。进程脱离 8002 父子树,
8002 重启不影响;机器重启后下一次 ensure 会重新拉起(已安装则秒级就绪)。
注意:探测必须用 localhost 而非 127.0.0.1——在部分 Windows 机器上 node 按 getaddrinfo
首条目把服务绑到 ::1(IPv6),写死 127.0.0.1 会误判为未启动。
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from pathlib import Path

import httpx

GITNEXUS_BASE = "http://localhost:4747"
HEALTH_URL = GITNEXUS_BASE + "/api/repos"
INSTALL_TIMEOUT_S = 1800
START_TIMEOUT_S = 90

# missing/stopped → installing → starting → running | error
_state: str = "stopped"
_detail: str = ""
_task: "asyncio.Task[None] | None" = None


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _log_path() -> Path:
    root = _repo_root() / "backend" / "workspace" / "logs"
    root.mkdir(parents=True, exist_ok=True)
    return root / "gitnexus-serve.log"


def _log_tail(n: int = 1200) -> str:
    p = _log_path()
    if not p.exists():
        return ""
    return p.read_text(encoding="utf-8", errors="replace")[-n:].strip()


# 探活策略(2026-11-15):
# - trust_env=False:不读 HTTP_PROXY/HTTPS_PROXY/ALL_PROXY,绕开沙箱/公司代理劫持
# - 多 host 兜底:node 仅监听 [::1] 是常见情形(尤其 Windows),单 host 探测可能假死
#   所以 localhost / [::1] / 127.0.0.1 三选一命中即视为 running
_PROBE_HOSTS = ("localhost", "[::1]", "127.0.0.1")


async def _probe() -> bool:
    for host in _PROBE_HOSTS:
        url = f"http://{host}:4747/api/repos"
        try:
            async with httpx.AsyncClient(timeout=2.0, trust_env=False) as client:
                if (await client.get(url)).status_code == 200:
                    return True
        except Exception:
            continue
    return False


def _find_npm() -> "str | None":
    return shutil.which("npm") or shutil.which("npm.cmd")


def _find_gitnexus() -> "str | None":
    hit = shutil.which("gitnexus")
    if hit:
        return hit
    candidates = [Path(r"D:\npm-global")]
    appdata = os.environ.get("APPDATA")
    if appdata:
        candidates.append(Path(appdata) / "npm")
    for base in candidates:
        for name in ("gitnexus.cmd", "gitnexus"):
            p = base / name
            if p.exists():
                return str(p)
    return None


async def _install(log_fh) -> "tuple[bool, str]":
    npm = _find_npm()
    if not npm:
        return False, "未找到 npm,请先安装 Node.js 18+"
    proc = await asyncio.create_subprocess_exec(
        "cmd.exe", "/d", "/c", npm, "install", "-g", "gitnexus",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=INSTALL_TIMEOUT_S)
    except asyncio.TimeoutError:
        proc.kill()
        return False, f"npm install -g gitnexus 超过 {INSTALL_TIMEOUT_S}s 超时,请重试(npm 缓存已部分就绪)"
    text = out.decode("utf-8", errors="replace") if out else ""
    log_fh.write(f"$ npm install -g gitnexus\n{text}\n")
    log_fh.flush()
    if proc.returncode != 0:
        return False, f"npm install -g gitnexus 失败(code={proc.returncode}),详见 gitnexus-serve.log"
    return True, ""


def _spawn(log_fh) -> None:
    cmd = _find_gitnexus()
    if not cmd:
        raise RuntimeError("gitnexus 命令不存在(全局安装后仍未找到)")
    # cwd 策略(2026-11-15):gitnexus 接受相对路径后(右上 patch),相对路径会按进程 cwd
    # 解析。默认让 cwd = DeepTutor 仓库根的父目录(=用户"代码根"比如 D:/A-lvrong/PythonProject),
    # 用户输入 `ai-automatic-test-platform` 就能命中 `D:/A-lvrong/PythonProject/ai-automatic-test-platform`。
    # 想换根目录,在启动 :8200 前 set GITNEXUS_REPO_BASE=D:/some/other/root。
    base = os.environ.get("GITNEXUS_REPO_BASE")
    cwd = Path(base).resolve() if base else _repo_root().parent
    if not cwd.exists():
        log_fh.write(f"[gitnexus] warn: cwd={cwd} 不存在,回退到 repo_root\n")
        cwd = _repo_root()
    if os.name == "nt":
        subprocess.Popen(
            ["cmd.exe", "/d", "/c", cmd, "serve"],
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            cwd=str(cwd),
            creationflags=(
                subprocess.CREATE_NO_WINDOW
                | subprocess.DETACHED_PROCESS
                | subprocess.CREATE_NEW_PROCESS_GROUP
            ),
        )
    else:
        subprocess.Popen(
            [cmd, "serve"],
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            cwd=str(cwd),
            start_new_session=True,
        )


async def _ensure() -> None:
    global _state, _detail
    log_fh = _log_path().open("a", encoding="utf-8", errors="replace")
    try:
        if not _find_gitnexus():
            _state = "installing"
            _detail = "首次全局安装 gitnexus(npm install -g)..."
            ok, err = await _install(log_fh)
            if not ok:
                _state = "error"
                _detail = err
                return
        _state = "starting"
        _detail = "正在启动 gitnexus serve ..."
        _spawn(log_fh)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + START_TIMEOUT_S
        while loop.time() < deadline:
            if await _probe():
                _state = "running"
                _detail = ""
                return
            await asyncio.sleep(1.5)
        _state = "error"
        _detail = f"启动超过 {START_TIMEOUT_S}s;日志尾部: {_log_tail(800) or '(空)'}"
    except Exception as exc:  # noqa: BLE001
        _state = "error"
        _detail = str(exc)
    finally:
        log_fh.close()


def current_status() -> dict:
    return {"state": _state, "url": GITNEXUS_BASE, "detail": _detail}


async def get_status() -> dict:
    global _state, _detail
    if _state not in ("installing", "starting") and await _probe():
        _state = "running"
        _detail = ""
    return current_status()


async def ensure() -> dict:
    """幂等:已运行/进行中直接返回当前状态,否则启动 ensure 任务。"""
    global _task, _state, _detail
    if await _probe():
        _state = "running"
        _detail = ""
        return current_status()
    if _task is not None and not _task.done():
        return current_status()
    if _state == "error":
        _state = "stopped"
        _detail = ""
    _task = asyncio.create_task(_ensure())
    return current_status()
