"""DS-DS c320 单档补跑 + 拉回本地 + 重生成所有报告.
T_watch 上限 22 分钟, 撞 stuck 提前退 (err 撞墙 maybe 8 分钟就 stuck).
"""
import sys, base64, time, json, os, pathlib
sys.path.insert(0, r'D:\A-lvrong\PythonProject\DeepTutor\backend\workspace\perftest')
from creds import ssh_client, SUDO

CHUNK = 800
DEADLINE = time.time() + 22*60

cli = ssh_client()
def run(cmd, t=30):
    si, so, se = cli.exec_command(f'{SUDO} {cmd}', timeout=t)
    return so.read().decode(errors='replace').strip()

def push(local_path, remote_path):
    data = open(local_path, 'rb').read()
    b64 = base64.b64encode(data).decode()
    run(f'bash -c "> {remote_path}.b64"')
    for i in range(0, len(b64), CHUNK):
        run(f'bash -c "echo -n {b64[i:i+CHUNK]} >> {remote_path}.b64"')
    run(f'bash -c "base64 -d {remote_path}.b64 > {remote_path} && rm {remote_path}.b64"')

# ── 1. 生成 plan c320 (复用 C 补测 plan, 单档) ──
src = pathlib.Path(r'D:\A-lvrong\PythonProject\DeepTutor\backend\workspace\perftest\limit_break\plans_fill\C-S-DS-WATER_DS-LIMIT-c160-c192.json')
plan = json.loads(src.read_text(encoding='utf-8'))
plan["tiers"] = [320]
local_plan = pathlib.Path(r'D:\A-lvrong\PythonProject\DeepTutor\backend\workspace\perftest\limit_break\plans_fill\D-S-DS-WATER_DS-LIMIT-c320.json')
local_plan.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding='utf-8')
print(f'plan written: {local_plan}')

# ── 2. 推 plan ──
push(str(local_plan), '/root/perftest/all_v2/plans_fill/D-S-DS-WATER_DS-LIMIT-c320.json')
print('plan pushed')

# ── 3. 推 single-tier driver ──
driver = '''#!/usr/bin/env python3
import subprocess, time, os, datetime as dt, pathlib
V2 = "/root/perftest/all_v2"
PY = f"{V2}/../server_bundle_scenarios/.venv/bin/python"
PY = "/root/perftest/server_bundle_scenarios/.venv/bin/python"
TIER = f"{V2}/bin/tier_runner.py"
LOG = f"{V2}/results_limit_break/_c320.log"
def log(m):
    ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {m}"
    print(line, flush=True)
    open(LOG, "a").write(line + "\\n")
log("c320 fill start")
env = dict(os.environ); env["TIER_KEY_IDX"] = "0"
t0 = time.time()
r = subprocess.run([PY, TIER, f"{V2}/plans_fill/D-S-DS-WATER_DS-LIMIT-c320.json", "320"], env=env, timeout=1800)
log(f"c320 done rc={r.returncode} wall={time.time()-t0:.0f}s")
'''
driver_path = pathlib.Path(r'D:\A-lvrong\PythonProject\DeepTutor\backend\workspace\perftest\limit_break\_c320_driver.py')
driver_path.write_text(driver, encoding='utf-8')
push(str(driver_path), '/root/perftest/all_v2/bin/_c320_driver.py')
print('driver pushed')

# ── 4. 检查残留 + 起 ──
print('--- pre-launch ---')
print(run('ps -eo pid=,cmd= | grep -E "_c320_driver|tier_runner" | grep -v grep || echo clean'))
launch = ('bash -c \'setsid -f /root/perftest/server_bundle_scenarios/.venv/bin/python '
          '/root/perftest/all_v2/bin/_c320_driver.py '
          '>> /root/perftest/all_v2/results_limit_break/_c320.out 2>&1 </dev/null\'')
print('launch:', launch)
run(launch)
time.sleep(3)
pids = run('ps -eo pid=,cmd= | grep _c320_driver | grep -v grep')
print('--- driver pid ---')
print(pids or '(NONE)')
if not pids:
    print('LAUNCH FAILED, abort'); sys.exit(1)

# ── 5. watch ──
print('\n--- watching ---')
n = 0
while time.time() < DEADLINE:
    n += 1
    alive = run('ps -eo pid= | grep -F "$(cat /dev/null; pgrep -f _c320_driver | head -1)" 2>/dev/null')
    alive = run('pgrep -f _c320_driver')
    exists = run('ls /root/perftest/all_v2/results_limit_break/S-DS-WATER_DS-LIMIT/c320.json 2>/dev/null && echo YES || echo no')
    logend = run('tail -5 /root/perftest/all_v2/results_limit_break/_c320.log 2>/dev/null')
    print(f'[{n}] pid={alive.strip() or "DEAD"}  c320.json={exists.strip()}')
    if not alive.strip() and exists.strip() == 'YES':
        print('DONE'); break
    if not alive.strip():
        print('driver dead but no json yet, exiting watch'); break
    time.sleep(60)

print('--- final log ---')
print(run('tail -10 /root/perftest/all_v2/results_limit_break/_c320.log'))
