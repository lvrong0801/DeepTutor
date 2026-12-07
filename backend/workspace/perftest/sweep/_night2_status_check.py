#!/usr/bin/env python3
"""查看压测机 night2 + chain 当前状态"""
import sys
import paramiko
sys.path.insert(0, r'D:/A-lvrong/PythonProject/DeepTutor/backend/workspace/perftest')
from creds import SSH_HOST, SSH_USER, SSH_PASS

c = paramiko.SSHClient()
c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
c.connect(SSH_HOST, username=SSH_USER, password=SSH_PASS, timeout=20)

cmd = r"""
echo '===== A. 进程 ====='
sudo pgrep -af night2_runner.py || echo 'NO night2_runner'
sudo pgrep -af chain_runner.py || echo 'NO chain_runner'
echo
echo '===== B. run.log 尾 30 行 ====='
sudo tail -30 /root/perftest/all_v2/night2_20261110/run.log || echo 'NO run.log'
echo
echo '===== C. chain.log ====='
sudo cat /root/perftest/all_v2/night2_20261110/chain.log 2>/dev/null || echo 'NO chain.log'
echo
echo '===== D. chain_done.flag ====='
sudo cat /root/perftest/all_v2/night2_20261110/chain_done.flag 2>/dev/null || echo 'NO_FLAG'
echo
echo '===== E. run.fails.json ====='
sudo cat /root/perftest/all_v2/night2_20261110/run.fails.json 2>/dev/null || echo 'NO_FAILS_YET'
echo
echo '===== F. results 目录统计 ====='
sudo ls /root/perftest/all_v2/results_night2_20261110/ 2>/dev/null
echo --- 各 SID 已完成档数 ---
cd /root/perftest/all_v2/results_night2_20261110/ 2>/dev/null && for d in S-*; do
  n=$(sudo find $d -maxdepth 1 -name 'c*.json' 2>/dev/null | wc -l)
  echo "  $d  : $n 档"
done
"""
si, so, se = c.exec_command(cmd)
print(so.read().decode('utf-8', errors='replace'))
err = se.read().decode('utf-8', errors='replace')
if err.strip():
    print('STDERR:', err[:500])
c.close()
