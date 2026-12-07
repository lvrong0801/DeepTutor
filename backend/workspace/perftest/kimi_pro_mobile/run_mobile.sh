#!/usr/bin/env bash
# 阿里云压测机入口。Windows本地不得运行此脚本。
set -euo pipefail
ROOT=/root/perftest/mobile_perf
PY=/root/perftest/venv-evalscope/bin/python
if [ "$(uname -s)" != "Linux" ]; then
  echo "拒绝从非Linux压测机发起" >&2
  exit 2
fi
COMMAND="${1:-all}"
if [ "$COMMAND" = "config" ]; then
  exec "$PY" "$ROOT/bin/runner.py" --list-config
elif [ "$COMMAND" = "test" ]; then
  exec "$PY" "$ROOT/bin/offline_test.py"
elif [ "$COMMAND" = "calibrate" ]; then
  exec "$PY" "$ROOT/bin/calibrate.py" --config "$ROOT/runtime.json" --results-dir "$ROOT/results"
elif [ "$COMMAND" = "all" ]; then
  exec "$PY" "$ROOT/bin/runner.py" --all --config "$ROOT/runtime.json" --results-dir "$ROOT/results"
elif [ "$COMMAND" = "scenario" ]; then
  if [ "$#" -ne 2 ]; then
    echo "用法：run_mobile.sh scenario 1,2,4" >&2
    exit 2
  fi
  exec "$PY" "$ROOT/bin/runner.py" --scenario "$2" --config "$ROOT/runtime.json" --results-dir "$ROOT/results"
else
  echo "仅支持 config/test/calibrate/all/scenario；不会自动启动生产压测" >&2
  exit 2
fi
