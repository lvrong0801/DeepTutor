#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""高并发补测看门狗:只看 PID + 日志心跳 + 当前档位, 不凭运行时长判失效"""
from __future__ import annotations

import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))  # perftest/
from creds import ssh_client  # noqa: E402

LOG = "/root/perftest/all_v2/logs_peak/queue.out"
PIDFILE = "/root/perftest/all_v2/logs_peak/queue.pid"
RESULTS = "/root/perftest/all_v2/results_ds_glm_peak"


def main() -> int:
    cli = ssh_client()

    # 1. PID 活性 (main / kimi / water_v2)
    def pid_alive(pf):
        stdin, stdout, _ = cli.exec_command(f"cat {pf} 2>/dev/null || echo ''")
        p = stdout.read().decode().strip()
        if not p.isdigit():
            return None, False
        stdin, stdout, _ = cli.exec_command(f"kill -0 {p} 2>/dev/null && echo ALIVE || echo DEAD")
        return int(p), stdout.read().decode().strip() == "ALIVE"

    # v1 主+KIMI 已死(磁盘满),v2 断点续跑 pid=queue_v2.pid
    pid, alive = pid_alive("/root/perftest/all_v2/logs_peak/queue_v2.pid")
    kimi_pid, kimi_alive = pid_alive("/root/perftest/all_v2/logs_peak/queue_kimi.pid")
    v2_pid, v2_alive = pid_alive("/root/perftest/all_v2/logs_peak/queue_water_v2.pid")

    # 2. 日志心跳
    stdin, stdout, _ = cli.exec_command(f"stat -c %Y {LOG} 2>/dev/null || echo 0")
    mtime = int(stdout.read().decode().strip() or 0)
    stdin, stdout, _ = cli.exec_command("date +%s")
    now = int(stdout.read().decode().strip())
    heartbeat_s = now - mtime if mtime else -1

    # 3. 当前档位
    stdin, stdout, _ = cli.exec_command(f"tail -200 {LOG} | grep -E '^\\[.*START step c=|^\\[.*AGENT.*attempt=' | tail -3")
    last_steps = stdout.read().decode().strip().splitlines()

    # 4. 完成标志（v1 主队列 / v2 断点续跑 / v1 独立 KIMI / WATER_V2）
    stdin, stdout, _ = cli.exec_command(
        f"tail -80 {LOG} | grep -E 'PEAK-FINDER QUEUE DONE|PEAK-FINDER QUEUE v2 DONE|KIMI PEAK-FINDER QUEUE DONE|WATER_V2 QUEUE DONE' | tail -5 || echo NO_DONE")
    done_marker = stdout.read().decode().strip()

    # 4b. 磁盘水位
    stdin, stdout, _ = cli.exec_command(
        "df -BG --output=avail /root | tail -1 | tr -d 'G '")
    disk_free_gb = stdout.read().decode().strip()

    # 5. 已落盘档位计数
    stdin, stdout, _ = cli.exec_command(
        f"find {RESULTS} -maxdepth 2 -name 'c*.json' -o -name 'agent_c*.json' 2>/dev/null | wc -l")
    n_done = int(stdout.read().decode().strip() or 0)
    stdin, stdout, _ = cli.exec_command(
        f"find /root/perftest/all_v2/results_water_v2 -maxdepth 2 -name 'c*.json' -o -name 'agent_c*.json' 2>/dev/null | wc -l")
    n_v2 = int(stdout.read().decode().strip() or 0)

    print(f"v2_pid(断点续跑)={pid} alive={alive}")
    print(f"kimi_pid(独立 KIMI 队列)={kimi_pid} alive={kimi_alive}")
    print(f"water_v2_pid={v2_pid} alive={v2_alive}")
    print(f"disk_free_gb={disk_free_gb}")
    print(f"heartbeat_seconds_ago={heartbeat_s}")
    print(f"peak_tiers_done_on_disk={n_done} / 21")
    print(f"water_v2_tiers_done_on_disk={n_v2} / 24")
    print(f"done_marker_lines:")
    for line in done_marker.splitlines():
        print(f"  {line}")
    print("recent_steps:")
    for line in last_steps[-3:]:
        print(f"  {line}")
    cli.close()

    main_done = ("PEAK-FINDER QUEUE DONE" in done_marker) or ("PEAK-FINDER QUEUE v2 DONE" in done_marker)
    kimi_done = "KIMI PEAK-FINDER QUEUE DONE" in done_marker  # 历史/独立 KIMI 队列
    v2_done = "WATER_V2 QUEUE DONE" in done_marker

    # v2 队列已含 KIMI 在 JOBS 里,只需要 v2 完即 peak 完
    if not alive and not main_done:
        print("STATUS: MAIN_DEAD_NO_DONE_MARKER", flush=True)
        return 1
    if heartbeat_s > 120 and alive:
        print(f"STATUS: MAIN_STALE (heartbeat {heartbeat_s}s ago, > 120s)", flush=True)
        return 1
    try:
        df = int(disk_free_gb)
        if df < 8 and alive:
            print(f"STATUS: DISK_LOW (free={df}G < 8G)", flush=True)
            return 1
    except ValueError:
        pass
    if main_done and v2_done:
        print("STATUS: ALL_COMPLETED", flush=True)
        return 0
    if main_done and v2_alive:
        print("STATUS: RUNNING_WATER_V2", flush=True)
        return 0
    if main_done and not v2_alive:
        # peak 全完(包括 KIMI,因为 v2 JOBS 含 KIMI),water_v2 还没起 → 触发 peak→v2 收口
        print("STATUS: PEAK_DONE_NEED_V2_KICK", flush=True)
        return 2
    print("STATUS: RUNNING", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
