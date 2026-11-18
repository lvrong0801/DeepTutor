# 兼容旧入口：实际进程编排、日志和健康检查全部由 Python 负责。
# 推荐: .venv\Scripts\python.exe scripts\restart_all_services.py
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
& (Join-Path $root '.venv\Scripts\python.exe') (Join-Path $PSScriptRoot 'restart_all_services.py') @args
exit $LASTEXITCODE
