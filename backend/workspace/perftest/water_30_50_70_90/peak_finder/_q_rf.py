"""远端看 tier_runner 里 requests_for 怎么给 128K 算 number"""
import sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))
from creds import ssh_client

CMD = r'''
echo "=== tier_runner.py 第 100-160 行 (number 计算逻辑) ==="
sed -n '100,165p' /root/perftest/all_v2/bin/tier_runner.py
'''
cli = ssh_client()
stdin, stdout, stderr = cli.exec_command(CMD, timeout=20)
print(stdout.read().decode("utf-8", errors="replace"))
err = stderr.read().decode("utf-8", errors="replace")
if err.strip():
    print("[stderr]", err, file=sys.stderr)
cli.close()
