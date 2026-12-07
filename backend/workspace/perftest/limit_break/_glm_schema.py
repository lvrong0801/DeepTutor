import sys, base64
sys.path.insert(0, r'D:\A-lvrong\PythonProject\DeepTutor\backend\workspace\perftest')
from creds import ssh_client, SUDO

cli = ssh_client()

sql = '''import sqlite3
db="/root/perftest/all_v2/results_limit_break/S-GLM-WATER_DS-LIMIT/evalscope/S-GLM-WATER_DS-LIMIT-c256.k0/parallel_256_number_691200/benchmark_data.db"
con=sqlite3.connect(db)
c=con.cursor()
c.execute("PRAGMA table_info(result)")
for r in c.fetchall(): print(r)
print("---ROWS---")
c.execute("SELECT * FROM result LIMIT 2")
cols=[d[0] for d in c.description]
print("|".join(cols))
for r in c.fetchall(): print(r)
print("---DISTINCT---")
# try common status columns
for col in ("status_code","http_status","code","status","error_code","response_status","success","is_success","failed"):
    try:
        c.execute(f"SELECT {col}, COUNT(*) FROM result GROUP BY {col} ORDER BY 2 DESC LIMIT 10")
        rows = c.fetchall()
        if rows:
            print(f"Col {col}:", rows)
    except Exception:
        pass
'''
b64 = base64.b64encode(sql.encode()).decode()
cmd = f"{SUDO} bash -c 'echo {b64} | base64 -d > /tmp/q.py && python3 /tmp/q.py 2>&1'"
si, so, se = cli.exec_command(cmd, timeout=60)
print(so.read().decode(errors='replace'))
print('STDERR:', se.read().decode(errors='replace'))
cli.close()
