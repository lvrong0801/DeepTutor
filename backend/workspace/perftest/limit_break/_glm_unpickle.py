"""GLM 失败 response blob — base64 解 → unpickle"""
import sys, base64
sys.path.insert(0, r'D:\A-lvrong\PythonProject\DeepTutor\backend\workspace\perftest')
from creds import ssh_client, SUDO

cli = ssh_client()

pycode = '''import sqlite3, pickle, base64
db="/root/perftest/all_v2/results_limit_break/S-GLM-WATER_DS-LIMIT/evalscope/S-GLM-WATER_DS-LIMIT-c256.k0/parallel_256_number_691200/benchmark_data.db"
con=sqlite3.connect(db)
c=con.cursor()

# sqlite 返回是 str 时,要 base64 decode 成 bytes 再 unpickle
c.execute("SELECT response_messages FROM result WHERE success=0 LIMIT 5")
for i, (blob,) in enumerate(c.fetchall()):
    print(f"--- failure {i} ---")
    if isinstance(blob, str):
        try:
            raw = base64.b64decode(blob)
        except Exception as e:
            print("  b64 fail:", e, "raw:", blob[:200])
            continue
    else:
        raw = blob
    try:
        msgs = pickle.loads(raw)
        print(f"  type={type(msgs).__name__}")
        if isinstance(msgs, list):
            print(f"  len={len(msgs)}")
            for j, m in enumerate(msgs):
                if isinstance(m, dict):
                    print(f"  [{j}] keys: {list(m.keys())[:6]}")
                    for k in ("id","object","created","model","error","message","status","status_code"):
                        if k in m: print(f"      {k}={m[k]}")
                else:
                    print(f"  [{j}]", str(m)[:300])
        elif isinstance(msgs, dict):
            print("  dict keys:", list(msgs.keys()))
            for k in ("id","object","created","model","error","message","status","status_code"):
                if k in msgs: print(f"      {k}={msgs[k]}")
        else:
            print("  raw:", str(msgs)[:400])
    except Exception as e:
        print("  unpickle fail:", e)
        print("  raw blob head:", raw[:100])
'''
b64 = base64.b64encode(pycode.encode()).decode()
cmd = f"{SUDO} bash -c 'echo {b64} | base64 -d > /tmp/q3.py && python3 /tmp/q3.py 2>&1'"
si, so, se = cli.exec_command(cmd, timeout=60)
print(so.read().decode(errors='replace'))
print('STDERR:', se.read().decode(errors='replace'))
cli.close()
