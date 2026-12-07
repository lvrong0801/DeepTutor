#!/bin/bash
# 仅用于 Agent 验收期间的独立数据集恢复；公共锁阻止同范围双队列。
set -euo pipefail
export LIMIT_FORMS="WATER_DS"
BASE_PLANS=/root/perftest/all_v2/plans
MODEL_SCOPE=${1:?DS|KIMI|KIMI_PRO}
case "$MODEL_SCOPE" in DS|KIMI|KIMI_PRO) ;; *) exit 2;; esac
OUT=${LIMIT_RESULTS_ROOT:-/root/perftest/all_v2/results_limit_break_20261117}
PLAN="$BASE_PLANS/$MODEL_SCOPE/S-$MODEL_SCOPE-WATER_DS-LIMIT.json"
exec bash /root/perftest/all_v2/bin/limit_break_run.sh "$MODEL_SCOPE"
