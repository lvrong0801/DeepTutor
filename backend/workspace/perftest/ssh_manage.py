# -*- coding: utf-8 -*-
"""通过 paramiko 管理远端压测服务器: 连通性检查 / 上传包 / 执行命令."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from creds import SSH_HOST, SSH_USER, SSH_PASS, ssh_client  # noqa: E402

HOST = SSH_HOST
USER = SSH_USER
PASS = SSH_PASS
REMOTE_DIR = "/root/perftest"
BUNDLE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "perftest_server_bundle.tar.gz")


def connect():
    return ssh_client()


def run(cli, cmd, timeout=600):
    _, out, err = cli.exec_command(cmd, timeout=timeout)
    o = out.read().decode("utf-8", "replace")
    e = err.read().decode("utf-8", "replace")
    code = out.channel.recv_exit_status()
    return code, o, e


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else "probe"
    cli = connect()
    try:
        if action == "probe":
            for cmd in [
                "uname -a",
                "lsb_release -a 2>/dev/null || cat /etc/os-release | head -3",
                "python3 --version 2>&1; python3 -m venv --help >/dev/null 2>&1 && echo venv-ok || echo venv-missing",
                "df -h /root | tail -1",
                "free -h | head -2",
                "nproc",
                "ulimit -n",
            ]:
                code, o, e = run(cli, cmd)
                print(f"$ {cmd}\n{o}{('ERR: ' + e) if e.strip() else ''}")
        elif action == "upload":
            sftp = cli.open_sftp()
            try:
                sftp.mkdir(REMOTE_DIR)
            except IOError:
                pass  # already exists
            sftp.put(BUNDLE, f"{REMOTE_DIR}/perftest_server_bundle.tar.gz")
            sftp.close()
            code, o, e = run(cli, f"cd {REMOTE_DIR} && tar -xzf perftest_server_bundle.tar.gz && ls server_bundle_scenarios | head -8 && find server_bundle_scenarios -name perf_test.py | wc -l")
            print(o, e)
        elif action == "upload_file":
            local_p, remote_p = sys.argv[2], sys.argv[3]
            sftp = cli.open_sftp()
            sftp.put(local_p, remote_p)
            sftp.close()
            print("uploaded", remote_p)
        elif action == "download_file":
            remote_p, local_p = sys.argv[2], sys.argv[3]
            sftp = cli.open_sftp()
            sftp.get(remote_p, local_p)
            sftp.close()
            print("downloaded", local_p)
        elif action == "exec":
            cmd = sys.argv[2]
            timeout = int(sys.argv[3]) if len(sys.argv) > 3 else 600
            code, o, e = run(cli, cmd, timeout)
            print(o)
            if e.strip():
                print("STDERR:", e[-3000:])
            print(f"[exit={code}]")
        else:
            print("unknown action")
    finally:
        cli.close()


if __name__ == "__main__":
    main()
