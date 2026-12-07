#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
PY="/root/perftest/venv-evalscope/bin/python"
test -x "$PY"
test -f "$HERE/run_contract.json"
test ! -e "$HERE/STOP"
if test -f "$HERE/run_state.json"; then
  EXISTING="$($PY -c 'import json,sys; s=json.load(open(sys.argv[1])); print(s.get("pid") if s.get("status") in ("running","preparing") else "")' "$HERE/run_state.json")"
  if test -n "$EXISTING" && test -r "/proc/$EXISTING/cmdline"; then
    CMD="$(tr '\0' ' ' < "/proc/$EXISTING/cmdline")"
    case "$CMD" in
      *run_queue.py*) echo "京东队列已在运行 pid=$EXISTING"; exit 0 ;;
    esac
  fi
  RESUME="--resume"
else
  RESUME=""
fi
nohup env JD_RUN_REMOTE=1 "$PY" "$HERE/run_queue.py" --root "$HERE" $RESUME >> "$HERE/queue.out" 2>&1 < /dev/null &
PID=$!
echo "$PID" > "$HERE/launcher.pid"
echo "京东性能基线队列已启动 pid=$PID root=$HERE"
