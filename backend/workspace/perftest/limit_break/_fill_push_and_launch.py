"""推 3 plan + 1 driver 到压测机, 启动 fill driver setsid -f 后台.
分块写, 防止单行 echo 太长被 sh 截掉.
"""
import sys, base64, time
sys.path.insert(0, r'D:\A-lvrong\PythonProject\DeepTutor\backend\workspace\perftest')
from creds import ssh_client, SUDO

CHUNK = 800   # b64 chars per chunk, safe for shell arg

cli = ssh_client()
def run(cmd, t=30):
    si, so, se = cli.exec_command(f'{SUDO} {cmd}', timeout=t)
    return so.read().decode(errors='replace').strip()

def push(local_path, remote_path):
    data = open(local_path, 'rb').read()
    b64 = base64.b64encode(data).decode()
    # 所有重定向必须包在 sudo bash -c "..." 里
    run(f'bash -c "> {remote_path}.b64"')
    for i in range(0, len(b64), CHUNK):
        chunk = b64[i:i+CHUNK]
        run(f'bash -c "echo -n {chunk} >> {remote_path}.b64"')
    run(f'bash -c "base64 -d {remote_path}.b64 > {remote_path} && rm {remote_path}.b64"')

print(run('mkdir -p /root/perftest/all_v2/plans_fill'))

plans = [
    ('plans_fill/A-S-GLM-WATER_DS-RETRY-c256.json',         '/root/perftest/all_v2/plans_fill/A-S-GLM-WATER_DS-RETRY-c256.json'),
    ('plans_fill/B-S-KIMI-WATER_DS-LIMIT-c128.json',        '/root/perftest/all_v2/plans_fill/B-S-KIMI-WATER_DS-LIMIT-c128.json'),
    ('plans_fill/C-S-DS-WATER_DS-LIMIT-c160-c192.json',     '/root/perftest/all_v2/plans_fill/C-S-DS-WATER_DS-LIMIT-c160-c192.json'),
]
for local, remote in plans:
    lp = f'D:/A-lvrong/PythonProject/DeepTutor/backend/workspace/perftest/limit_break/{local}'
    push(lp, remote)
    print(f'pushed {remote}')

push('D:/A-lvrong/PythonProject/DeepTutor/backend/workspace/perftest/limit_break/_fill_driver.py',
     '/root/perftest/all_v2/bin/_fill_driver.py')
print('pushed driver')

print('--- plans_fill ---');  print(run('ls -la /root/perftest/all_v2/plans_fill/'))
print('--- driver wc ---');  print(run('wc -l /root/perftest/all_v2/bin/_fill_driver.py'))
print('--- driver head ---'); print(run('head -5 /root/perftest/all_v2/bin/_fill_driver.py'))

print('--- pre-launch ---')
print(run('ps -eo pid=,cmd= | grep -E "adaptive_run|_fill_driver|tier_runner" | grep -v grep || echo clean'))

launch = (
    'setsid -f /root/perftest/server_bundle_scenarios/.venv/bin/python '
    '/root/perftest/all_v2/bin/_fill_driver.py '
    '>> /root/perftest/all_v2/results_limit_break/_fill.out 2>&1 </dev/null'
)
print('launch:', launch)
run(launch)
time.sleep(3)

print('--- fill driver pids ---')
print(run('ps -eo pid=,cmd= | grep _fill_driver | grep -v grep') or '(none)')
print('--- _fill.out tail ---')
print(run('tail -20 /root/perftest/all_v2/results_limit_break/_fill.out 2>/dev/null || echo no out yet'))
