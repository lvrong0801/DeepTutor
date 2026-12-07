# Start :2026 with the single DSH graph registry.
# Use scripts/testlab_stack.py for coordinated platform start/restart.
$ErrorActionPreference = 'Stop'

$env:TMPDIR = "D:\A-lvrong\PythonProject\DeepTutor\data\svc_tmp"
$env:TMP = $env:TMPDIR
$env:TEMP = $env:TMPDIR

Set-Location D:\A-lvrong\PythonProject\DeepTutor
& .\.venv\Scripts\python.exe scripts\start_langgraph_2026.py
