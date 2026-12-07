"""跑 pull_limit_results 拿真实报错 + stdout"""
import subprocess, sys, os
vpy = r'D:\A-lvrong\PythonProject\DeepTutor\.venv\Scripts\python.exe'
lb = r'D:\A-lvrong\PythonProject\DeepTutor\backend\workspace\perftest\limit_break'
target = os.path.join(lb, 'pull_limit_results.py')
r = subprocess.run([vpy, '-u', target, '--evalscope'], capture_output=True,
                   text=True, encoding='utf-8', errors='replace', cwd=lb, timeout=600)
print('rc:', r.returncode)
print('--- stdout (last 3500) ---')
print(r.stdout[-3500:])
print('--- stderr (last 2000) ---')
print(r.stderr[-2000:])
