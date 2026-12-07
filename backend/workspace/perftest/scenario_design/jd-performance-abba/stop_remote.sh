#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
PY="/root/perftest/venv-evalscope/bin/python"
test -f "$HERE/run_state.json"
PID="$($PY -c 'import json,sys; s=json.load(open(sys.argv[1])); print(s.get("pid") or "")' "$HERE/run_state.json")"
test -n "$PID"
test -r "/proc/$PID/cmdline"
CMD="$(tr '\0' ' ' < "/proc/$PID/cmdline")"
case "$CMD" in
  *abba_queue.py*) ;;
  *) echo "拒绝停止身份不匹配进程 pid=$PID" >&2; exit 2 ;;
esac
touch "$HERE/STOP"
kill -TERM "$PID"
echo "已请求ABBA队列安全停止；证据与STOP标记均保留"
