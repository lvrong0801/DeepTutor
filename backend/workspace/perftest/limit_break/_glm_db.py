"""GLM 错误诊断 step 4 — sqlite 'result' 表抠错误"""
import sys
sys.path.insert(0, r'D:\A-lvrong\PythonProject\DeepTutor\backend\workspace\perftest')
from creds import ssh_client, SUDO

cli = ssh_client()
def run(cmd, t=60):
    si, so, se = cli.exec_command(f'{SUDO} {cmd}', timeout=t)
    return so.read().decode(errors='replace').strip()

# 用 base64 包 python code 避免引号嵌套
import base64
pycode = '''
import sqlite3, json
db="/root/perftest/all_v2/results_limit_break/S-GLM-WATER_DS-LIMIT/evalscope/S-GLM-WATER_DS-LIMIT-c256.k0/parallel_256_number_691200/benchmark_data.db"
con = sqlite3.connect(db)
c = con.cursor()
c.execute("PRAGMA table_info(result)")
print("Schema:", c.fetchall())
c.execute("SELECT COUNT(*) FROM result")
print("Total rows:", c.fetchone())
# 抠一行看字段
c.execute("SELECT * FROM result LIMIT 1")
cols = [d[0] for d in c.description]
print("cols:", cols)
print("Sample:", c.fetchone())
'''
b64 = base64.b64encode(pycode.encode()).decode()
print('=== schema ===')
print(run(f"echo '{b64}' | base64 -d | python3"))
print()

# 状态码分布
pycode2 = '''
import sqlite3, json
db="/root/perftest/all_v2/results_limit_break/S-GLM-WATER_DS-LIMIT/evalscope/S-GLM-WATER_DS-LIMIT-c256.k0/parallel_256_number_691200/benchmark_data.db"
con = sqlite3.connect(db)
c = con.cursor()
# 假设 status_code 列名
for col in ["status_code","http_status","code","status","error_code","response_status"]:
    try:
        c.execute(f"SELECT {col}, COUNT(*) FROM result GROUP BY {col} ORDER BY 2 DESC LIMIT 10")
        rows = c.fetchall()
        if rows:
            print(f"Column '{col}' distribution:", rows)
            break
    except Exception:
        continue
# 列出 5 行失败样本
try:
    c.execute("SELECT * FROM result WHERE success=0 LIMIT 3")
    cols = [d[0] for d in c.description]
    print("cols:", cols)
    for r in c.fetchall(): print(r)
except Exception as e:
    try:
        c.execute("SELECT * FROM result LIMIT 5")
        cols = [d[0] for d in c.description]
        print("cols:", cols)
        for r in c.fetchall(): print(r)
    except Exception as e2:
        print("q fail:", e, e2)
'''
b64_2 = base64.b64encode(pycode2.encode()).decode()
print('=== status code distribution ===')
print(run(f"echo '{b64_2}' | base64 -d | python3"))
cli.close()
