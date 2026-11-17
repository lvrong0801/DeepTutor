#!/bin/bash
# LIMIT_BREAK 分模型队列：同模型 数据集 -> Agent，独立锁/状态/日志。
# 用法: sudo -n nohup bash limit_break_run.sh KIMI > .../_queue_KIMI.log 2>&1 &
set -euo pipefail
# 不中断正在执行的 driver；新会话先审查实际 PID、SID 和同端点，获得写锁后才接管外层编排。
PY=${PERF_PYTHON:-/root/perftest/venv-evalscope/bin/python}
BIN_DIR=${LIMIT_BIN_DIR:-/root/perftest/all_v2/bin}
BIN=$BIN_DIR/run_tier.py
BASE_PLANS=/root/perftest/all_v2/plans
OUT=${LIMIT_RESULTS_ROOT:-/root/perftest/all_v2/results_limit_break_20261117}
MODEL_SCOPE="${1:-DS}"
case "$MODEL_SCOPE" in DS|KIMI|KIMI_PRO) ;; *) echo "need DS/KIMI/KIMI_PRO" >&2; exit 2;; esac
PROG=$OUT/_takeover_progress_${MODEL_SCOPE}.log
STATUS_FILE=$OUT/_queue_status_${MODEL_SCOPE}.json
LOCK=$OUT/.queue.${MODEL_SCOPE}.lock
mkdir -p "$OUT"
say() { echo "[$(date +%F\ %T)] $1" >> "$PROG"; }
if [ "$(id -u)" -ne 0 ]; then exec sudo -n "$0" "$@"; fi
exec 9>"$LOCK"
flock -n 9 || { echo "已有本轮队列运行，拒绝重复启动" >&2; exit 1; }
write_status() {
  "$PY" -c 'import json,sys,os; p=sys.argv[1]; j=json.load(open(sys.argv[2])); pp=p+".tmp"; open(pp,"w").write(json.dumps(j,ensure_ascii=False,indent=1)); os.replace(pp,p)' "$STATUS_FILE" /dev/stdin <<< "$1"
}
cleanup() { local RC=$?; write_status "{\"model_scope\":\"$MODEL_SCOPE\",\"pid\":$$,\"final_rc\":$RC,\"finished\":\"$(date --iso-8601=seconds)\"}"; printf '%s %s\n' "pid=$$" "finished=$(date --iso-8601=seconds) rc=$RC" >> "$PROG"; }
remove_dispatch_marker() { [ -n "${DISPATCH_MARKER:-}" ] && rm -f -- "$DISPATCH_MARKER" || true; }
trap 'remove_dispatch_marker; cleanup' EXIT
export LIMIT_PLANS_ROOT="$BASE_PLANS"
export LIMIT_CAPS_FILE="$BIN_DIR/caps.json"
"$PY" "$BIN_DIR/guard_tiers.py" || { echo "guard_tiers FAILED" >&2; exit 1; }
say "guard_tiers OK"
say "limit_break driver start scope=$MODEL_SCOPE"
run_tier() {
  local PLAN_FILE=$1 CONC=$2
  local SID_BASE=$(basename "$PLAN_FILE" .json)
  local OUT_DIR="$OUT/$SID_BASE"
  mkdir -p "$OUT_DIR/logs"
  local RES_FILE="$OUT_DIR/c${CONC}.json" RAW_RESULT REGISTRY
  if [ -f "$OUT_DIR/c${CONC}.k0.json" ]; then RES_FILE="$OUT_DIR/c${CONC}.k0.json"; fi
  if grep -q '"runner": *"agent"' "$PLAN_FILE"; then
    RES_FILE="$OUT_DIR/agent_c${CONC}.json"
  fi
  if "$PY" "$BIN_DIR/repair_token_evidence.py" "$PLAN_FILE" "$RES_FILE" "$OUT" --verify-existing >> "$OUT_DIR/logs/recovery.log" 2>&1; then
    say "skip $SID_BASE c$CONC (validated original/recovered token_v1)"
    return 0
  fi
  # 正常完成但字段过旧的文件先恢复；显式的 driver STOP 不等于执行失败。
  if "$PY" "$BIN_DIR/recover_completed_tier.py" "$PLAN_FILE" "$CONC" "$OUT" --allow-missing-cache --write >> "$OUT_DIR/logs/recovery.log" 2>&1; then
    say "VALID $SID_BASE c$CONC recovered original evidence before restart"
    return 0
  fi
  # 预先存在的非完整现场不能靠重新启动 runner 覆盖。
  "$PY" "$BIN_DIR/recover_completed_tier.py" "$PLAN_FILE" "$CONC" "$OUT" --verify-incomplete >> "$OUT_DIR/logs/recovery.log" 2>&1 || {
    say "STOP $SID_BASE c$CONC 已有未完成证据：先核验，不覆盖不推进"
    return 1
  }
  local t0 t1 count rc=0 DISPATCH_MARKER="$OUT_DIR/c${CONC}.dispatch.json"
  t0=$(date +%s)
  say "run $SID_BASE c$CONC start"
  write_status "$(printf '{"sid":"%s","concurrency":%s,"pid":%s,"started":"%s","status":"running"}' "$SID_BASE" "$CONC" "$$" "$(date --iso-8601=seconds)")"
  rm -f -- "$DISPATCH_MARKER"
  "$PY" "$BIN" "$PLAN_FILE" "$CONC" step > "$OUT_DIR/logs/c${CONC}_$(date +%H%M%S).log" 2>&1 || rc=$?
  t1=$(date +%s)
  say "run $SID_BASE c$CONC done rc=$rc wall=$((t1-t0))s"
  if [ "$rc" -ne 0 ]; then
    "$PY" "$BIN_DIR/recover_completed_tier.py" "$PLAN_FILE" "$CONC" "$OUT" --after-stop >> "$OUT_DIR/logs/recovery.log" 2>&1 ||
      say "STOP $SID_BASE c$CONC rc=$rc：终止标注已写入，但完整性仍失败，禁止推进"
    return 1
  fi
  if ! "$PY" "$BIN_DIR/repair_token_evidence.py" "$PLAN_FILE" "$RES_FILE" "$OUT" --verify-existing >> "$OUT_DIR/logs/recovery.log" 2>&1; then
    say "RECOVER $SID_BASE c$CONC 等待当前执行器退出后再读原始证据"
    "$PY" "$BIN_DIR/recover_completed_tier.py" "$PLAN_FILE" "$CONC" "$OUT" --allow-missing-cache --write >> "$OUT_DIR/logs/recovery.log" 2>&1 || {
      say "STOP $SID_BASE c$CONC 完整性或原始 Token 恢复失败，不自动推进下一档"
      return 1
    }
  fi
  local VERIFIED_COUNT
  VERIFIED_COUNT=$("$PY" "$BIN_DIR/recover_completed_tier.py" "$PLAN_FILE" "$CONC" "$OUT" --allow-missing-cache | "$PY" -c 'import sys,json; print(next(json.loads(x).get("requests", 0) for x in reversed(sys.stdin.read().splitlines()) if x.startswith("{") and "requests" in x))')
  say "VALID $SID_BASE c$CONC steady_completed=$VERIFIED_COUNT"
  write_status "$(printf '{"sid":"%s","concurrency":%s,"pid":%s,"started":"%s","status":"completed","finished":"%s"}' "$SID_BASE" "$CONC" "$$" "$(date --iso-8601=seconds)" "$(date --iso-8601=seconds)")"
  local cooldown; cooldown=$(/usr/bin/python3 -c "import json; print(int(json.load(open('$PLAN_FILE')).get('cooldown') or 0))")
  if [ "$cooldown" -gt 0 ]; then sleep "$cooldown"; fi
}
for PLAN in "$BASE_PLANS/$MODEL_SCOPE/S-$MODEL_SCOPE-WATER_DS-LIMIT.json" "$BASE_PLANS/$MODEL_SCOPE/S-$MODEL_SCOPE-WATER_AGENT-LIMIT.json"; do
  TIERS=$(/usr/bin/python3 -c "import json; print(' '.join(map(str, json.load(open('$PLAN'))['tiers'])))")
  for T in $TIERS; do run_tier "$PLAN" "$T"; done
done
say "LIMIT_ALL_DONE"
