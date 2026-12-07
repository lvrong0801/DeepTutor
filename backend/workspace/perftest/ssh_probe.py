# -*- coding: utf-8 -*-
"""远端命令探测（在阿里云压测机上执行命令；所有对生产网关的探活/压测都应经由此脚本）

用法: python ssh_probe.py "远端命令"
     （Git Bash 下加 MSYS_NO_PATHCONV=1 防止 /root/... 被改写成 Windows 路径）
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from creds import ssh_client  # noqa: E402


def main():
    cmd = " ".join(sys.argv[1:])
    cli = ssh_client()
    try:
        _, o, e = cli.exec_command(cmd, timeout=300)
        out = o.read().decode("utf-8", "replace")
        err = e.read().decode("utf-8", "replace")
        print(out)
        if err.strip():
            print(err, file=sys.stderr)
    finally:
        cli.close()


if __name__ == "__main__":
    main()
