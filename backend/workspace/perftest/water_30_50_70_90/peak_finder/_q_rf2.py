"""看 io_profiles.requests_for 给 128K 输入时每个并发档的 number"""
import sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))
from creds import ssh_client

CMD = r'''
echo "=== io_profiles.requests_for 实现 ==="
grep -nA 30 "def requests_for" /root/perftest/all_v2/bin/io_profiles.py 2>/dev/null | head -50
echo ""
echo "=== 试算 128K_in × 1K_out 各档 number ==="
python3 -c "
import sys
sys.path.insert(0, '/root/perftest/all_v2/bin')
from io_profiles import requests_for
for conc in [1, 2, 4, 8, 16, 32, 64, 120, 160, 208]:
    n = requests_for(130876, conc, out_tok=1024, model='DS')
    print(f'  conc={conc}: number={n}')
"
'''
cli = ssh_client()
stdin, stdout, stderr = cli.exec_command(CMD, timeout=20)
print(stdout.read().decode("utf-8", errors="replace"))
err = stderr.read().decode("utf-8", errors="replace")
if err.strip():
    print("[stderr]", err, file=sys.stderr)
cli.close()
