#!/bin/bash
# LIMIT_BREAK 分模型队列：同模型 数据集 -> Agent，独立锁/状态/日志。
# 用法: sudo -n nohup bash limit_break_run.sh KIMI > .../_queue_KIMI.log 2>&1 &
set -euo pipefail
# 不中断正在执行的 driver；新会话先审查实际 PID、SID 和同端点，获得写锁后才接管外层编排。
# 暂停开关只可在当前档证据验收后评估，绝不杀正在运行的 tier/agent。
PY=${PERF_PYTHON:-/root/perftest/venv-evalscope/bin/python}
BIN_DIR=${LIMIT_BIN_DIR:-/root/perftest/all_v2/bin_kimi_pro_fixed_io_20261123}
BIN=${LIMIT_DISPATCH_BIN:-$BIN_DIR/run_tier.py}
# Optional optimization for this isolated fixed-IO runner; recovery remains authoritative.
if [ -f "$BIN_DIR/isolated_runner.py" ] && grep -q '"exploration_mode": "capacity_scan"' "${BASE_PLANS}/${MODEL_SCOPE}/S-${MODEL_SCOPE}-WATER_DS-LIMIT.json"; then
  exec "$PY" "$BIN_DIR/isolated_queue.py" "$MODEL_SCOPE" "$BIN_DIR" "$BASE_PLANS" "$OUT"
fi
BASE_PLANS=${LIMIT_PLANS_ROOT:-/root/perftest/all_v2/plans_kimi_pro_fixed_io_20261123}
OUT=${LIMIT_RESULTS_ROOT:-/root/perftest/all_v2/results_kimi_pro_fixed_io_20261123}
MODEL_SCOPE="${1:-DS}"
case "$MODEL_SCOPE" in DS|KIMI|KIMI_PRO) ;; *) echo "need DS/KIMI/KIMI_PRO" >&2; exit 2;; esac
PROG=$OUT/_takeover_progress_${MODEL_SCOPE}.log
# A reverify is issued by the outer queue; any independently supplied environment
# would conceal an untracked retry, so it is cleared before the lock is acquired.
unset CAPACITY_REVERIFY_ROOT
REVERIFY_MODE=0
if [ "${2:-}" = "--reverify" ] && [ "$#" -eq 3 ]; then
  REVERIFY_MODE=1
  REVERIFY_PLAN=$3
elif [ "$#" -ne 1 ]; then
  echo "need MODEL, or MODEL --reverify issued-execution_plan.json" >&2
  exit 2
