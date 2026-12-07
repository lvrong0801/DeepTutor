#!/usr/bin/env bash
# 串行: 模型×档位 30/70/90%×30min(Agent 调用形态)
set -u
cd "$(dirname "$0")"
unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY all_proxy
export NO_PROXY='*' no_proxy='*'
PY=${PY:-python3}
LOG="agent_water_$(date +%Y%m%d_%H%M%S).out"
echo "=== AGENT WATER QUEUE START $(date '+%F %T') ===" | tee -a "$LOG"
echo "--- GLM_AGENT_WATER_PROD c=67 $(date '+%F %T')" | tee -a "$LOG"
$PY run_tier.py plans/GLM_AGENT_WATER_PROD.json 67 2>&1 | tee -a "$LOG"
sleep 90
echo "--- GLM_AGENT_WATER_PROD c=157 $(date '+%F %T')" | tee -a "$LOG"
$PY run_tier.py plans/GLM_AGENT_WATER_PROD.json 157 2>&1 | tee -a "$LOG"
sleep 90
echo "--- GLM_AGENT_WATER_PROD c=202 $(date '+%F %T')" | tee -a "$LOG"
$PY run_tier.py plans/GLM_AGENT_WATER_PROD.json 202 2>&1 | tee -a "$LOG"
sleep 90
echo "--- KIMI_AGENT_WATER_PROD c=29 $(date '+%F %T')" | tee -a "$LOG"
$PY run_tier.py plans/KIMI_AGENT_WATER_PROD.json 29 2>&1 | tee -a "$LOG"
sleep 90
echo "--- KIMI_AGENT_WATER_PROD c=67 $(date '+%F %T')" | tee -a "$LOG"
$PY run_tier.py plans/KIMI_AGENT_WATER_PROD.json 67 2>&1 | tee -a "$LOG"
sleep 90
echo "--- KIMI_AGENT_WATER_PROD c=86 $(date '+%F %T')" | tee -a "$LOG"
$PY run_tier.py plans/KIMI_AGENT_WATER_PROD.json 86 2>&1 | tee -a "$LOG"
sleep 90
echo "=== AGENT WATER QUEUE DONE $(date '+%F %T') ===" | tee -a "$LOG"
