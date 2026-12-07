#!/bin/bash
# PEAK v2 (断点续跑) 启动脚本(PIDFILE + flock 防双跑)
set -u
ROOT=/root/perftest/all_v2
BIN=$ROOT/bin_peak
LOGS=$ROOT/logs_peak
PIDFILE=$LOGS/queue_v2.pid
mkdir -p "$LOGS"

# 清残留 PID 和锁
rm -f "$LOGS/queue.pid" "$LOGS/queue.pid.lock" "$LOGS/queue_kimi.pid" "$LOGS/queue_kimi.pid.lock"

if [ -f "$PIDFILE" ]; then
    OLD=$(cat "$PIDFILE" 2>/dev/null || true)
    if [ -n "$OLD" ] && kill -0 "$OLD" 2>/dev/null; then
        echo "[start_peak_v2] queue already running pid=$OLD"
        exit 0
    fi
    rm -f "$PIDFILE"
fi

exec 9>"$PIDFILE.lock"
if ! flock -n 9; then
    echo "[start_peak_v2] another instance holds lock, abort"
    exit 1
fi

PY=/root/perftest/server_bundle_scenarios/.venv/bin/python
cd "$ROOT"
setsid nohup "$PY" "$BIN/run_queue_peak_v2.py" >>"$LOGS/queue_v2.out" 2>&1 </dev/null &
NEWPID=$!
echo "$NEWPID" >"$PIDFILE"
disown
echo "[start_peak_v2] started pid=$NEWPID at $(date '+%F %T')"
