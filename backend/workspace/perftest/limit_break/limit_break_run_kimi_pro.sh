#!/usr/bin/env bash
# KIMI_PRO 首测启动壳 — driver 是 adaptive_run_kimi_pro.py
# 用法 (压测机 101.201.72.11):
#   sudo -n nohup bash /root/perftest/all_v2/bin/limit_break_run_kimi_pro.sh \
#       > /root/perftest/all_v2/results_limit_break_kimi_pro/_adaptive_run.out 2>&1 &

set -u
PY="/root/perftest/venv-evalscope/bin/python"
DRIVER="/root/perftest/all_v2/bin/adaptive_run_kimi_pro.py"

mkdir -p /root/perftest/all_v2/results_limit_break_kimi_pro
exec "$PY" "$DRIVER"
