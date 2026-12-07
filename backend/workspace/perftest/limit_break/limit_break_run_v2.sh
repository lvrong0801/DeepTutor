#!/usr/bin/env bash
# LIMIT_BREAK_V2 启动壳 — 真正的 driver 是 adaptive_run.py
# 用法 (压测机 101.201.72.11):
#   nohup bash /root/perftest/all_v2/bin/limit_break_run_v2.sh \
#       > /root/perftest/all_v2/results_limit_break/_adaptive_run.out 2>&1 &

set -u
PY="/root/perftest/server_bundle_scenarios/.venv/bin/python"
DRIVER="/root/perftest/all_v2/bin/adaptive_run.py"

mkdir -p /root/perftest/all_v2/results_limit_break

exec "$PY" "$DRIVER"
