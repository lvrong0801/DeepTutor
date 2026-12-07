"""看 DS 128K c8 补跑进度"""
import sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))
from creds import ssh_client

CMD = r'''
echo "=== pid 1020364 状态 ==="
ps -p 1020364 2>/dev/null
echo ""
echo "=== _c8_status.txt ==="
cat /root/perftest/all_v2/results_all_v2_20261107/S-DS-GEN_128K_1K/_c8_status.txt 2>/dev/null
echo ""
echo "=== c8 log 末尾 ==="
tail -30 /root/perftest/all_v2/results_all_v2_20261107/S-DS-GEN_128K_1K/logs/c8_rerun_20261109_095039.log 2>/dev/null
echo ""
echo "=== c8.json 落盘否 ==="
ls -la /root/perftest/all_v2/results_all_v2_20261107/S-DS-GEN_128K_1K/c8.json 2>/dev/null
'''
cli = ssh_client()
stdin, stdout, stderr = cli.exec_command(CMD, timeout=15)
print(stdout.read().decode("utf-8", errors="replace"))
err = stderr.read().decode("utf-8", errors="replace")
if err.strip():
    print("[stderr]", err, file=sys.stderr)
cli.close()
