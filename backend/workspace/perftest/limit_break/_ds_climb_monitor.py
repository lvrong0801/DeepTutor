"""Watch DS climb driver; 打每层 ETA + 落盘通知."""
import sys, time
sys.path.insert(0, r'D:\A-lvrong\PythonProject\DeepTutor\backend\workspace\perftest')
from creds import ssh_client, SUDO

cli = ssh_client()
def run(cmd, t=20):
    si, so, se = cli.exec_command(f'{SUDO} {cmd}', timeout=t)
    return so.read().decode(errors='replace').strip()

done_tiers = set()
while True:
    log_tail = run('tail -20 /root/perftest/all_v2/results_limit_break/_climb.log 2>/dev/null')
    pid = run('pgrep -f _ds_climb_driver || echo DEAD').strip()
    for line in log_tail.split('\n'):
        if '[STUCK]' in line or '[tier]' in line:
            print(line, flush=True)
    files = run('ls /root/perftest/all_v2/results_limit_break/S-DS-WATER_DS-LIMIT/c3[5-9]*.json /root/perftest/all_v2/results_limit_break/S-DS-WATER_DS-LIMIT/c4*.json 2>/dev/null').strip()
    if files:
        for f in files.split('\n'):
            fn = f.split('/')[-1]
            if fn not in done_tiers:
                print(f'\n=== NEW: {fn} ===', flush=True)
                done_tiers.add(fn)
    if pid == 'DEAD':
        print('\n=== driver dead ===', flush=True)
        print(run('tail -10 /root/perftest/all_v2/results_limit_break/_climb.log'))
        break
    time.sleep(90)
