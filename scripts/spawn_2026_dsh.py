"""spawn_2026_dsh.py — 使用分离进程协议启动统一 DSH 图注册表。

为何不需要 :8200 spawn:8200 不能(也不该)起 :2026. WorkBuddy sandbox 直接 Start-Process
的 stdout Redirect 有 bug 会静默吞错. 用 subprocess + DETACHED flags 最稳.

用法(在 sandbox 里跑也行,会脱离 Job):
    python scripts/spawn_2026_dsh.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PYTHON_EXE = REPO_ROOT / ".venv" / "Scripts" / "python.exe"
SCRIPT = REPO_ROOT / "scripts" / "start_langgraph_2026.py"
LOG_DIR = REPO_ROOT / "data" / "svc_tmp"
LOG_DIR.mkdir(parents=True, exist_ok=True)
STDOUT = LOG_DIR / "langgraph_2026_dsh_stdout.log"
STDERR = LOG_DIR / "langgraph_2026_dsh_stderr.log"

CREATE_NEW_PROCESS_GROUP = 0x00000200
DETACHED_PROCESS = 0x00000008
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
CREATE_NO_WINDOW = 0x08000000
DETACHED_FLAGS = (
    CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS | CREATE_BREAKAWAY_FROM_JOB | CREATE_NO_WINDOW
)


def main() -> int:
    env = os.environ.copy()
    # 清代理 (dsh 后端要走 LLM 网关直连)
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        env.pop(k, None)
    # The graph modules expose only DSH factories, including scheduler, infra,
    # testcase and chat; no partial runtime switch list is maintained here.
    env["TMPDIR"] = str(LOG_DIR)
    env["TMP"] = str(LOG_DIR)
    env["TEMP"] = str(LOG_DIR)

    out_fh = STDOUT.open("ab", buffering=0)
    err_fh = STDERR.open("ab", buffering=0)
    print(f"stdout -> {STDOUT}")
    print(f"stderr -> {STDERR}")

    proc = subprocess.Popen(
        [str(PYTHON_EXE), str(SCRIPT)],
        stdin=subprocess.DEVNULL,
        stdout=out_fh,
        stderr=err_fh,
        env=env,
        cwd=str(REPO_ROOT),
        creationflags=DETACHED_FLAGS,
        close_fds=True,
    )
    print(f"spawned pid={proc.pid}")

    # 等监听 listen, 30s 上限
    import urllib.request
    deadline = time.time() + 30
    while time.time() < deadline:
        time.sleep(1.5)
        try:
            with urllib.request.urlopen("http://127.0.0.1:2026/ok", timeout=2) as resp:
                if resp.status == 200:
                    print(f"✅ :2026 ready pid={proc.pid}")
                    return 0
        except Exception:
            pass
        if proc.poll() is not None:
            print(f"❌ :2026 exited early rc={proc.returncode}, check log")
            return 4

    print("⏳ timed out 30s")
    return 5


if __name__ == "__main__":
    sys.exit(main())