fi
STATUS_FILE=$OUT/_queue_status_${MODEL_SCOPE}.json
LOCK=$OUT/.queue.${MODEL_SCOPE}.lock
PAUSE_FILE=$OUT/.pause_after_current.${MODEL_SCOPE}
# 默认无暂停标记；部署后任何新调度都先检查标记，已过点不再发下一档。
mkdir -p "$OUT"
say() { echo "[$(date +%F\ %T)] $1" >> "$PROG"; }
if [ "$(id -u)" -ne 0 ]; then exec sudo -n "$0" "$@"; fi
exec 9>"$LOCK"
flock -n 9 || { echo "已有本轮队列运行，拒绝重复启动" >&2; exit 1; }
write_status() {
  "$PY" -c 'import json,sys,os; p=sys.argv[1]; j=json.load(open(sys.argv[2])); pp=p+".tmp"; open(pp,"w").write(json.dumps(j,ensure_ascii=False,indent=1)); os.replace(pp,p)' "$STATUS_FILE" /dev/stdin <<< "$1"
}
say() {
  local TEXT="$1"
  if [ "${LIMIT_ISOLATED_GATE_PROBE:-}" = "1" ]; then printf 'ISOLATED_GATE %s\n' "$TEXT"; fi
  echo "[$(date +%F\ %T)] $TEXT" >> "$PROG"
}
cleanup() { local RC=$?; write_status "{\"model_scope\":\"$MODEL_SCOPE\",\"pid\":$$,\"final_rc\":$RC,\"finished\":\"$(date --iso-8601=seconds)\"}"; printf '%s %s\n' "pid=$$" "finished=$(date --iso-8601=seconds) rc=$RC" >> "$PROG"; }
remove_dispatch_marker() { [ -n "${DISPATCH_MARKER:-}" ] && rm -f -- "$DISPATCH_MARKER" || true; }
remove_dispatch_receipt() {
  # A live-issued rerun receipt belongs to run_tier.py's validation and atomic
  # publication boundary. The outer queue must not delete it before dispatch.
  [ "${RETAIN_RERUN_REGISTRY:-0}" -eq 0 ] && [ -n "${DISPATCH_RECEIPT:-}" ] && rm -f -- "$DISPATCH_RECEIPT" "$DISPATCH_RECEIPT.pending" || true
}
trap 'remove_dispatch_receipt; remove_dispatch_marker; cleanup' EXIT
# 真实外层自身从首步起即绑定持锁 PID；签发发生在任意 worker 之前。
export TIER_QUEUE_PID="$$"
export LIMIT_RESULTS_ROOT="$OUT"
export LIMIT_PLANS_ROOT="$BASE_PLANS"
export LIMIT_CAPS_FILE="$BIN_DIR/caps.json"
if [ "$REVERIFY_MODE" -eq 1 ]; then
  "$PY" "$BIN_DIR/guard_tiers.py" --plan-file "$REVERIFY_PLAN" || { echo "isolated execution plan guard FAILED" >&2; exit 1; }
  CAPACITY_REVERIFY_ROOT=$(dirname "$(readlink -f "$REVERIFY_PLAN")")
  case "$CAPACITY_REVERIFY_ROOT" in
    "$OUT"/reverification_c*) ;;
    *) echo "issued reverify root must be below this model result root" >&2; exit 1 ;;
  esac
  export CAPACITY_REVERIFY_ROOT
else
  "$PY" "$BIN_DIR/guard_tiers.py" || { echo "guard_tiers FAILED" >&2; exit 1; }
