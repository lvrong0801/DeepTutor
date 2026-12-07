#!/bin/bash
# 仅当同模型旧外层已退出且锁可取得时接管；绝不按时长杀正常压测。
set -uo pipefail
SCOPE=${1:-}
case "$SCOPE" in DS|KIMI|KIMI_PRO) ;; *) echo "need DS/KIMI/KIMI_PRO" >&2; exit 2;; esac
if [ "$(id -u)" -ne 0 ]; then exec sudo -n "$0" "$@"; fi
OUT=${LIMIT_RESULTS_ROOT:-/root/perftest/all_v2/results_limit_break_20261117}
BIN=${LIMIT_BIN_DIR:-/root/perftest/all_v2/bin}
LOG="$OUT/_safe_resume_${SCOPE}.log"
case "${LIMIT_FORMS:-both}" in
  dataset|WATER_DS) LIMIT_FORMS="WATER_DS" ;;
  agent|WATER_AGENT) LIMIT_FORMS="WATER_AGENT" ;;
  both|DATASET_AND_AGENT) LIMIT_FORMS="both" ;;
  *) echo "LIMIT_FORMS must be dataset/agent/both" >&2; exit 2 ;;
esac
export LIMIT_FORMS
mkdir -p "$OUT"
exec 8>"$OUT/.resume.${SCOPE}.lock"
flock -n 8 || { echo "[$(date +%F\ %T)] duplicate watcher refused" >> "$LOG"; exit 1; }
exec 9>"$OUT/.queue.${SCOPE}.lock"
while ! flock -n 9; do sleep 20; done
flock -u 9
PAUSE_FILE="$OUT/.pause_after_current.${SCOPE}"
if [ -f "$PAUSE_FILE" ]; then
  if [ "${LIMIT_RESUME_AFTER_PAUSE:-}" != "1" ]; then
    # 定时接管到此退出即可：当前外层仍会完整收尾，不把暂停变成额外繁忙核验。
    printf '[%s] pause marker retained: refuse automatic takeover; explicit evening resume required\n' "$(date +%F\ %T)" >> "$LOG"
    exit 0
  fi
  # 只在同模型外层退出、队列锁已获得之后处理显式晚间恢复；不触碰活动档。
  rm -f -- "$PAUSE_FILE"
  printf '[%s] explicit resume accepted after old outer released its lock\n' "$(date +%F\ %T)" >> "$LOG"
fi
printf '[%s] old outer released lock; recovering complete evidence, not deleting artifacts\n' "$(date +%F\ %T)" >> "$LOG"
export LIMIT_PLANS_ROOT=${LIMIT_PLANS_ROOT:-/root/perftest/all_v2/plans}
export LIMIT_CAPS_FILE="$BIN/caps.json"
PY=/root/perftest/venv-evalscope/bin/python
if [ "$LIMIT_FORMS" = both ]; then FORMS="WATER_DS WATER_AGENT"; else FORMS="$LIMIT_FORMS"; fi
for FORM in $FORMS; do
  PLAN="$LIMIT_PLANS_ROOT/$SCOPE/S-$SCOPE-$FORM-LIMIT.json"
  mapfile -t TIERS < <(/usr/bin/python3 -c 'import json,sys; print("\n".join(map(str,json.load(open(sys.argv[1]))["tiers"])))' "$PLAN")
  for CONC in "${TIERS[@]}"; do
    if [ "$SCOPE" = KIMI_PRO ] && [ "$FORM" = WATER_DS ] && [ "$CONC" = 200 ]; then
      printf '[%s] interrupted c200 is archived separately; restart requires full 180+1800s evidence\n' "$(date +%F\ %T)" >> "$LOG"
      if [ "$LIMIT_FORMS" = WATER_DS ]; then LIMIT_FORMS=WATER_DS bash "$BIN/limit_break_run.sh" "$SCOPE" >> "$OUT/_queue_${SCOPE}_safe_resume.log" 2>&1; exit $?; fi
      exec bash "$BIN/limit_break_run.sh" "$SCOPE" >> "$OUT/_queue_${SCOPE}_safe_resume.log" 2>&1
    fi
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
