#!/usr/bin/env bash
# 停掉所有压测负载(看门狗优先), 给 Agent 水位验证让出干净窗口
set -u
MYPID=$$
kill_pat() {
  local pat="$1"
  for p in $(pgrep -f "$pat" 2>/dev/null); do
    [ "$p" = "$MYPID" ] && continue
    [ "$p" = "$PPID" ] && continue
    local cl
    cl=$(tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null)
    case "$cl" in
      *"bash -c"*) continue ;;
      *pgrep*) continue ;;
    esac
    echo "KILL $p :: ${cl:0:120}"
    kill -TERM "$p" 2>/dev/null
  done
}

# 1) 先停看门狗, 否则它会把队列拉起来
kill_pat "watchdog_v2.sh"
sleep 2
# 2) 队列
kill_pat "run_queue_all_v2.sh"
kill_pat "run_queue_all_v2.py"
# 3) 侧翼 agent 脚本与其子进程
kill_pat "run_agent_side.sh"
kill_pat "agent_runner.py"

sleep 3
echo "=== REMAIN ==="
ps aux | grep -E "watchdog_v2|run_queue_all_v2|run_agent_side|agent_runner|sweep_orchestrator|mixed_runner|burst_runner" | grep -v grep || echo "(clean)"
