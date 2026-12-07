#!/usr/bin/env bash
# 压测机历史垃圾清理(2026-11-08) 保留浓缩件(c*.json/agent_c*.json/summary), 删 trace/原始大库
set -u
FREE_BEFORE=$(df -BG --output=avail /root | tail -1 | tr -d 'G ')
echo "[disk_clean] free before: ${FREE_BEFORE}G"

total_freed_mb=0

# ---------- 1. all_v2/results/<run>/evalscope 整目录 (浓缩件在 run 顶层,不受影响) ----------
for d in /root/perftest/all_v2/results/*/ ; do
  run="${d%/}"
  case "$run" in
    *results_ds_glm_peak*|*results_water_v2*|*results_water_4t*|*results_smoke*) echo "[SKIP active] $run"; continue;;
  esac
  eva="$run/evalscope"
  if [ -d "$eva" ]; then
    sz=$(du -x -s -m "$eva" 2>/dev/null | awk '{print $1}')
    rm -rf "$eva"
    echo "[rm evalscope] $run  freed ${sz}M"
    total_freed_mb=$((total_freed_mb + ${sz:-0}))
  fi
done

# ---------- 2. sweep/results, sweep/results_extend 下 evalscope ----------
for base in /root/perftest/sweep/results /root/perftest/sweep/results_extend; do
  for d in "$base"/*/ ; do
    run="${d%/}"
    eva="$run/evalscope"
    if [ -d "$eva" ]; then
      sz=$(du -x -s -m "$eva" 2>/dev/null | awk '{print $1}')
      rm -rf "$eva"
      echo "[rm evalscope] $run  freed ${sz}M"
      total_freed_mb=$((total_freed_mb + ${sz:-0}))
    fi
  done
done

# ---------- 3. server_bundle_scenarios/PS-*/outputs 整目录 (历史冷备, manifest 已落地) ----------
for d in /root/perftest/server_bundle_scenarios/PS-*/ ; do
  run="${d%/}"
  case "$run" in */.venv) echo "[SKIP venv] $run"; continue;; esac
  out="$run/outputs"
  if [ -d "$out" ]; then
    sz=$(du -x -s -m "$out" 2>/dev/null | awk '{print $1}')
    rm -rf "$out"
    echo "[rm PS outputs] $run  freed ${sz}M"
    total_freed_mb=$((total_freed_mb + ${sz:-0}))
  fi
done

# ---------- 4. sweep/__pycache__ ----------
if [ -d /root/perftest/sweep/__pycache__ ]; then
  sz=$(du -x -s -m /root/perftest/sweep/__pycache__ 2>/dev/null | awk '{print $1}')
  rm -rf /root/perftest/sweep/__pycache__
  echo "[rm __pycache__] sweep/__pycache__  freed ${sz}M"
  total_freed_mb=$((total_freed_mb + ${sz:-0}))
fi

FREE_AFTER=$(df -BG --output=avail /root | tail -1 | tr -d 'G ')
echo "[disk_clean] freed total: $((FREE_AFTER - FREE_BEFORE))G (du-accounted: $((total_freed_mb/1024))G)"
echo "[disk_clean] free after: ${FREE_AFTER}G"
df -h /root
