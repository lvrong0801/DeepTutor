"""接管 KIMI c10/c11 补跑队列（上次会话中断遗留）。
远端现状: 1K_1K/2K_2K 已完, 4K_4K c10 在跑(PID 1022051)。
本脚本推一个远端 driver: 等 1022051 结束 -> 增量补 4K_4K c11 + 8K/16K/32K/64K 的 c10/c11。
每档先查 c{c}.json 存在则跳过; 全部串行; 进度写 progress.log。
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from creds import ssh_client

DRIVER = r'''#!/bin/bash
PY=/root/perftest/server_bundle_scenarios/.venv/bin/python
BASE=/root/perftest/all_v2/plans/KIMI
OUT=/root/perftest/all_v2/results_all_v2_20261107
LOGDIR=/root/perftest/all_v2/results_all_v2_20261107/_kimi_c10c11_logs
mkdir -p "$LOGDIR"
echo "takeover start $(date +%F\ %T)" >> "$LOGDIR/progress.log"

# 等上一次会话遗留的 tier_runner (4K_4K c10) 结束
while kill -0 1022051 2>/dev/null; do sleep 10; done
echo "prev runner 1022051 finished $(date +%T)" >> "$LOGDIR/progress.log"

for SID in S-KIMI-GEN_4K_4K S-KIMI-GEN_8K_1K S-KIMI-GEN_16K_1K S-KIMI-GEN_32K_1K S-KIMI-GEN_64K_1K; do
  for C in 10 11; do
    if [ -f "$OUT/$SID/c$C.json" ]; then
      echo "skip $SID c$C (exists)" >> "$LOGDIR/progress.log"
      continue
    fi
    "$PY" - "$BASE/$SID.json" "$C" <<'PYEOF'
import json, sys
base, c = sys.argv[1], sys.argv[2]
p = json.load(open(base))
p["outputs_dir"] = "/root/perftest/all_v2/results_all_v2_20261107"
p["tiers"] = [int(c)]
out = base.replace(".json", f"__c{c}.json")
json.dump(p, open(out, "w"), ensure_ascii=False, indent=1)
print(out)
PYEOF
    echo "run $SID c$C start $(date +%T)" >> "$LOGDIR/progress.log"
    "$PY" /root/perftest/all_v2/bin/tier_runner.py "$BASE/${SID}__c$C.json" "$C" step > "$LOGDIR/${SID}_c$C.log" 2>&1
    RC=$?
    echo "run $SID c$C done rc=$RC $(date +%T)" >> "$LOGDIR/progress.log"
  done
done
echo "ALL_DONE $(date +%F\ %T)" >> "$LOGDIR/progress.log"
'''

REMOTE_SH = "/root/perftest/all_v2/bin/_kimi_c10c11_takeover.sh"
STATUS = "/root/perftest/all_v2/results_all_v2_20261107/_kimi_c10c11_status.txt"

cli = ssh_client()
sftp = cli.open_sftp()
with sftp.open(REMOTE_SH, "w") as f:
    f.write(DRIVER)
sftp.close()
print(f"[push] {REMOTE_SH}")

CMD = f'''
chmod +x {REMOTE_SH}
STATUS={STATUS}
echo "start $(date +%F\\ %T)" > "$STATUS"
nohup bash {REMOTE_SH} > /dev/null 2>&1 &
PID=$!
echo "driver_pid=$PID" >> "$STATUS"
echo "[remote] driver started pid=$PID"
'''
_, stdout, stderr = cli.exec_command(CMD, timeout=15)
print(stdout.read().decode())
err = stderr.read().decode()
if err.strip():
    print("[stderr]", err, file=sys.stderr)
cli.close()
print("[done] driver 已 nohup 起跑, 本地轮询 progress.log")
