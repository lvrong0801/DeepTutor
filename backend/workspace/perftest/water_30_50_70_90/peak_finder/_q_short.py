"""查 128K 短窗口根因: 远端 sweep_summary 和 logs 是否还在,看 evalscope 是不是出错被打断"""
import sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))
from creds import ssh_client

CMD = r'''
echo "=== 远端 128K 目录还在不在 ==="
ls /root/perftest/all_v2/results_all_v2_20261107/ 2>/dev/null | head -5
echo ""
echo "=== 128K sweep_summary 完整 (DS) ==="
python3 -c "
import json
d = json.load(open('/root/perftest/all_v2/results_all_v2_20261107/S-DS-GEN_128K_1K/sweep_summary.json'))
for t in d.get('tiers', []):
    print(' conc:', t.get('concurrency'), 'status:', t.get('status'), 'wall:', t.get('wall_s'))
    err = t.get('error') or ''
    if err: print('  error:', err[:200])
"
echo ""
echo "=== S-DS-GEN_128K_1K/logs/ 下有啥 ==="
ls -la /root/perftest/all_v2/results_all_v2_20261107/S-DS-GEN_128K_1K/logs/ 2>/dev/null | head -20
echo ""
echo "=== c1 log 末尾 (evalscope 真实输出) ==="
tail -30 /root/perftest/all_v2/results_all_v2_20261107/S-DS-GEN_128K_1K/logs/c1.log 2>/dev/null
'''
cli = ssh_client()
stdin, stdout, stderr = cli.exec_command(CMD, timeout=20)
print(stdout.read().decode("utf-8", errors="replace"))
err = stderr.read().decode("utf-8", errors="replace")
if err.strip():
    print("[stderr]", err, file=sys.stderr)
cli.close()
