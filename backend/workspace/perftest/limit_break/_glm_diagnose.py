"""GLM 错误诊断 + 多 key 重试 — 现场勘查"""
import sys, json
sys.path.insert(0, r'D:\A-lvrong\PythonProject\DeepTutor\backend\workspace\perftest')
from creds import ssh_client, SUDO

cli = ssh_client()
def run(cmd, t=30):
    si, so, se = cli.exec_command(f'{SUDO} {cmd}', timeout=t)
    return so.read().decode(errors='replace').strip()

print('=== GLM plan DS ===')
print(run('cat /root/perftest/all_v2/plans/GLM/S-GLM-WATER_DS-LIMIT.json'))
print()
print('=== GLM plan AGENT ===')
print(run('cat /root/perftest/all_v2/plans/GLM/S-GLM-WATER_AGENT-LIMIT.json'))
print()
print('=== GLM keys 列出 ===')
print(run('ls -1 /root/perftest/all_v2/keys/ 2>/dev/null'))
print()
print('=== 当前 GLM keys 内容(脱敏 后 4 位) ===')
print(run("for f in /root/perftest/all_v2/keys/*glm* /root/perftest/all_v2/keys/*GLM*; do [ -f \"$f\" ] && echo \"== $f ==\" && cat \"$f\" | sed -E 's/(sk-[A-Za-z0-9]{4})[A-Za-z0-9._\\-]+/\\1***/g' | head -10; done"))
print()
print('=== GLM-DS c256 evalscope 样本 ===')
print(run('ls /root/perftest/all_v2/results_limit_break/S-GLM-WATER_DS-LIMIT/evalscope/ 2>&1'))
print()
print('=== GLM-DS c256 错误码分布(采 c256 的 json 400/403/429/500/503) ===')
print(run("grep -oE '\"(status|code|error|message)\":[^,}]+' /root/perftest/all_v2/results_limit_break/S-GLM-WATER_DS-LIMIT/c256.json 2>&1 | sort | uniq -c | sort -rn | head -20"))
print()
print('=== c256.json 里 messages 采样(打印失败日志首 3 条) ===')
print(run("python3 -c \"import json; d=json.load(open('/root/perftest/all_v2/results_limit_break/S-GLM-WATER_DS-LIMIT/c256.json')); errs=[x for x in d.get('messages', []) if x.get('error')][:3]; print(json.dumps(errs, indent=2, ensure_ascii=False)[:2000])\" 2>&1"))
cli.close()
