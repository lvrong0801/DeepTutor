"""DS-DS 继续爬高: 单 driver 顺序跑 c352/c384/c416/c448, 撞 stuck (err>5% / ttft_p99>10s / rps 跌>30%) 立即停.
9:30 起, 4 档 * ~16 min = 65 min, 10:35 前能跑完.
stuck_rule 简化: 看扇出短期不住就退, 省时间.
"""
import sys, base64, time, json, pathlib
sys.path.insert(0, r'D:\A-lvrong\PythonProject\DeepTutor\backend\workspace\perftest')
from creds import ssh_client, SUDO

CHUNK = 800
TIERS = [352, 384, 416, 448]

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

# 1. plan: 复用 c160-c192 的 plan, 但 tiers 写全 (driver 会用每档 override)
src = pathlib.Path(r'D:\A-lvrong\PythonProject\DeepTutor\backend\workspace\perftest\limit_break\plans_fill\C-S-DS-WATER_DS-LIMIT-c160-c192.json')
plan = json.loads(src.read_text(encoding='utf-8'))
plan["tiers"] = TIERS
local_plan = pathlib.Path(r'D:\A-lvrong\PythonProject\DeepTutor\backend\workspace\perftest\limit_break\plans_fill\E-S-DS-WATER_DS-LIMIT-climb.json')
local_plan.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding='utf-8')
print(f'plan: {local_plan.name}  tiers={TIERS}')

# 2. driver 远端生成
driver_code = f'''#!/usr/bin/env python3
"""DS-DS climb driver: 顺序跑 c352/c384/c416/c448, 撞 stuck 提前退."""
import subprocess, time, os, json, datetime as dt, pathlib, sys
V2 = "/root/perftest/all_v2"
PY = "/root/perftest/server_bundle_scenarios/.venv/bin/python"
TIER = f"{{V2}}/bin/tier_runner.py"
PLAN = f"{{V2}}/plans_fill/E-S-DS-WATER_DS-LIMIT-climb.json"
SID = "S-DS-WATER_DS-LIMIT"
LOG = f"{{V2}}/results_limit_break/_climb.log"
TIERS = {TIERS!r}

def log(m):
    ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{{ts}}] {{m}}"
    print(line, flush=True)
    open(LOG, "a").write(line + "\\n")

def get_flat_rps_err_ttftp99(conc):
    p = pathlib.Path(f"{{V2}}/results_limit_break/{{SID}}/c{{conc}}.json")
    if not p.exists(): return None
    j = json.loads(p.read_text())
    fl = j.get("flat", {{}})
    return fl.get("rps"), fl.get("error_rate"), fl.get("ttft_p99_ms")

log("="*60); log(f"climb driver start, tiers={{TIERS}}"); log("="*60)
t_start = time.time()
prev_rps = None
for conc in TIERS:
    out_json = pathlib.Path(f"{{V2}}/results_limit_break/{{SID}}/c{{conc}}.json")
    if out_json.exists():
        log(f"[skip] c{{conc}} already on disk")
        m = get_flat_rps_err_ttftp99(conc)
        if m: prev_rps = m[0]
        continue
    log(f"[tier] c{{conc}} begin")
    env = dict(os.environ); env["TIER_KEY_IDX"] = "0"
    t0 = time.time()
    try:
        r = subprocess.run([PY, TIER, PLAN, str(conc)], env=env, timeout=1800)
    except subprocess.TimeoutExpired:
        log(f"[tier] c{{conc}} TIMEOUT")
        break
    wall = time.time() - t0
    log(f"[tier] c{{conc}} done rc={{r.returncode}} wall={{wall:.0f}}s")
    m = get_flat_rps_err_ttftp99(conc)
    if m is None:
        log(f"[tier] c{{conc}} no json, driver die")
        break
    rps, err, ttft_p99 = m
    log(f"[tier] c{{conc}} flat: rps={{rps}} err={{err}}% ttft_p99={{ttft_p99}}ms")
    # stuck: err > 5% / ttft_p99 > 10s / rps 跌 30% 以上
    if err is not None and err > 5:
        log(f"[STUCK] c{{conc}} err={{err}}% > 5%")
        break
    if ttft_p99 is not None and ttft_p99 > 10000:
        log(f"[STUCK] c{{conc}} ttft_p99={{ttft_p99}}ms > 10s")
        break
    if prev_rps is not None and rps is not None:
        drop = (prev_rps - rps) / prev_rps
        if drop > 0.30:
            log(f"[STUCK] c{{conc}} rps {{prev_rps:.2f}}→{{rps:.2f}} 跌 {{drop*100:.1f}}% > 30%")
            break
    if rps: prev_rps = rps
    time.sleep(20)
log("="*60); log(f"climb done total_wall={{time.time()-t_start:.0f}}s"); log("="*60)
'''
local_driver = pathlib.Path(r'D:\A-lvrong\PythonProject\DeepTutor\backend\workspace\perftest\limit_break\_ds_climb_driver.py')
local_driver.write_text(driver_code, encoding='utf-8')
print(f'driver: {local_driver.name}')

# 3. push
push(str(local_plan), '/root/perftest/all_v2/plans_fill/E-S-DS-WATER_DS-LIMIT-climb.json')
push(str(local_driver), '/root/perftest/all_v2/bin/_ds_climb_driver.py')
print('pushed')

# 4. pre-launch check
print('--- pre-launch ---')
print(run('ps -eo pid=,cmd= | grep -E "_ds_climb|tier_runner|_c320|adaptive_run" | grep -v grep || echo clean'))

# 5. launch
launch = ('bash -c \'setsid -f /root/perftest/server_bundle_scenarios/.venv/bin/python '
          '/root/perftest/all_v2/bin/_ds_climb_driver.py '
          '>> /root/perftest/all_v2/results_limit_break/_climb.out 2>&1 </dev/null\'')
print('launch:', launch)
run(launch)
time.sleep(3)
pids = run('ps -eo pid=,cmd= | grep _ds_climb_driver | grep -v grep')
print('--- driver pid ---')
print(pids or '(NONE LAUNCH FAIL)')
