#!/usr/bin/env python3
"""把 night2 结果 + log sftp 拉回本地"""
import os
import sys
import paramiko
sys.path.insert(0, r'D:/A-lvrong/PythonProject/DeepTutor/backend/workspace/perftest')
from creds import SSH_HOST, SSH_USER, SSH_PASS

HERE = os.path.dirname(os.path.abspath(__file__))
LOCAL_RESULTS = os.path.join(HERE, "results_night2_20261110")
LOCAL_LOGS = os.path.join(HERE, "_night2_logs_20261110")
REMOTE_RESULTS = "/root/perftest/all_v2/results_night2_20261110"
REMOTE_NIGHT2 = "/root/perftest/all_v2/night2_20261110"

os.makedirs(LOCAL_RESULTS, exist_ok=True)
os.makedirs(LOCAL_LOGS, exist_ok=True)

c = paramiko.SSHClient()
c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
c.connect(SSH_HOST, username=SSH_USER, password=SSH_PASS, timeout=20)

# 1) 先把远端 results 打包
print("远端打包 results...")
cmd = (f"sudo bash -c 'cd {os.path.dirname(REMOTE_RESULTS)} && "
       f"tar -czf /tmp/results_night2_20261110.tar.gz {os.path.basename(REMOTE_RESULTS)} && "
       f"chmod 644 /tmp/results_night2_20261110.tar.gz && ls -la /tmp/results_night2_20261110.tar.gz'")
si, so, se = c.exec_command(cmd)
print(so.read().decode())

# 2) sftp 拉包
print("SFTP 拉 results 包...")
sftp = c.open_sftp()
sftp.get("/tmp/results_night2_20261110.tar.gz",
         os.path.join(HERE, "results_night2_20261110.tar.gz"))
sz = os.path.getsize(os.path.join(HERE, "results_night2_20261110.tar.gz"))
print(f"  local tgz = {sz} B")

# 3) 拉 log/log 文件
print("SFTP 拉 run.log/fails/chain.log/done.flag/summary...")
for fn in ["run.log", "run.fails.json", "chain.log", "chain.out", "chain_done.flag",
           "night2_summary.json", "run.out", "run.pid"]:
    try:
        sftp.get(f"{REMOTE_NIGHT2}/{fn}", os.path.join(LOCAL_LOGS, fn))
        print(f"  OK {fn}")
    except FileNotFoundError:
        print(f"  MISS {fn}")

sftp.close()

# 4) 本地解包
import tarfile
with tarfile.open(os.path.join(HERE, "results_night2_20261110.tar.gz"), "r:gz") as t:
    t.extractall(HERE)
print(f"解包到 {HERE}")
# 包内目录名是 results_night2_20261110,正好
c.close()
print("DONE")
