"""一次性补跑 S-DS-GEN_128K_1K c8 单档 (远端 nohup, 完成后写 status 文件)"""
import sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))
from creds import ssh_client

# 1) 把 sweep/plans/DS/S-DS-GEN_128K_1K.json 推到远端并改 outputs_dir 为 _20261107
LOCAL_PLAN = Path("d:/A-lvrong/PythonProject/DeepTutor/backend/workspace/perftest/sweep/plans/DS/S-DS-GEN_128K_1K.json")
import json
plan = json.loads(LOCAL_PLAN.read_text(encoding="utf-8"))
# 改 outputs_dir 让结果落到 20261107 那份目录(与现有 c1-c64 同目录)
plan["outputs_dir"] = "/root/perftest/all_v2/results_all_v2_20261107"
# 单档 plan, tiers 无关紧要么 - tier_runner 只读 argv[2]
plan["tiers"] = [8]
print("[local plan] tiers:", plan["tiers"], "outputs_dir:", plan["outputs_dir"])
print("[local plan] api_keys:", len(plan.get("api_keys", [])), "per_key_limit:", plan.get("per_key_limit"))

plan_path_remote = "/root/perftest/all_v2/plans/DS/S-DS-GEN_128K_1K.json"

cli = ssh_client()
sftp = cli.open_sftp()
# 写 plan
with sftp.open(plan_path_remote, "w") as f:
    f.write(json.dumps(plan, ensure_ascii=False, indent=1))
sftp.close()
print(f"[push] {plan_path_remote}")

# 2) 远端跑 tier_runner 单档
REMOTE_CMD = r'''
PY=/root/perftest/server_bundle_scenarios/.venv/bin/python
PLAN=/root/perftest/all_v2/plans/DS/S-DS-GEN_128K_1K.json
STATUS=/root/perftest/all_v2/results_all_v2_20261107/S-DS-GEN_128K_1K/_c8_status.txt
LOG=/root/perftest/all_v2/results_all_v2_20261107/S-DS-GEN_128K_1K/logs/c8_rerun_$(date +%Y%m%d_%H%M%S).log

mkdir -p /root/perftest/all_v2/results_all_v2_20261107/S-DS-GEN_128K_1K/logs/
echo "start $(date +%F\ %T)" > "$STATUS"
nohup "$PY" /root/perftest/all_v2/bin/tier_runner.py "$PLAN" 8 step > "$LOG" 2>&1 &
PID=$!
echo "pid=$PID" >> "$STATUS"
echo "log=$LOG" >> "$STATUS"
echo "[remote] started pid=$PID log=$LOG"
'''
stdin, stdout, stderr = cli.exec_command(REMOTE_CMD, timeout=15)
print(stdout.read().decode("utf-8", errors="replace"))
err = stderr.read().decode("utf-8", errors="replace")
if err.strip():
    print("[stderr]", err, file=sys.stderr)
cli.close()
print("[done] 已 nohup 起跑, 自愈不管")
