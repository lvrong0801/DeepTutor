#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""等 c208 走完(1200s) + peak 队列进入 cooldown + 新档c144 起跑时机到了 → kill + restart
重启后进程会重新读 plan(duration=600) + JOBS(从 DS-DS 开始) + 先归档老 mixed 档
"""
from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from creds import ssh_client  # noqa

LOG = "/root/perftest/all_v2/logs_peak/queue_v2.out"
PIDFILE = "/root/perftest/all_v2/logs_peak/queue_v2.pid"


def _r(cli, cmd, t=20):
    s, o, _ = cli.exec_command(cmd, timeout=t)
    return o.read().decode(errors="replace")


def main() -> int:
    # 1. 轮询等待 c208 落盘 + DS-WATER_AGENT 完成日志
    print("[restart_after_c208] wait c208 done + cooldown enter ...")
    cli = ssh_client()
    deadline = time.time() + 360  # 6 min budget
    c208_done = False
    while time.time() < deadline:
        out = _r(cli, f"tail -30 {LOG}")
        # c208 落盘标志: agent_runner 写 agent_c208.json (会有 'wrote .../agent_c208.json' 之类日志)
        # 或 sweep 日志 出现 'AGENT S-DS-WATER_AGENT-PEAK c=208' 随后跟 cooldown
        if ("c=208" in out and "rc=0" in out) or ("cooldown" in out.lower() and "DS-WATER_AGENT" in out):
            c208_done = True
            print(f"[{time.strftime('%T')}] c208 done signal detected")
            break
        time.sleep(15)
    if not c208_done:
        print("[restart_after_c208] WARN: c208 not done signal, force-continue anyway (kill main)")

    # 2. kill 主队列 pid=1005302 + 等子进程清理
    pid_s = _r(cli, f"cat {PIDFILE} 2>/dev/null").strip()
    print(f"[restart_after_c208] old pid: {pid_s}")
    if pid_s.isdigit():
        _r(cli, f"kill -TERM {pid_s} 2>/dev/null; sleep 2; kill -KILL {pid_s} 2>/dev/null")
    # 兜底清 agent_runner/sweep
    _r(cli, "pkill -f 'agent_runner.py.*plans_peak' 2>/dev/null; pkill -f 'sweep_orchestrator.py.*plans_peak' 2>/dev/null; true")
    time.sleep(3)

    # 3. 清 PIDFILE
    _r(cli, f"rm -f {PIDFILE}")

    # 4. 起新进程
    out = _r(cli, "bash /root/perftest/all_v2/bin_peak/start_peak_v2.sh", t=30)
    print("[start_peak_v2.sh]\n" + out)

    # 5. 验证新进程
    new_pid_s = _r(cli, f"cat {PIDFILE} 2>/dev/null").strip()
    print(f"[restart_after_c208] new pid: {new_pid_s}")
    print(_r(cli, f"tail -30 {LOG}"))
    cli.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
