# -*- coding: utf-8 -*-
"""盯补跑的两个 MIXED 场景：GLM/KIMI 的 mixed.json 都落盘(或进程消失)后自动收口。

只探测、不改动远端。结束条件二选一:
  1. 两个 mixed.json 都存在  -> 收口(exit 0)
  2. mixed_runner 进程没了    -> 看结果文件, 有则收, 无则报(exit 2)
"""
import argparse
import os
import subprocess
import sys
import time

PYEXE = r"D:\A-lvrong\PythonProject\DeepTutor\.venv\Scripts\python.exe"
ROOT = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(ROOT, "logs", f"watch_remix_{time.strftime('%Y%m%d')}.log")
R_RESULTS = "/root/perftest/all_v2/results"
R_LOG = "/root/perftest/all_v2/remix_20261107.out"


def log(msg):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    line = f"[{time.strftime('%F %T')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def ssh(cmd, timeout=60):
    env = dict(os.environ, MSYS_NO_PATHCONV="1")
    r = subprocess.run([PYEXE, os.path.join(ROOT, "ssh_probe.py"), cmd],
                       capture_output=True, text=True, env=env, timeout=timeout)
    return r.stdout or ""


def mixed_done():
    out = ssh(f'for s in S-GLM-MIXED S-KIMI-MIXED; do '
              f'test -f {R_RESULTS}/$s/mixed.json && echo "$s yes" || echo "$s no"; done')
    return {"S-GLM-MIXED": "S-GLM-MIXED yes" in out,
            "S-KIMI-MIXED": "S-KIMI-MIXED yes" in out}


def runner_alive():
    out = ssh("ps -eo cmd | grep mixed_runner | grep -v grep | wc -l")
    try:
        return int(out.strip().splitlines()[-1]) > 0
    except Exception:
        return False


def tail_log():
    return ssh(f"tail -4 {R_LOG}").strip()


def closeout():
    log("触发收口 closeout_all_v2.py --now")
    env = dict(os.environ, MSYS_NO_PATHCONV="1")
    r = subprocess.run([PYEXE, os.path.join(ROOT, "closeout_all_v2.py"), "--now"],
                       capture_output=True, text=True, env=env, timeout=900)
    tail = (r.stdout or "")[-1200:]
    log("收口输出尾:\n" + tail)
    return r.returncode


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=int, default=180)
    ap.add_argument("--max-min", type=int, default=90)
    a = ap.parse_args()
    deadline = time.time() + a.max_min * 60
    log(f"=== WATCH REMIX START interval={a.interval}s max={a.max_min}min ===")
    while time.time() < deadline:
        st = mixed_done()
        alive = runner_alive()
        log(f"GLM={st['S-GLM-MIXED']} KIMI={st['S-KIMI-MIXED']} runner_alive={alive} | {tail_log().splitlines()[-1] if tail_log() else '-'}")
        if all(st.values()):
            log("两个 mixed.json 均已落盘")
            return closeout()
        if not alive:
            log("补跑进程已退出")
            if any(st.values()):
                log("部分落盘，仍执行收口")
                return closeout()
            log("无任何落盘，补跑失败")
            return 2
        time.sleep(a.interval)
    log("超时未结束")
    return 3


if __name__ == "__main__":
    sys.exit(main())
