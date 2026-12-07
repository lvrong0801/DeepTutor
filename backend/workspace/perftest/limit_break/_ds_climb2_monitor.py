"""Watch climb2 driver."""
import sys, time
sys.path.insert(0, r'D:\A-lvrong\PythonProject\DeepTutor\backend\workspace\perftest')
from creds import ssh_client, SUDO

cli = ssh_client()
def run(cmd, t=20):
    si, so, se = cli.exec_command(f'{SUDO} {cmd}', timeout=t)
    return so.read().decode(errors='replace').strip()

seen = set()
while True:
    log = run('tail -30 /root/perftest/all_v2/results_limit_break/_climb2.log 2>/dev/null')
    pid = run('pgrep -f _ds_climb2_driver || echo DEAD').strip()
    for line in log.split('\n'):
        if ('[tier]' in line or '[STUCK]' in line or 'climb2 done' in line) and line not in seen:
            print(line, flush=True)
            seen.add(line)
    if pid == 'DEAD':
        print('\n== driver dead =='); break
    time.sleep(90)
