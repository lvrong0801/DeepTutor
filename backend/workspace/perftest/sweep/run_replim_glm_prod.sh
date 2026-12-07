#!/usr/bin/env bash
# GLM 限流自激「多 key 原始条件回归复现」—— 研发修复验证专用
# 用途: 与 2026-11-04 故障时一致的执行条件（20s 短冷却、无静置、256→480 连扫），
#       通过 3 key 分片打到总并发 352-480，验证总并发路径上限流自激是否仍复现。
# 背景: 2026-11-04 17:42 网关新增单 key 256 并发硬限制（很可能即研发"优化"的实际内容）。
#       单 key 路径的堆积已被硬限封死；若自激根因（网关队列/限流计数）未修，
#       多 key 合计总并发 352+ 时仍应复现。
# 判定: 352/384/416 三档错误率 → 0% = 已修复(可回填主报告"-"档位)；
#       仍 74%-92% = 未修复(数据交研发)；介于两者之间 = 部分改善(需 EXTEND 静置版对照)。
# 用法: cd /root/perftest/sweep && bash run_replim_glm_prod.sh
set -u
cd "$(dirname "$0")"
unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY all_proxy
export NO_PROXY='*' no_proxy='*'
PY=${PY:-/root/perftest/server_bundle_scenarios/.venv/bin/python}

echo "=== $(date +%T) GLM-REGLIM start (多key总并发: 20s 冷却, 无静置, 256-480) ===" | tee -a run_replim_glm.log
$PY sweep_orchestrator.py plans/SWEEP-REGLIM-GLM-PROD.json --resume --retry-bad 1 2>&1 | tee -a run_replim_glm.log
echo "=== $(date +%T) GLM-REGLIM done ===" | tee -a run_replim_glm.log
