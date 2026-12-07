#!/usr/bin/env python3
"""拉 night2 的 c*.json 小包并解到 results_night2_20261110/"""
import os
import sys
import tarfile
import paramiko
sys.path.insert(0, r'D:/A-lvrong/PythonProject/DeepTutor/backend/workspace/perftest')
from creds import SSH_HOST, SSH_USER, SSH_PASS

HERE = os.path.dirname(os.path.abspath(__file__))
LOCAL_RESULTS = os.path.join(HERE, "results_night2_20261110")
LOCAL_TGZ = os.path.join(HERE, "night2_cjson_only.tar.gz")
os.makedirs(LOCAL_RESULTS, exist_ok=True)

c = paramiko.SSHClient()
c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
c.connect(SSH_HOST, username=SSH_USER, password=SSH_PASS, timeout=20)
sftp = c.open_sftp()
sftp.get("/tmp/night2_cjson_only.tar.gz", LOCAL_TGZ)
sftp.close()
c.close()
sz = os.path.getsize(LOCAL_TGZ)
print(f"local tgz={sz}B")

# 解到 results_night2_20261110 的上一级(HERE),包内路径是 ./S-XXX/cN.json
with tarfile.open(LOCAL_TGZ, "r:gz") as t:
    for m in t.getmembers():
        # m.name = "./S-XXX/cN.json" → 改成 S-XXX/cN.json,放到 LOCAL_RESULTS 下
        name = m.name.lstrip("./")
        m.name = os.path.join(LOCAL_RESULTS, name)
        t.extract(m, path="/")  # 解到绝对路径
print("解包完成")
import glob
have = glob.glob(os.path.join(LOCAL_RESULTS, "S-*", "c*.json"))
print(f"本地 {LOCAL_RESULTS} 下共有 c*.json {len(have)} 个")
