"""监控 fill driver, 报每档进度. 跑完毕或接近 8:55 退出."""
import sys, time, re
sys.path.insert(0, r'D:\A-lvrong\PythonProject\DeepTutor\backend\workspace\perftest')
from creds import ssh_client, SUDO

DEADLINE = time.time() + 110*60   # ~8:55

cli = ssh_client()
def run(cmd, t=20):
    si, so, se = cli.exec_command(f'{SUDO} {cmd}', timeout=t)
    return so.read().decode(errors='replace').strip()

last_state = None
while time.time() < DEADLINE:
    fill_log = run('tail -40 /root/perftest/all_v2/results_limit_break/_fill.out 2>/dev/null')
    driver_pid = run('ps -eo pid=,cmd= | grep _fill_driver | grep -v grep')
    files = run('ls -t /root/perftest/all_v2/results_limit_break/S-GLM-WATER_DS-RETRY/c*.json '
                '/root/perftest/all_v2/results_limit_break/S-KIMI-WATER_DS-LIMIT/c128.json '
                '/root/perftest/all_v2/results_limit_break/S-DS-WATER_DS-LIMIT/c160.json '
                '/root/perftest/all_v2/results_limit_break/S-DS-WATER_DS-LIMIT/c192.json 2>/dev/null')

    state = (driver_pid.strip(), files.strip())
    if state != last_state:
        print(f"\n--- {time.strftime('%H:%M:%S')} ---", flush=True)
        print('pid:', driver_pid.strip() or '(dead)')
        print('files:', files.strip() or '(none yet)')
        # last 5 log lines
        log_lines = [l for l in fill_log.split('\n') if l.strip()][-8:]
        for l in log_lines:
            print('  ', l[:200])
        last_state = state

    # 完毕条件: driver 死 + 4 档文件都齐
    if not driver_pid.strip():
        have = files.count('.json')
        print(f"\n[done] driver exit, files={have}")
        print('--- last 30 lines _fill.out ---')
        print(run('tail -30 /root/perftest/all_v2/results_limit_break/_fill.out'))
        break
    time.sleep(60)
print('monitor exit at', time.strftime('%H:%M:%S'))
