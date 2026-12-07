#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 bundle_night2.tar.gz 推到压测机,解开,做 smoke,启动队列。

跑批编排:
  1) SFTP 上传 bundle_night2.tar.gz 到 /tmp/(jstoken 用户家目录可写)
  2) sudo bash -c 解开到 /root/perftest/all_v2/night2_20261110/
  3) sudo bash -c 在压测机上写 runner 脚本(读 plan,顺序跑 tiers)
  4) 起一个 smoke(KIMI 1K_1K c=2) 验证 tier_runner 链路通
  5) smoke OK 后启动完整队列(setsid nohup 后台)
"""
import os
import sys
import time
import base64

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from creds import SSH_HOST, SSH_USER, SSH_PASS  # noqa: E402

import paramiko  # noqa: E402

LOCAL_TGZ = os.path.join(HERE, "bundle_night2.tar.gz")
REMOTE_TMP = "/tmp/bundle_night2.tar.gz"
REMOTE_DIR = "/root/perftest/all_v2/night2_20261110"
RESULT_DIR = "/root/perftest/all_v2/results_night2_20261110"


def ssh_conn():
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    c.connect(SSH_HOST, username=SSH_USER, password=SSH_PASS,
              timeout=20, banner_timeout=20, auth_timeout=20, look_for_keys=False, allow_agent=False)
    return c


def run(c, cmd, timeout=120, get_pty=False):
    print(f"$ {cmd[:160]}")
    si, so, se = c.exec_command(cmd, timeout=timeout, get_pty=get_pty)
    out = so.read().decode("utf-8", errors="replace")
    err = se.read().decode("utf-8", errors="replace")
    rc = so.channel.recv_exit_status()
    if out.strip():
        print(out.rstrip()[:1500])
    if err.strip():
        print("STDERR:", err.rstrip()[:1500])
    print(f"  rc={rc}")
    return rc, out, err


def main():
    print(f"本地包:{LOCAL_TGZ}  大小={os.path.getsize(LOCAL_TGZ)}B")
    c = ssh_conn()
    try:
        # 1) SFTP 上传
        sftp = c.open_sftp()
        print(f"上传 -> {REMOTE_TMP}")
        sftp.put(LOCAL_TGZ, REMOTE_TMP)
        sftp.close()

        # 2) 解开
        run(c, f"sudo bash -c 'mkdir -p {REMOTE_DIR} {RESULT_DIR} && cd {REMOTE_DIR} && tar -xzf {REMOTE_TMP} && ls plans'")

        # 3) 查看远程是否有 tier_runner / run_queue 工具
        run(c, "sudo bash -c 'ls /root/perftest/all_v2/ | head -30'")
        run(c, "sudo bash -c 'find /root/perftest/all_v2/ -maxdepth 3 -name \"tier_runner.py\" 2>/dev/null'")
        run(c, "sudo bash -c 'find /root/perftest/all_v2/ -maxdepth 3 -name \"run_queue*.py\" 2>/dev/null'")
    finally:
        c.close()


if __name__ == "__main__":
    main()
