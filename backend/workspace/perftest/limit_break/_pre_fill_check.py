"""早高峰前生产网关探活 + retry driver 状态 + 查 retry c224 是否已 stuck."""
import sys
sys.path.insert(0, r'D:\A-lvrong\PythonProject\DeepTutor\backend\workspace\perftest')
from creds import ssh_client, SUDO

cli = ssh_client()
def run(cmd, t=30):
    si, so, se = cli.exec_command(f'{SUDO} {cmd}', timeout=t)
    return so.read().decode(errors='replace').strip()

print('=== 网关 GLM 单发探活 ===')
print(run('''curl -s -o /tmp/gw.out -w "http=%{http_code} t=%{time_total}s\\n" -X POST http://39.107.51.102:50002/v1/chat/completions \\
  -H "Content-Type: application/json" \\
  -H "Authorization: Bearer $(grep -m1 GLM_API_KEY /root/perftest/all_v2/creds.py | sed 's/.*="//;s/".*//')" \\
  -d '{"model":"GLM-5.3","messages":[{"role":"user","content":"hi"}],"max_tokens":5,"stream":false}' \\
  --max-time 10'''))
print()

print('=== adaptive_run/tier_runner 残余进程 ===')
print(run('ps -eo pid=,etime=,cmd= | grep -E "adaptive_run|tier_runner|glm_retry" | grep -v grep || echo none'))
print()

print('=== GLM RETRY sid 目录现状 (远端) ===')
print(run('ls -la /root/perftest/all_v2/results_limit_break/S-GLM-WATER_DS-RETRY/ 2>&1'))
print()

print('=== retry driver log tail (如有) ===')
print(run('ls -t /root/perftest/all_v2/results_limit_break/_glm_retry* 2>/dev/null | head -3'))
print(run('F=$(ls -t /root/perftest/all_v2/results_limit_break/_glm_retry*.log 2>/dev/null | head -1); [ -n "$F" ] && tail -20 "$F" || echo no retry log'))
