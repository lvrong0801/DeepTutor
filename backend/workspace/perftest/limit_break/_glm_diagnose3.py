"""GLM 错误诊断 step 3 — 从 benchmark_data.db / benchmark.log 抠错误码"""
import sys, json
sys.path.insert(0, r'D:\A-lvrong\PythonProject\DeepTutor\backend\workspace\perftest')
from creds import ssh_client, SUDO

cli = ssh_client()
def run(cmd, t=60):
    si, so, se = cli.exec_command(f'{SUDO} {cmd}', timeout=t)
    return so.read().decode(errors='replace').strip()

print('=== benchmark.log 错误采サンプル ( head + grep -i error|exception|status ) ===')
print(run("grep -iE 'error|exception|http.*[45][0-9]{2}|429|503|500|denied|拒绝|限流|timeout' /root/perftest/all_v2/results_limit_break/S-GLM-WATER_DS-LIMIT/evalscope/S-GLM-WATER_DS-LIMIT-c256.k0/benchmark.log | head -30"))
print()
print('=== benchmark.log 尾部 ===')
print(run("tail -50 /root/perftest/all_v2/results_limit_break/S-GLM-WATER_DS-LIMIT/evalscope/S-GLM-WATER_DS-LIMIT-c256.k0/benchmark.log"))
print()
print('=== benchmark_summary.json ===')
print(run("cat /root/perftest/all_v2/results_limit_break/S-GLM-WATER_DS-LIMIT/evalscope/S-GLM-WATER_DS-LIMIT-c256.k0/parallel_256_number_691200/benchmark_summary.json | head -80"))
print()
print('=== 从 benchmark_data.db sqlite 抠错误码分布 ===')
print(run("""python3 -c "
import sqlite3, json
db='/root/perftest/all_v2/results_limit_break/S-GLM-WATER_DS-LIMIT/evalscope/S-GLM-WATER_DS-LIMIT-c256.k0/parallel_256_number_691200/benchmark_data.db'
con=sqlite3.connect(db)
c=con.cursor()
# 列举 table
c.execute(\\\"SELECT name FROM sqlite_master WHERE type='table'\\\")
print('tables:', c.fetchall())
# 看 schema
try:
    c.execute('PRAGMA table_info(requests)')
    print('requests schema:', c.fetchall())
except Exception as e: print('no requests table:', e)
# 抠错误
try:
    c.execute('SELECT status_code, COUNT(*) FROM requests GROUP BY status_code ORDER BY 2 DESC')
    print('status_code 分布:', c.fetchall())
except Exception as e: print('q fail:', e)
# 看一行
try:
    c.execute('SELECT * FROM requests WHERE status_code != 200 LIMIT 3')
    cols=[d[0] for d in c.description]
    print('cols:', cols)
    for r in c.fetchall(): print(r)
except Exception as e: print('q2 fail:', e)
" 2>&1""", t=60))
cli.close()