fi
say "guard_tiers OK"
say "limit_break driver start scope=$MODEL_SCOPE"
run_tier() {
  local PLAN_FILE=$1 CONC=$2
  local SID_BASE
  SID_BASE=$(/usr/bin/python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["sid"])' "$PLAN_FILE")
  local EFFECTIVE_ROOT="$OUT"
  if [ -n "${CAPACITY_REVERIFY_ROOT:-}" ]; then
    case "$PLAN_FILE" in
      "$OUT"/reverification_c*/execution_plan.json)
        EFFECTIVE_ROOT=$(dirname "$PLAN_FILE")
        [ "$EFFECTIVE_ROOT" = "$CAPACITY_REVERIFY_ROOT" ] || {
          say "STOP $SID_BASE c$CONC 复验根与本次授权不一致"; return 1;
        }
        ;;
      *) say "STOP $SID_BASE c$CONC 未签发计划试图使用复验根"; return 1;;
    esac
  fi
  local OUT_DIR="$EFFECTIVE_ROOT/$SID_BASE"
  mkdir -p "$OUT_DIR/logs"
  local RES_FILE="$OUT_DIR/c${CONC}.json" RAW_RESULT REGISTRY
  if [ -f "$OUT_DIR/c${CONC}.k0.json" ]; then RES_FILE="$OUT_DIR/c${CONC}.k0.json"; fi
  if grep -q '"runner": *"agent"' "$PLAN_FILE"; then
    RES_FILE="$OUT_DIR/agent_c${CONC}.json"
  fi
  if "$PY" "$BIN_DIR/repair_token_evidence.py" "$PLAN_FILE" "$RES_FILE" "$EFFECTIVE_ROOT" --verify-existing >> "$OUT_DIR/logs/recovery.log" 2>&1; then
    say "skip $SID_BASE c$CONC (validated original/recovered token contract)"
    if [ -f "$PAUSE_FILE" ]; then
      return 2
    fi
    return 0
  fi
  # 正常完成但字段过旧的文件先恢复；显式的 driver STOP 不等于执行失败。
  if "$PY" "$BIN_DIR/recover_completed_tier.py" "$PLAN_FILE" "$CONC" "$EFFECTIVE_ROOT" --allow-missing-cache --write >> "$OUT_DIR/logs/recovery.log" 2>&1; then
    say "VALID $SID_BASE c$CONC recovered original evidence before restart"
    return 0
  fi
  # 预先存在的非完整现场不能靠重新启动 runner 覆盖。
  "$PY" "$BIN_DIR/recover_completed_tier.py" "$PLAN_FILE" "$CONC" "$EFFECTIVE_ROOT" --verify-incomplete >> "$OUT_DIR/logs/recovery.log" 2>&1 || {
    say "STOP $SID_BASE c$CONC 已有未完成证据：先核验，不覆盖不推进"
    return 1
  }
  if [ "$SID_BASE" = "S-DS-WATER_DS-LIMIT" ] && [ "$CONC" -eq 512 ] && "$PY" -c 'import json,sys; sys.exit("rerun_evidence" not in json.load(open(sys.argv[1])))' "$PLAN_FILE"; then
    local RERUN_RECEIPT="$OUT_DIR/.c${CONC}.dispatcher.ready"
    if [ -e "$RERUN_RECEIPT" ] || [ -e "$RERUN_RECEIPT.pending" ] ||
        [ -e "$OUT_DIR/c${CONC}.dispatch_rerun.json" ] || [ -e "$OUT_DIR/c${CONC}.dispatch.json" ]; then
      say "STOP $SID_BASE c$CONC 已有签发或分发残留，禁止复用或重复发车"
      return 1
    fi
    [ "$TIER_QUEUE_PID" = "$$" ] || { say "STOP $SID_BASE c$CONC 外层 PID 未绑定，拒绝签发"; return 1; }
    export TIER_DISPATCH_RECEIPT="$RERUN_RECEIPT"
    # 签发成功后仍须绑定本次实际回执路径。pending 在分发登记前写清，
    # 正式 ready 仅由通过全部核验的分发器原子发布，不把占位文本当凭证。
    [ ! -e "$RERUN_RECEIPT" ] && [ ! -e "$RERUN_RECEIPT.pending" ] || {
      say "STOP $SID_BASE c$CONC 回执或待定残留已存在，拒绝覆盖"
      return 1
    }
    "$PY" "$BIN_DIR/authorize_archived_c512_rerun.py" "$PLAN_FILE" "$OUT" --issue-queue-plan || {
      say "STOP $SID_BASE c$CONC 真实重跑授权生成失败，拒绝发车"
      return 1
    }
    printf 'queue-pid-verified\n' > "$RERUN_RECEIPT.pending"
    # 防重放登记和普通分片映射属永久执行证据，不由 EXIT trap 清除。
    DISPATCH_MARKER=""
    DISPATCH_RECEIPT="$RERUN_RECEIPT"
    RETAIN_RERUN_REGISTRY=1
  fi
  if [ -f "$PAUSE_FILE" ]; then
    say "PAUSE_BEFORE_NEXT_TIER $SID_BASE c$CONC; no new load launched"
    return 2
  fi
  # c512 签发后进入独立登记保留路径；退出时绝不能把失败分片登记当临时回执删除。
  local t0 t1 count rc=0
  local TIER_EXEC_LOG
  # Log lines are appended; case identity comes from the issued queue evidence.
  DISPATCH_MARKER="$OUT_DIR/c${CONC}.dispatch.json"
  DISPATCH_RECEIPT="$OUT_DIR/.c${CONC}.dispatcher.ready"
  local ARCHIVED_RERUN=0
  local RETAIN_RERUN_REGISTRY=0
  local RERUN_DISPATCH_PROOF="$OUT_DIR/c${CONC}.dispatch_rerun.json"
  if [ "$SID_BASE" = "S-DS-WATER_DS-LIMIT" ] && [ "$CONC" -eq 512 ] && "$PY" -c 'import json,sys; sys.exit("rerun_evidence" not in json.load(open(sys.argv[1])))' "$PLAN_FILE"; then
    ARCHIVED_RERUN=1
    RETAIN_RERUN_REGISTRY=1
  elif [ -e "$OUT_DIR/c${CONC}.dispatch_rerun.json" ] || [ -e "$OUT_DIR/c${CONC}.dispatch_rerun.pending" ] ||
      [ -e "$OUT_DIR/c${CONC}.dispatch.json" ] || [ -e "$OUT_DIR/c${CONC}.dispatch.pending" ] ||
      [ -e "$DISPATCH_RECEIPT" ] || [ -e "$DISPATCH_RECEIPT.pending" ]; then
    say "STOP $SID_BASE c$CONC 未签发 c512 却有回执或执行残留，禁止清理后继续"
    return 1
  fi
  [ "$ARCHIVED_RERUN" -eq 0 ] || [ -e "$DISPATCH_RECEIPT.pending" ] || {
    say "STOP $SID_BASE c$CONC 已签发 pending 缺失，禁止降级独立发车"
    return 1
  }
  # 陷阱在函数动态作用域可见；先清空 local DISPATCH_MARKER 再退出，避免
  # 任意中途错误删除两份真实执行登记。成功补齐时也留下防重放证据。
  [ "$RETAIN_RERUN_REGISTRY" -eq 0 ] || DISPATCH_MARKER=""
  [ "$RETAIN_RERUN_REGISTRY" -eq 0 ] || RERUN_DISPATCH_PROOF=""
  t0=$(date +%s)
  say "run $SID_BASE c$CONC start"
  write_status "$(printf '{"sid":"%s","concurrency":%s,"pid":%s,"started":"%s","status":"running"}' "$SID_BASE" "$CONC" "$$" "$(date --iso-8601=seconds)")"
  export TIER_QUEUE_PID="$$"
  export TIER_DISPATCH_RECEIPT="$DISPATCH_RECEIPT"
  # 仅归档 c512 的已签发待发布回执可以进入下面的实时父队列复核。
  # 普通档保持原清理行为，不能借 pending 绕过既有回执合同。
  if [ "$ARCHIVED_RERUN" -ne 1 ]; then
    rm -f -- "$DISPATCH_MARKER" "$DISPATCH_RECEIPT"
  fi
  if grep -q '"rerun_evidence"' "$PLAN_FILE" && [ "$SID_BASE" = "S-DS-WATER_DS-LIMIT" ] && [ "$CONC" -eq 512 ]; then
    TIER_EXEC_LOG="$OUT_DIR/logs/c${CONC}_$(date +%H%M%S).log"
  else
    TIER_EXEC_LOG="$OUT_DIR/logs/c${CONC}_$(date +%H%M%S).log"
  fi
  # 所有档分发本身已经录下真实 dispatcher/queue PID；只有精确归档重跑
  # 另外必须在下发任何负载前证明直接父外层持有对应 DS 锁。
  if [ "$SID_BASE" = "S-DS-WATER_DS-LIMIT" ] && [ "$CONC" -eq 512 ] && "$PY" -c 'import json,sys; sys.exit("rerun_evidence" not in json.load(open(sys.argv[1])))' "$PLAN_FILE"; then
    TIER_GATE_MARKER=$(printf 'DISPATCH_GATE_BEGIN queue_pid=%s conc=%s' "$$" "$CONC")
    printf '%s\n' "$TIER_GATE_MARKER" >> "$TIER_EXEC_LOG" || rc=$?
    if [ "$rc" -eq 0 ]; then
      PYTHONPATH="$BIN_DIR${PYTHONPATH:+:$PYTHONPATH}" "$PY" -c 'import os; from pathlib import Path; from authorize_archived_c512_rerun import live_ds_queue; live_ds_queue(Path(os.environ["LIMIT_RESULTS_ROOT"]).resolve())' >> "$TIER_EXEC_LOG" 2>&1 || rc=$?
    fi
  fi
  if [ "$rc" -eq 0 ]; then
    "$PY" -c 'import json,os; from pathlib import Path; p=Path(os.environ["TIER_DISPATCH_RECEIPT"]); pending=Path(str(p)+".pending"); is_rerun=p.name==".c512.dispatcher.ready" and pending.is_file(); print(json.dumps({"queue_pid":int(os.environ["TIER_QUEUE_PID"])}),flush=True); target=pending if is_rerun else p; assert not p.exists(); assert is_rerun or not pending.exists(), "非重跑档出现未授权 pending"; assert (target.read_text(encoding="ascii")=="queue-pid-verified\n") if is_rerun else True; target.write_text("ready\n",encoding="ascii") if not is_rerun else None' >> "$TIER_EXEC_LOG" 2>&1 || rc=$?
  fi
  if [ "$rc" -eq 0 ]; then
    "$PY" "$BIN" "$PLAN_FILE" "$CONC" step >> "$TIER_EXEC_LOG" 2>&1 || rc=$?
  fi
  local DISPATCH_LINE
  DISPATCH_LINE=$(grep -m1 -E "^\[dispatch\]\+ sid=${SID_BASE} c${CONC} dispatcher_pid=[0-9]+ queue_pid=$$" "$TIER_EXEC_LOG") || true
  if [ -z "${DISPATCH_LINE:-}" ]; then
    say "STOP $SID_BASE c$CONC 缺实际 dispatcher PID 或 queue PID 原日志映射"
    if [ "$rc" -eq 0 ]; then rc=1; fi
  fi
  if [ -n "${DISPATCH_LINE:-}" ]; then say "${DISPATCH_LINE//+/}"; fi
  unset TIER_DISPATCH_RECEIPT
  remove_dispatch_receipt
  if [ "$RETAIN_RERUN_REGISTRY" -eq 1 ]; then
    rm -f -- "$DISPATCH_RECEIPT" "$DISPATCH_RECEIPT.pending"
  fi
  DISPATCH_RECEIPT=""
  t1=$(date +%s)
  say "run $SID_BASE c$CONC done rc=$rc wall=$((t1-t0))s"
  if [ "$rc" -ne 0 ]; then
    "$PY" "$BIN_DIR/recover_completed_tier.py" "$PLAN_FILE" "$CONC" "$EFFECTIVE_ROOT" --after-stop >> "$OUT_DIR/logs/recovery.log" 2>&1 || {
      say "STOP $SID_BASE c$CONC rc=$rc：终止标注已写入，但完整性仍失败，禁止推进"
    }
    return 1
  fi
  if ! "$PY" "$BIN_DIR/repair_token_evidence.py" "$PLAN_FILE" "$RES_FILE" "$EFFECTIVE_ROOT" --verify-existing >> "$OUT_DIR/logs/recovery.log" 2>&1; then
    say "RECOVER $SID_BASE c$CONC 等待当前执行器退出后再读原始证据"
    "$PY" "$BIN_DIR/recover_completed_tier.py" "$PLAN_FILE" "$CONC" "$EFFECTIVE_ROOT" --allow-missing-cache --write >> "$OUT_DIR/logs/recovery.log" 2>&1 || {
      say "STOP $SID_BASE c$CONC 完整性或原始 Token 恢复失败，不自动推进下一档"
      return 1
    }
  fi
  local VERIFIED_COUNT
  VERIFIED_COUNT=$("$PY" "$BIN_DIR/recover_completed_tier.py" "$PLAN_FILE" "$CONC" "$EFFECTIVE_ROOT" --allow-missing-cache | "$PY" -c 'import sys,json; print(next(json.loads(x).get("requests", 0) for x in reversed(sys.stdin.read().splitlines()) if x.startswith("{") and "requests" in x))')
  say "VALID $SID_BASE c$CONC steady_completed=$VERIFIED_COUNT"
  write_status "$(printf '{"sid":"%s","concurrency":%s,"pid":%s,"started":"%s","status":"completed","finished":"%s"}' "$SID_BASE" "$CONC" "$$" "$(date --iso-8601=seconds)" "$(date --iso-8601=seconds)")"
  if [ -f "$PAUSE_FILE" ]; then
    # 已允许正在运行的进程额外退出子 shell 场景：局 function 可 return，禁止由此清洗下一档。
    say "PAUSE_AFTER_CURRENT $SID_BASE c$CONC; natural tier ended and evidence recovered"
    return 2
  fi
  local cooldown; cooldown=$(/usr/bin/python3 -c "import json; print(int(json.load(open('$PLAN_FILE')).get('cooldown') or 0))")
  if [ "$cooldown" -gt 0 ]; then sleep "$cooldown"; fi
}
if [ "${LIMIT_FORMS:-DATASET_AND_AGENT}" = "WATER_DS" ]; then
  FORM_LIST="WATER_DS"
