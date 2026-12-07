#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
exec "${JD_PYTHON:-/root/perftest/venv-evalscope/bin/python}" "$HERE/run.py" "$@"
