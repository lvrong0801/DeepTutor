# -*- coding: utf-8 -*-
"""盯 128K 加压收尾: KIMI c=32 落盘且 sweep_orchestrator 全退后收口。"""
import os
import subprocess
import sys
import time

PYEXE = r"D:\A-lvrong\PythonProject\DeepTutor\.venv\Scripts\python.exe"
ROOT = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(ROOT, "logs", f"watch_128k_{time.strftime('%Y%m%d')}.log")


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


def alive():
    try:
        return int(ssh("ps -eo cmd | grep sweep_orchestrator | grep 128K | grep -v grep | wc -l").strip().splitlines()[-1]) > 0
    except Exception:
        return False


def closeout():
    log("触发收口")
    env = dict(os.environ, MSYS_NO_PATHCONV="1")
    r = subprocess.run([PYEXE, os.path.join(ROOT, "closeout_all_v2.py"), "--now"],
                       capture_output=True, text=True, env=env, timeout=900)
    log("收口尾:\n" + (r.stdout or "")[-1200:])
    return r.returncode


def main():
    interval, max_min = 120, 60
    deadline = time.time() + max_min * 60
    log("=== WATCH 128K START ===")
    while time.time() < deadline:
        a = alive()
        tail = ssh("tail -3 /root/perftest/all_v2/extend128k_20261107.out.kimi").strip()
        log(f"alive={a} | kimi tail: {tail.splitlines()[-1] if tail else '-'}")
        if not a:
            log("sweep 全退")
            return closeout()
        time.sleep(interval)
    log("超时")
    return 3


if __name__ == "__main__":
    sys.exit(main())
