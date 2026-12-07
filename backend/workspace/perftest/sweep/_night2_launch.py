#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""night2 启动器:
1) 推 _night2_runner_template.py 到压测机
2) 跑 smoke (KIMI 1K_1K c=2)
3) smoke OK -> setsid nohup 启动完整队列
"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from creds import SSH_HOST, SSH_USER, SSH_PASS  # noqa: E402

import paramiko  # noqa: E402

LOCAL_RUNNER = os.path.join(HERE, "_night2_runner_template.py")
REMOTE_RUNNER = "/root/perftest/all_v2/night2_20261110/night2_runner.py"
NIGHT2_DIR = "/root/perftest/all_v2/night2_20261110"
RUN_LOG = f"{NIGHT2_DIR}/run.log"
PID_FILE = f"{NIGHT2_DIR}/run.pid"


def ssh_conn():
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    c.connect(SSH_HOST, username=SSH_USER, password=SSH_PASS,
              timeout=20, look_for_keys=False, allow_agent=False)
    return c


def run(c, cmd, timeout=180):
    print(f"$ {cmd[:200]}")
    si, so, se = c.exec_command(cmd, timeout=timeout)
    out = so.read().decode("utf-8", errors="replace")
    err = se.read().decode("utf-8", errors="replace")
    rc = so.channel.recv_exit_status()
    if out.strip():
        print(out.rstrip()[:1200])
    if err.strip():
        print("STDERR:", err.rstrip()[:1200])
    print(f"  rc={rc}")
    return rc, out, err


def main():
    c = ssh_conn()
    try:
        # 推 runner 脚本到 /tmp 再 sudo mv
        sftp = c.open_sftp()
        remote_tmp = "/tmp/night2_runner.py"
        print(f"上传 runner -> {remote_tmp}")
        sftp.put(LOCAL_RUNNER, remote_tmp)
        sftp.close()
        run(c, f"sudo bash -c 'mv {remote_tmp} {REMOTE_RUNNER} && chmod +x {REMOTE_RUNNER} && head -5 {REMOTE_RUNNER}'")

        # smoke: 直接调 tier_runner 跑一个最快档 KIMI 1K_1K c=2(111s + start overhead)
        print("\n===== smoke: KIMI 1K_1K c=2 =====")
        PY = "/root/perftest/server_bundle_scenarios/.venv/bin/python"
        cmd_smoke = (f"sudo bash -c 'cd /root/perftest/all_v2 && "
                     f"timeout 600 {PY} bin/tier_runner.py "
                     f"{NIGHT2_DIR}/plans/KIMI/S-KIMI-GEN_1K_1K_night2.json 2 night2_smoke 2>&1 | tail -40'")
        rc, out, err = run(c, cmd_smoke, timeout=650)
        smoke_ok = '"status": "completed' in out or '"status":"completed' in out
        print(f"\nsmoke {'PASS' if smoke_ok else 'FAIL'}")
        if not smoke_ok:
            print("!!! smoke 失败,不启动完整队列。请人工查看")
            return

        # 启动完整队列
        print("\n===== 启动完整队列(setsid nohup 后台)=====")
        run(c, f"sudo bash -c 'rm -f {RUN_LOG}'")
        PY = "/root/perftest/server_bundle_scenarios/.venv/bin/python"
        cmd_launch = (f"sudo bash -c 'cd /root/perftest/all_v2 && "
                      f"setsid -f nohup {PY} {REMOTE_RUNNER} > {NIGHT2_DIR}/run.out 2>&1 </dev/null &  "
                      f"echo $! > {PID_FILE}; sleep 1; cat {PID_FILE}'")
        run(c, cmd_launch)
        time.sleep(3)
        rc, out, _ = run(c, f"sudo bash -c 'pgrep -af night2_runner.py || echo NO_PROC'")
        print("\n进程扫描:", out)
    finally:
        c.close()


if __name__ == "__main__":
    main()
