#!/usr/bin/env python3
"""列出 night2 各 SID 完成档位"""
import sys
import paramiko
sys.path.insert(0, r'D:/A-lvrong/PythonProject/DeepTutor/backend/workspace/perftest')
from creds import SSH_HOST, SSH_USER, SSH_PASS

c = paramiko.SSHClient()
c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
c.connect(SSH_HOST, username=SSH_USER, password=SSH_PASS, timeout=20)

cmd = "sudo bash -c 'cd /root/perftest/all_v2/results_night2_20261110 && ls'"
si, so, se = c.exec_command(cmd)
dirs = [ln.strip() for ln in so.read().decode().splitlines() if ln.strip()]
print(f"共 {len(dirs)} 个目录")
for d in dirs:
    cmd2 = f"sudo bash -c 'ls /root/perftest/all_v2/results_night2_20261110/{d} | grep -E \"^c[0-9]+\\.json$\" | sort -V'"
    si, so, _ = c.exec_command(cmd2)
    files = [ln.strip() for ln in so.read().decode().splitlines() if ln.strip()]
    print(f"  {d:<28} {len(files):>2} 档: {files}")
c.close()
