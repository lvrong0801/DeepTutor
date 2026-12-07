#!/bin/bash
# KIMI 高并发补测启动脚本(独立 PIDFILE,等待主队列完工后才跑 KIMI)
set -u
ROOT=/root/perftest/all_v2
BIN=$ROOT/bin_peak
LOGS=$ROOT/logs_peak
PIDFILE=$LOGS/queue_kimi.pid
mkdir -p "$LOGS"

if [ -f "$PIDFILE" ]; then
    OLD=$(cat "$PIDFILE" 2>/dev/null || true)
    if [ -n "$OLD" ] && kill -0 "$OLD" 2>/dev/null; then
        echo "[start_peak_kimi] queue already running pid=$OLD"
        exit 0
    fi
    rm -f "$PIDFILE"
fi

exec 9>"$PIDFILE.lock"
if ! flock -n 9; then
    echo "[start_peak_kimi] another instance holds lock, abort"
    exit 1
fi

PY=/root/perftest/server_bundle_scenarios/.venv/bin/python
cd "$ROOT"
setsid nohup "$PY" "$BIN/run_queue_peak_kimi.py" >>"$LOGS/queue_kimi.out" 2>&1 </dev/null &
NEWPID=$!
echo "$NEWPID" >"$PIDFILE"
disown
echo "[start_peak_kimi] started pid=$NEWPID at $(date '+%F %T')"