elif [ "${LIMIT_FORMS:-DATASET_AND_AGENT}" = "WATER_AGENT" ]; then
  FORM_LIST="WATER_AGENT"
else
  FORM_LIST="WATER_DS WATER_AGENT"
fi
if [ "$REVERIFY_MODE" -eq 1 ]; then
  RETRY_CONC=$("$PY" -c 'import json,sys; from pathlib import Path; print(json.loads((Path(sys.argv[1]).parent / "authorization.json").read_text())["concurrency"])' "$REVERIFY_PLAN")
  [[ "$RETRY_CONC" =~ ^[1-9][0-9]*$ ]] || { echo "invalid reverify concurrency" >&2; exit 2; }
  run_tier "$REVERIFY_PLAN" "$RETRY_CONC"
  exit "$?"
fi
for FORM in $FORM_LIST; do
  PLAN="$BASE_PLANS/$MODEL_SCOPE/S-$MODEL_SCOPE-$FORM-LIMIT.json"
  MODE=$(/usr/bin/python3 -c "import json; print(json.load(open('$PLAN')).get('exploration_mode') or '')")
  if [ "$MODE" = "capacity_scan" ]; then
    # Each next step is emitted only after the previous tier's evidence passes
    # the DGX B300 document policy. No hard-coded c200/client label is a wall.
    while true; do
      STATE="$OUT/.capacity_scan.${MODEL_SCOPE}.${FORM}.json"
      NEXT_JSON=""
      NEXT_RC=0
      NEXT_JSON=$("$PY" "$BIN_DIR/capacity_scan_controller.py" next --plan "$PLAN" --state "$STATE") || NEXT_RC=$?
      if [ "$NEXT_RC" -eq 0 ]; then
        T=$("$PY" -c 'import json,sys; d=json.loads(sys.argv[1]); assert d["action"] == "continue"; print(d["conc"])' "$NEXT_JSON")
        [[ "$T" =~ ^[1-9][0-9]*$ ]] || { say "STOP invalid next tier: $T"; exit 2; }
        say "POLICY_NEXT $NEXT_JSON"
        rc=0
        BEFORE_RECORD=0
        BEFORE_JSON=$("$PY" "$BIN_DIR/capacity_scan_controller.py" next --plan "$PLAN" --state "$STATE") || BEFORE_RECORD=$?
        if [ "$BEFORE_RECORD" -eq 0 ]; then
          BEFORE_CONC=$("$PY" -c 'import json,sys; d=json.loads(sys.argv[1]); assert d["action"] == "continue"; print(d["conc"])' "$BEFORE_JSON")
          [ "$BEFORE_CONC" = "$T" ] || { say "STOP state changed before tier record"; exit 2; }
        fi
        run_tier "$PLAN" "$T" || rc=$?
        if [ "$rc" -eq 2 ] && [ -f "$PAUSE_FILE" ]; then
          if [ "$BEFORE_RECORD" -ne 0 ]; then
            say "PAUSED $PLAN c$T; no new tier was issued or recorded"
            exit 0
          fi
          "$PY" "$BIN_DIR/capacity_scan_controller.py" record --plan "$PLAN" --state "$STATE" --conc "$T" || {
            say "POLICY_RECORD_FAILED plan=$PLAN c$T"; exit 2;
          }
          say "PAUSED $PLAN c$T; completed evidence recorded before pause; no next-tier scheduling"
          exit 0
        fi
        if [ "$rc" -ne 0 ]; then exit "$rc"; fi
        "$PY" "$BIN_DIR/capacity_scan_controller.py" record --plan "$PLAN" --state "$STATE" --conc "$T" || {
          say "POLICY_RECORD_FAILED plan=$PLAN c$T"; exit 2;
        }
        continue
      fi
      if [ "$NEXT_RC" -ne 0 ]; then
        if [ "$NEXT_RC" -eq 42 ] || [ "$NEXT_RC" -eq 43 ]; then
          ACTION=$("$PY" -c 'import json,sys; print(json.loads(sys.argv[1])["action"])' "$NEXT_JSON")
          case "$ACTION" in
            capacity_plateau|slo_wall)
              say "POLICY_STOP $NEXT_JSON"
              break
              ;;
            hold_diagnose)
              say "HOLD_DIAGNOSE $NEXT_JSON; original preserved; authorizing exactly one isolated reverify"
              rc=0
              AUTH_JSON=$("$PY" "$BIN_DIR/capacity_scan_controller.py" authorize-reverify --plan "$PLAN" --state "$STATE") || rc=$?
              if [ "$rc" -ne 0 ]; then exit "$rc"; fi
              RETRY_PLAN=$("$PY" -c 'import json,sys; print(json.loads(sys.argv[1])["execution_plan"])' "$AUTH_JSON")
              CAPACITY_REVERIFY_ROOT=$(dirname "$RETRY_PLAN")
              export CAPACITY_REVERIFY_ROOT
              RETRY_CONC=$("$PY" -c 'import json,sys; print(json.loads(sys.argv[1])["conc"])' "$AUTH_JSON")
              run_tier "$RETRY_PLAN" "$RETRY_CONC" || rc=$?
              unset CAPACITY_REVERIFY_ROOT
              if [ "$rc" -ne 0 ]; then exit "$rc"; fi
              "$PY" "$BIN_DIR/capacity_scan_controller.py" record --plan "$PLAN" --state "$STATE" --conc "$RETRY_CONC" --attempt 1 || {
                say "POLICY_REVERIFY_RECORD_FAILED plan=$PLAN c$RETRY_CONC"; exit 2;
              }
              continue
              ;;
            observation_low_confidence)
              say "STOP_LOW_CONFIDENCE $NEXT_JSON; preserve observation only, no repeat-to-pass"
              exit 3
              ;;
            *)
              say "STOP_NOT_MODEL_CAPACITY $NEXT_JSON"
              exit 2
              ;;
          esac
        else
          say "POLICY_ERROR $NEXT_JSON"
          exit "$NEXT_RC"
        fi
      fi
      # Every non-continue policy action above has either explicitly continued
      # the loop after reverify, broken on a certified stop, or exited.
    done
  else
    TIERS=$(/usr/bin/python3 -c "import json; print(' '.join(map(str, json.load(open('$PLAN'))['tiers'])))")
    for T in $TIERS; do
      rc=0
      run_tier "$PLAN" "$T" || rc=$?
      if [ "$rc" -eq 2 ] && [ -f "$PAUSE_FILE" ]; then
        say "PAUSED $PLAN c$T; completed evidence preserved; no next-tier scheduling"
        exit 0
      fi
      if [ "$rc" -ne 0 ]; then
        exit "$rc"
      fi
    done
  fi
done
say "LIMIT_ALL_DONE"
