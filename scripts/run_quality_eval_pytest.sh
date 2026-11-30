#!/usr/bin/env bash
# quality_eval pytest 运行入口。沙箱 Windows 必须走这里设环境变量，
# 否则 pytest_asyncio 进程启动时就会撞 tempfile.gettempdir 失败。

set -euo pipefail

PROJ_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PIPRUN="$PROJ_ROOT/.tmp/piprun"
mkdir -p "$PIPRUN"

export TMPDIR="$PIPRUN" TEMP="$PIPRUN" TMP="$PIPRUN"
export PYTHONIOENCODING=utf-8

cd "$PROJ_ROOT"

PYTEST_ARGS=("$@")
if [ ${#PYTEST_ARGS[@]} -eq 0 ]; then
    PYTEST_ARGS=(tests/testlab_backend/test_quality_eval_smoke.py -xvs)
fi

exec .venv/Scripts/python.exe -E -X utf8 -m pytest "${PYTEST_ARGS[@]}"
