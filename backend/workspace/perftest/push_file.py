# -*- coding: utf-8 -*-
"""用 base64 通过 exec 通道推文件(生产机 sftp 子系统不可用)
用法: python push_file.py <本地文件> <远端路径>
"""
import base64
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from creds import ssh_client  # noqa: E402


def main():
    local, remote = sys.argv[1], sys.argv[2]
    data = open(local, "rb").read()
    b64 = base64.b64encode(data).decode()
    cli = ssh_client()
    elevated = "--sudo" in sys.argv
    remote_tmp = "/tmp/perftest_push_" + str(os.getpid()) if elevated else remote
    try:
        cmd = f"mkdir -p $(dirname '{remote_tmp}') && : > '{remote_tmp}.b64'"
        _, out, err = cli.exec_command(cmd, timeout=60)
        out.read()
        CHUNK = 12000
        for i in range(0, len(b64), CHUNK):
            seg = b64[i:i + CHUNK]
            _, o, e = cli.exec_command(f"printf '%s' '{seg}' >> '{remote_tmp}.b64'", timeout=60)
            o.read()
            e.read()
        cmd = f"base64 -d '{remote_tmp}.b64' > '{remote_tmp}' && rm -f '{remote_tmp}.b64'"
        if elevated:
            from creds import sudo_exec
            r = sudo_exec(cli, f"mkdir -p $(dirname '{remote}') && base64 -d '{remote_tmp}.b64' > '{remote}' && rm -f '{remote_tmp}.b64' && wc -c '{remote}'", timeout=60)
            print("elevated_exit", r[0].channel.recv_exit_status())
            o, e = r[1], r[2]
        else:
            _, o, e = cli.exec_command(cmd + f" && wc -c '{remote}'", timeout=60)
        print(o.read().decode().strip(), e.read().decode().strip())
    finally:
        cli.close()


if __name__ == "__main__":
    main()
