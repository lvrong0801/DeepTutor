import sys
sys.path.insert(0, r'D:\A-lvrong\PythonProject\DeepTutor\backend\workspace\perftest')
from creds import ssh_client, SUDO

cli = ssh_client()
def run(cmd, t=30):
    si, so, se = cli.exec_command(f'{SUDO} {cmd}', timeout=t)
    return so.read().decode(errors='replace').strip()

print('=== driver proc ===')
print(run('ps -p 1028227 -o pid=,etime=,stat= 2>&1 || echo DEAD'))
print()
print('=== _adaptive.log (driver 视野 tail -25) ===')
print(run('tail -25 /root/perftest/all_v2/results_limit_break/_adaptive.log'))
print()
print('=== _adaptive_run.out (evalscope 视野 tail -15) ===')
print(run('tail -15 /root/perftest/all_v2/results_limit_break/_adaptive_run.out'))
print()
print('=== state.json ===')
print(run('cat /root/perftest/all_v2/results_limit_break/_adaptive_state.json'))
print()
print('=== 已落盘 c*.json ===')
print(run("find /root/perftest/all_v2/results_limit_break -name 'c*.json' 2>/dev/null | sort"))
print()
print('=== _ABORTED? ===')
print(run('ls /root/perftest/all_v2/results_limit_break/_ABORTED 2>&1 | head -1'))
cli.close()
