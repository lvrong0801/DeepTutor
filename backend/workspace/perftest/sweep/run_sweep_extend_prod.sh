#!/usr/bin/env bash
set -u
cd "$(dirname "$0")"
unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY all_proxy
export NO_PROXY='*' no_proxy='*'
PY=${PY:-/root/perftest/server_bundle_scenarios/.venv/bin/python}

# 三模型逐模型串行，档间 20s 常规冷却 + 300s 静置；超单key上限的档位自动多 key 分片
for plan in plans/SWEEP-EXTEND-DS-PROD.json plans/SWEEP-EXTEND-GLM-PROD.json plans/SWEEP-EXTEND-KIMI-PROD.json; do
  echo "=== $(date +%T) === $plan ==="  | tee -a run_sweep_extend.log
  $PY sweep_orchestrator.py "$plan" --resume --retry-bad 1 2>&1 | tee -a run_sweep_extend.log
done
