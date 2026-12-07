#!/usr/bin/env bash
set -euo pipefail

fmt_rows() {
  local base="$1"
  [ -d "$base" ] || return 0
  find "$base" -mindepth 1 -maxdepth 1 -type d | sort | while read -r d; do
    size_mb=$(du -x -s -m "$d" | awk '{print $1}')
    mtime=$(stat -c '%y' "$d" | cut -d. -f1)
    has_conc='no'
    if find "$d" -maxdepth 3 -type f \( -name 'c*.json' -o -name 'agent_c*.json' -o -name 'sweep_summary.json' -o -name 'summary.json' -o -name 'flat*.json' \) | read -r _; then
      has_conc='yes'
    fi
    printf "%8dM  %s  conc=%s  %s\n" "$size_mb" "$mtime" "$has_conc" "$d"
  done
}

echo "===> df /root ==="; df -h /root
echo

echo "===> active run dirs (DO NOT TOUCH) ==="
ls -ld /root/perftest/all_v2/bin_peak /root/perftest/all_v2/logs_peak /root/perftest/all_v2/results_ds_glm_peak /root/perftest/all_v2/results_water_v2 2>/dev/null || true
echo

echo "===> all_v2/results ==="
fmt_rows /root/perftest/all_v2/results

echo; echo "===> all_v2/results_ds_glm_peak ==="
fmt_rows /root/perftest/all_v2/results_ds_glm_peak

echo; echo "===> all_v2/results_water_v2 ==="
fmt_rows /root/perftest/all_v2/results_water_v2

echo; echo "===> all_v2/results_water_4t ==="
fmt_rows /root/perftest/all_v2/results_water_4t

echo; echo "===> all_v2/results_smoke_* ==="
for d in /root/perftest/all_v2/results_smoke_*; do [ -d "$d" ] && fmt_rows "$d"; done

echo; echo "===> sweep/results ==="
fmt_rows /root/perftest/sweep/results

echo; echo "===> sweep/results_extend ==="
fmt_rows /root/perftest/sweep/results_extend

echo; echo "===> server_bundle_scenarios ==="
fmt_rows /root/perftest/server_bundle_scenarios
