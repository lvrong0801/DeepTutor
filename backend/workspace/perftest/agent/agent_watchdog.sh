#!/usr/bin/env bash
# Agent 水位调度器看守: 每 10min 检查, 进程没了就拉起(调度器自身会跳过已完成的有效档位)
set -u
DIR=/root/perftest/all_v2
LOG=$DIR/agent_watchdog.log
PY=/root/perftest/server_bundle_scenarios/.venv/bin/python
echo "[$(date '+%F %T')] agent watchdog start" >> "$LOG"
while true; do
  sleep 600
  if grep -q "AGENT WATER SCHED DONE" "$DIR/agent_water_sched.out" 2>/dev/null; then
    echo "[$(date '+%F %T')] sched done, watchdog exit" >> "$LOG"
    exit 0
  fi
  if pgrep -f "bin/agent_water_sched.py" > /dev/null 2>&1; then
    echo "[$(date '+%F %T')] alive" >> "$LOG"
    continue
  fi
  echo "[$(date '+%F %T')] sched disappeared, restart" >> "$LOG"
  for p in $(pgrep -f "bin/agent_runner.py" 2>/dev/null); do kill -TERM "$p" 2>/dev/null; done
  sleep 3
  cd "$DIR" && setsid nohup "$PY" bin/agent_water_sched.py --restart-queue >> "$DIR/agent_watchdog.log" 2>&1 < /dev/null &
done
