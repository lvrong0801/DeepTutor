# -*- coding: utf-8 -*-
import os
import subprocess
import sys
import time

PYEXE = r"D:\A-lvrong\PythonProject\DeepTutor\.venv\Scripts\python.exe"
ROOT = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(ROOT, "logs", f"watch_k128split_{time.strftime('%Y%m%d')}.log")


def log(m):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    line = f"[{time.strftime('%F %T')}] {m}"
    print(line, flush=True)
    open(LOG, "a", encoding="utf-8").write(line + "\n")


def ssh(cmd, timeout=60):
    env = dict(os.environ, MSYS_NO_PATHCONV="1")
    r = subprocess.run([PYEXE, os.path.join(ROOT, "ssh_probe.py"), cmd],
                       capture_output=True, text=True, env=env, timeout=timeout)
    return r.stdout or ""


def main():
    interval, max_min = 90, 30
    deadline = time.time() + max_min * 60
    log("=== WATCH K128-SPLIT START ===")
    while time.time() < deadline:
        a = int(ssh("ps -eo cmd | grep sweep_orchestrator | grep S-KIMI-GEN_128K | grep -v grep | wc -l"
                    ).strip().splitlines()[-1] or 0) > 0
        tail = ssh("tail -4 /root/perftest/all_v2/splitkey_128k.out").strip()
        log(f"alive={a} | {tail.splitlines()[-1] if tail else '-'}")
        if not a:
            log("sweep 退")
            env = dict(os.environ, MSYS_NO_PATHCONV="1")
            r = subprocess.run([PYEXE, os.path.join(ROOT, "closeout_all_v2.py"), "--now"],
                               capture_output=True, text=True, env=env, timeout=900)
            log("收口尾:\n" + (r.stdout or "")[-1000:])
            return r.returncode
        time.sleep(interval)
    log("超时")
    return 3


if __name__ == "__main__":
    sys.exit(main())
