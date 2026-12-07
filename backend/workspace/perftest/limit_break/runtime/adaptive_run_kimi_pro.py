#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""KIMI_PRO (Kimi-K3.1-Pro) 首测自适应阶梯压测 driver

与 adaptive_run.py (三模型 V2) 的差异:
1. 只跑 KIMI_PRO 两形态 (plans/KIMI_PRO/S-KIMI_PRO-WATER_{DS,AGENT}-LIMIT.json)
2. 档位推进: seed=[1,2,4,8,16,32,64,128] (c1 起步翻倍), seed 跑完后 +32/档
3. 低并发档 (c<=16) 窗口缩短 900s→600s (单流基线性质, 3000 请求样本本就达不到,
   900s 大半在等单请求返回)
4. 结果目录独立 /root/perftest/all_v2/results_limit_break_kimi_pro/
   状态文件 _adaptive_state_kimi_pro.json, 三模型 V2 的状态文件不影响
5. stuck / abort 判据沿用 V2 钦定值 (见 README.md / plans/*/stuck_rule)
6. 单 key (K1): 首测先把"模型真实产能"测出来; 若撞配额顶先于撞模型墙,
   flat.grafana 里 queue_reqs 高 / gen_tok_s 低 / error 全 502 会从面板直接看出,
   那时再增发 key 做并联即可, 不在本次 driver 改架构

用法 (压测机上):
    nohup python3 adaptive_run_kimi_pro.py \
        > /root/perftest/all_v2/results_limit_break_kimi_pro/_adaptive.log 2>&1 &
断点续跑: 直接重跑同一命令即可, 状态文件会跳过已跑档
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

R_BIN = Path("/root/perftest/all_v2/bin")
R_PLANS = Path("/root/perftest/all_v2/plans")
R_RESULTS = Path("/root/perftest/all_v2/results_limit_break_kimi_pro")
STATE_FILE = R_RESULTS / "_adaptive_state_kimi_pro.json"
QUEUE_LOG = R_RESULTS / "_adaptive.log"
ABORT_FILE = R_RESULTS / "_ABORTED"

PY = "/root/perftest/venv-evalscope/bin/python"
TIER_RUNNER = R_BIN / "tier_runner.py"

# 紧急停止阈值 (与 V2 相同, 2026-11-09 钦定)
ABORT_ERROR_RATE = 80.0
ABORT_TTFT_P99_MS = 60000.0

PLAN_ORDER = [("KIMI_PRO", "WATER_DS"), ("KIMI_PRO", "WATER_AGENT")]


def log(msg: str) -> None:
    line = f"[{time.strftime('%F %T')}] {msg}"
    print(line, flush=True)
    try:
        with open(QUEUE_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def load_plan(mk: str, kind: str) -> dict:
    sid = f"S-{mk}-{kind}-LIMIT"
    p = R_PLANS / mk / f"{sid}.json"
    return json.loads(p.read_text(encoding="utf-8"))


def load_state() -> dict:
    if STATE_FILE.is_file():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    return {"plans": {}}


def save_state(state: dict) -> None:
    R_RESULTS.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=1),
                          encoding="utf-8")


def run_tier(plan: dict, conc: int) -> int:
    env = dict(os.environ)
    env["TIER_KEY_IDX"] = "0"
    # 低并发档窗口覆盖: c<=16 → 600s (单流基线性质)
    low_max = int(plan.get("tier_duration_low_max_conc") or 0)
    plan = dict(plan)
    if low_max and conc <= low_max:
        plan["duration"] = int(plan.get("tier_duration_low") or plan.get("duration") or 900)
    tier_plan = R_RESULTS / f".tier_plan_c{conc}.json"
    tier_plan.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    cmd = [PY, str(TIER_RUNNER), str(tier_plan), str(conc)]
    log(f"    [spawn] {' '.join(cmd)}  (dur={plan.get('duration')}s)")
    t0 = time.time()
    rc = subprocess.run(cmd, env=env, cwd=str(R_BIN)).returncode
    log(f"    [done] rc={rc}  wall={time.time()-t0:.0f}s")
    try:
        tier_plan.unlink()
    except OSError:
        pass
    return rc


def read_flat(sid: str, conc: int) -> dict | None:
    p = R_RESULTS / sid / f"c{conc}.json"
    if not p.is_file():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d.get("flat") or {}
    except (OSError, json.JSONDecodeError):
        return None


def judge_abort(flat: dict) -> tuple[bool, str]:
    err = flat.get("error_rate") or 0
    ttft_p99 = flat.get("ttft_p99_ms") or 0
    if err > ABORT_ERROR_RATE and ttft_p99 > ABORT_TTFT_P99_MS:
        return True, (f"error_rate={err:.1f}%>{ABORT_ERROR_RATE}% AND "
                      f"ttft_p99={ttft_p99:.0f}ms>{ABORT_TTFT_P99_MS}ms")
    return False, ""


def trigger_abort(sid: str, conc: int, reason: str) -> None:
    ABORT_FILE.write_text(json.dumps({
        "at": time.strftime("%F %T"),
        "epoch": time.time(),
        "sid": sid, "conc": conc, "reason": reason,
    }, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    log(f"[!!! ABORT !!!] {sid} c{conc}: {reason} — driver 全局退出, 见 {ABORT_FILE}")


def judge_stuck(stuck_rule: dict, history: list[dict]) -> tuple[bool, str]:
    if len(history) < stuck_rule["consecutive"]:
        return False, ""
    recent = history[0]
    reasons = []
    if (recent.get("error_rate") or 0) > stuck_rule["error_rate_pct"]:
        reasons.append(f"error_rate={recent['error_rate']}%>{stuck_rule['error_rate_pct']}%")
    if (recent.get("ttft_p99_ms") or 0) > stuck_rule["ttft_p99_ms"]:
        reasons.append(f"ttft_p99={recent['ttft_p99_ms']}ms>{stuck_rule['ttft_p99_ms']}ms")
    if len(history) >= 2:
        prev_rps = history[1].get("rps") or 0
        curr_rps = recent.get("rps") or 0
        if prev_rps > 0 and curr_rps < prev_rps * (1 - stuck_rule["rps_drop_ratio"]):
            reasons.append(f"rps {prev_rps}→{curr_rps} 跌{(1-curr_rps/prev_rps)*100:.0f}%"
                           f">{stuck_rule['rps_drop_ratio']*100:.0f}%")
    return (len(reasons) > 0), "; ".join(reasons)


def next_tier(seed: list[int], completed: list[int], step: int) -> int | None:
    """档位推进规则: 先把 seed 完成, 之后按 step 递进. 返回 None = 已有结果无法续跑."""
    if not completed:
        return seed[0] if seed else None
    # 未跑完的 seed 里最小的一档
    pending = [c for c in seed if c not in completed]
    if pending:
        return min(pending)
    return max(completed) + step


def run_plan(mk: str, kind: str, state: dict) -> str:
    plan = load_plan(mk, kind)
    sid = plan["sid"]
    pstate = state["plans"].setdefault(sid, {
        "stuck": False, "stuck_reason": "",
        "history": [], "completed_tiers": [], "current_conc": None,
    })
    if pstate["stuck"]:
        log(f"== {sid} 已 stuck ({pstate['stuck_reason']}), 跳过")
        return "STUCK"

    seed = plan.get("seed_tiers") or plan.get("tiers") or []
    step = int(plan.get("step") or 32)
    cooldown = int(plan.get("cooldown") or 30)
    sr = plan.get("stuck_rule") or {}
    log(f"\n== {sid} 起跑  seed={seed}  step={step}  starting_step={plan.get('starting_step')}")
    log(f"   stuck_rule={sr}")

    while True:
        nxt = next_tier(list(seed), list(pstate["completed_tiers"]), step)
        if nxt is None:
            log(f"== {sid} 无下档, 完成")
            return "DONE"
        pstate["current_conc"] = nxt
        save_state(state)
        log(f"  [tier] c{nxt}  begin")
        rc = run_tier(plan, nxt)
        flat = read_flat(sid, nxt)
        if flat is None:
            log(f"  [tier] c{nxt}  rc={rc} flat=None (evalscope 挂)")
            flat = {"error_rate": 100.0, "rps": 0, "ttft_p99_ms": None}

        stuck, reason = judge_stuck(sr, [dict(flat, conc=nxt)] + pstate["history"])
        pstate["history"].insert(0, dict(flat, conc=nxt, judge=reason))
        pstate["history"] = pstate["history"][:10]
        pstate["completed_tiers"].append(nxt)
        save_state(state)

        abort, areason = judge_abort(flat)
        if abort:
            trigger_abort(sid, nxt, areason)
            pstate["stuck"] = True
            pstate["stuck_reason"] = f"c{nxt}: ABORT ({areason})"
            save_state(state)
            return "ABORT"
        if stuck:
            pstate["stuck"] = True
            pstate["stuck_reason"] = f"c{nxt}: {reason}"
            log(f"  [STUCK] {sid} @ c{nxt}  reason={reason}")
            save_state(state)
            return "STUCK"
        log(f"  [tier] c{nxt}  ok  err={flat.get('error_rate')}% "
            f"rps={flat.get('rps')} ttft_p99={flat.get('ttft_p99_ms')}ms")
        time.sleep(cooldown)


def main() -> None:
    R_RESULTS.mkdir(parents=True, exist_ok=True)
    if ABORT_FILE.is_file():
        log(f"[main] 检测到 {ABORT_FILE}, ABORT 未重置, 拒绝起跑. 确认后先 rm")
        sys.exit(3)
    state = load_state()
    log("=" * 60)
    log("KIMI_PRO 首测 adaptive_run 起跑 (Kimi-K3.1-Pro)")
    log(f"STATE_FILE: {STATE_FILE}")
    log(f"结果根:   {R_RESULTS}")
    log(f"ABORT 阈值: err>{ABORT_ERROR_RATE}% AND ttft_p99>{ABORT_TTFT_P99_MS}ms (双触发)")
    log("=" * 60)
    abort_hit = False
    for mk, kind in PLAN_ORDER:
        try:
            rc = run_plan(mk, kind, state)
            if rc == "ABORT":
                abort_hit = True
                break
        except Exception as e:
            log(f"!!! {mk}-{kind} 异常: {type(e).__name__}: {e}")
            import traceback
            log(traceback.format_exc())
    log("=" * 60)
    log("全部 plan 中断 (ABORT)" if abort_hit else "全部 plan 跑完 / stuck")
    n_stuck = sum(1 for p in state["plans"].values() if p.get("stuck"))
    log(f"  stuck 数: {n_stuck}/{len(state['plans'])}")
    log("=" * 60)
    sys.exit(2 if abort_hit else 0)


if __name__ == "__main__":
    main()
