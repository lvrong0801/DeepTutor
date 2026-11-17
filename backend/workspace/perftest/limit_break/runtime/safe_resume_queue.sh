#!/bin/bash
# 仅当同模型旧外层已退出且锁可取得时接管；绝不按时长杀正常压测。
set -uo pipefail
SCOPE=${1:-}
case "$SCOPE" in DS|KIMI|KIMI_PRO) ;; *) echo "need DS/KIMI/KIMI_PRO" >&2; exit 2;; esac
if [ "$(id -u)" -ne 0 ]; then exec sudo -n "$0" "$@"; fi
OUT=${LIMIT_RESULTS_ROOT:-/root/perftest/all_v2/results_limit_break_20261117}
BIN=${LIMIT_BIN_DIR:-/root/perftest/all_v2/bin}
LOG="$OUT/_safe_resume_${SCOPE}.log"
mkdir -p "$OUT"
exec 8>"$OUT/.resume.${SCOPE}.lock"
flock -n 8 || { echo "[$(date +%F\ %T)] duplicate watcher refused" >> "$LOG"; exit 1; }
exec 9>"$OUT/.queue.${SCOPE}.lock"
while ! flock -n 9; do sleep 20; done
flock -u 9
printf '[%s] old outer released lock; recovering complete evidence, not deleting artifacts\n' "$(date +%F\ %T)" >> "$LOG"
export LIMIT_PLANS_ROOT=${LIMIT_PLANS_ROOT:-/root/perftest/all_v2/plans}
export LIMIT_CAPS_FILE="$BIN/caps.json"
PY=/root/perftest/venv-evalscope/bin/python
for FORM in WATER_DS WATER_AGENT; do
  PLAN="$LIMIT_PLANS_ROOT/$SCOPE/S-$SCOPE-$FORM-LIMIT.json"
  mapfile -t TIERS < <(/usr/bin/python3 -c 'import json,sys; print("\n".join(map(str,json.load(open(sys.argv[1]))["tiers"])))' "$PLAN")
  for CONC in "${TIERS[@]}"; do
    if "$PY" "$BIN/recover_completed_tier.py" "$PLAN" "$CONC" "$OUT" --allow-missing-cache --write >> "$OUT/_safe_resume_${SCOPE}_recovery.log" 2>&1; then
      printf '[%s] validated %s c%s\n' "$(date +%F\ %T)" "$FORM" "$CONC" >> "$LOG"
    elif "$PY" "$BIN/recover_completed_tier.py" "$PLAN" "$CONC" "$OUT" --verify-incomplete >> "$OUT/_safe_resume_${SCOPE}_recovery.log" 2>&1; then
      printf '[%s] next tier is truly absent: %s c%s; handoff to fixed outer\n' "$(date +%F\ %T)" "$FORM" "$CONC" >> "$LOG"
      exec bash "$BIN/limit_break_run.sh" "$SCOPE" >> "$OUT/_queue_${SCOPE}_safe_resume.log" 2>&1
    else
      printf '[%s] existing evidence failed recovery: %s c%s; stop without overwriting\n' "$(date +%F\ %T)" "$FORM" "$CONC" >> "$LOG"
      exit 1
    fi
  done
done
printf '[%s] all planned tiers passed; starting fixed outer\n' "$(date +%F\ %T)" >> "$LOG"
exec bash "$BIN/limit_break_run.sh" "$SCOPE" >> "$OUT/_queue_${SCOPE}_safe_resume.log" 2>&1
