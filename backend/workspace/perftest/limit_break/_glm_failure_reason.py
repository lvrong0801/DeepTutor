"""GLM 错误原因深挖 — 抠 success=0 的 response_messages"""
import sys, base64
sys.path.insert(0, r'D:\A-lvrong\PythonProject\DeepTutor\backend\workspace\perftest')
from creds import ssh_client, SUDO

cli = ssh_client()

pycode = '''import sqlite3, pickle, json, traceback
db="/root/perftest/all_v2/results_limit_break/S-GLM-WATER_DS-LIMIT/evalscope/S-GLM-WATER_DS-LIMIT-c256.k0/parallel_256_number_691200/benchmark_data.db"
con=sqlite3.connect(db)
c=con.cursor()

# 失败 sample 5 条
c.execute("SELECT response_messages, latency, prompt_tokens, completion_tokens FROM result WHERE success=0 LIMIT 5")
for i, r in enumerate(c.fetchall()):
    resp_blob, latency, ptok, ctok = r
    print(f"--- failure {i} --- lat={latency} ptok={ptok} ctok={ctok}")
    if resp_blob is None:
        print("  response_messages=None")
        continue
    try:
        msgs = pickle.loads(resp_blob)
        print(f"  type={type(msgs)}")
        if isinstance(msgs, list):
            for j, m in enumerate(msgs[:3]):
                # each m可能是 dict 或对象
                if hasattr(m, "__dict__"):
                    print(f"  msg[{j}] dict:", list(m.__dict__.keys())[:5])
                else:
                    ms = str(m)[:400]
                    print(f"  msg[{j}]:", ms)
        else:
            print("  raw:", str(msgs)[:500])
    except Exception as e:
        print("  unpickle fail:", e)
        print("  raw blob head:", resp_blob[:200])

# 统计 latency 分布
c.execute("SELECT success, AVG(latency), MIN(latency), MAX(latency), AVG(completion_tokens) FROM result GROUP BY success")
print("\\n=== latency by success ===")
for r in c.fetchall(): print(r)

# 失败中 latency NULL 比例
c.execute("SELECT COUNT(*) FROM result WHERE success=0 AND latency IS NULL")
print("fail latency IS NULL:", c.fetchone())
c.execute("SELECT COUNT(*) FROM result WHERE success=0 AND response_messages IS NULL")
print("fail response_messages IS NULL:", c.fetchone())
c.execute("SELECT COUNT(*) FROM result WHERE success=0 AND completion_tokens=0")
print("fail completion_tokens=0:", c.fetchone())
'''
b64 = base64.b64encode(pycode.encode()).decode()
cmd = f"{SUDO} bash -c 'echo {b64} | base64 -d > /tmp/q2.py && python3 /tmp/q2.py 2>&1'"
si, so, se = cli.exec_command(cmd, timeout=60)
print(so.read().decode(errors='replace'))
print('STDERR:', se.read().decode(errors='replace'))
cli.close()
