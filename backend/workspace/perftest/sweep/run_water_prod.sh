#!/usr/bin/env bash
# 产能水位复验(30/70/90% × 30min), 串行
set -u
cd "$(dirname "$0")"
unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY all_proxy
export NO_PROXY='*' no_proxy='*'
PY=${PY:-python3}
M="water_manifest_$(date +%Y%m%d_%H%M%S).txt"
echo "=== WATER QUEUE START $(date '+%F %T') ===" | tee -a "$M"
echo "--- plans/WATER-GLM-PROD.json $(date '+%F %T')" | tee -a "$M"
$PY sweep_orchestrator.py plans/WATER-GLM-PROD.json --resume --only-step 2>&1 | tee -a "$M"
echo "=== WATER QUEUE DONE $(date '+%F %T') ===" | tee -a "$M"
