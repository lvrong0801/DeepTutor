#!/bin/bash
# WATER v2 队列启动脚本(等待 KIMI 队列完工后再跑 WATER v2)
set -u
ROOT=/root/perftest/all_v2
BIN=$ROOT/bin_peak
LOGS=$ROOT/logs_peak
PIDFILE=$LOGS/queue_water_v2.pid
KIMI_PIDFILE=$LOGS/queue_kimi.pid
mkdir -p "$LOGS"

if [ -f "$PIDFILE" ]; then
    OLD=$(cat "$PIDFILE" 2>/dev/null || true)
    if [ -n "$OLD" ] && kill -0 "$OLD" 2>/dev/null; then
        echo "[start_water_v2] queue already running pid=$OLD"
        exit 0
    fi
    rm -f "$PIDFILE"
fi

exec 9>"$PIDFILE.lock"
if ! flock -n 9; then
    echo "[start_water_v2] another instance holds lock, abort"
    exit 1
fi

PY=/root/perftest/server_bundle_scenarios/.venv/bin/python
cd "$ROOT"

# 等 KIMI 队列完工
while [ -f "$KIMI_PIDFILE" ]; do
    KPID=$(cat "$KIMI_PIDFILE" 2>/dev/null || echo "0")
    if [ -z "$KPID" ] || ! kill -0 "$KPID" 2>/dev/null; then
        break
    fi
    sleep 60
done

setsid nohup "$PY" "$BIN/run_queue_water_v2.py" >>"$LOGS/queue_water_v2.out" 2>&1 </dev/null &
NEWPID=$!
echo "$NEWPID" >"$PIDFILE"
disown
echo "[start_water_v2] started pid=$NEWPID at $(date '+%F %T')"
