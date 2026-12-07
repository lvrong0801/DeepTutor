#!/usr/bin/env bash
# 拐点扫荡智能队列(2026-11-03 重建): 遇到服务端 5xx/503 自动换模型, 本轮结束后回头补
# 说明: sweep_orchestrator 退出码 42 = 该模型被推迟(环境被其它压测占用)
set -u
cd "$(dirname "$0")"
unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY all_proxy
export NO_PROXY='*' no_proxy='*'
PY=${PY:-python3}

M="sweep_manifest_smart_$(date +%Y%m%d_%H%M%S).txt"
log() { echo "[$(date '+%F %T')] $*" | tee -a "$M"; }

PLANS="plans/SWEEP-DS-PROD.json plans/SWEEP-GLM-PROD.json plans/SWEEP-KIMI-PROD.json"

log "=== SMART QUEUE START ==="
for round in 1 2 3; do
  log "----- round $round -----"
  deferred=0
  for p in $PLANS; do
    log "run $p"
    $PY sweep_orchestrator.py "$p" --resume --retry-bad 1 2>&1 | tee -a "$M"
    code=${PIPESTATUS[0]}
    if [ "$code" = "42" ]; then
      log "DEFER $p (服务端不健康, 换下一个模型)"
      deferred=$((deferred + 1))
    fi
  done
  if [ "$deferred" = "0" ]; then
    log "round $round 无推迟模型, 队列结束"
    break
  fi
  log "round $round 有 $deferred 个模型被推迟, 等待 180s 后进入下一轮"
  sleep 180
done
log "=== SMART QUEUE DONE ==="
