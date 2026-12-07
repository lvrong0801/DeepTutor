#!/bin/bash
# 高并发补测启动脚本(PIDFILE + flock 防双跑)
# 部署位置: /root/perftest/all_v2/bin_peak/start_peak.sh
set -u
ROOT=/root/perftest/all_v2
BIN=$ROOT/bin_peak
LOGS=$ROOT/logs_peak
PIDFILE=$LOGS/queue.pid
mkdir -p "$LOGS"

# 1. PIDFILE 存在性查重
if [ -f "$PIDFILE" ]; then
    OLD=$(cat "$PIDFILE" 2>/dev/null || true)
    if [ -n "$OLD" ] && kill -0 "$OLD" 2>/dev/null; then
        echo "[start_peak] queue already running pid=$OLD"
        exit 0
    fi
    rm -f "$PIDFILE"
fi

# 2. flock 兜底防双跑
exec 9>"$PIDFILE.lock"
if ! flock -n 9; then
    echo "[start_peak] another instance holds lock, abort"
    exit 1
fi

PY=/root/perftest/server_bundle_scenarios/.venv/bin/python
cd "$ROOT"
setsid nohup "$PY" "$BIN/run_queue_peak.py" >>"$LOGS/queue.out" 2>&1 </dev/null &
NEWPID=$!
echo "$NEWPID" >"$PIDFILE"
disown
echo "[start_peak] started pid=$NEWPID at $(date '+%F %T')"
