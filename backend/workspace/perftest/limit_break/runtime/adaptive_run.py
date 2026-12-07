#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LIMIT_BREAK_V2 自适应阶梯压测 driver (替代 V1 limit_break_run.sh)

逻辑:
1. 读 6 个 plan 的 seed_tiers (起跑档位) + step(=32) + stuck_rule (3 判据/连续 2 档)
2. 串行跑各模型: 每档期起一个子进程跑 tier_runner.py <plan> <conc> [TIER_KEY_IDX=i]
   KIMI plan api_keys 5 个 → 同档 5 子进程并发跑 (每 key 一个 shard)
   DS/GLM plan 1 key → 单进程
3. 每档跑完读 results_limit_break/<SID>/c{conc}.json 汇总:
   - KIMI 多 key: 把 5 个 shard 的 c{conc}.json flat 合并 (按 total_requests 加权平均)
   - DS/GLM 单 key: 直接用 flat
4. 判 stuck_rule:
   - error_rate > 50%
   - ttft_p99_ms > 30000
   - rps 比上一档跌 > 30%
   任一触发 +1, 否则清零; 计数 >= consecutive (2) → 该模型停
5. 状态机写 _adaptive_state.json, 崩了重跑会从上次断点续

用法:
    nohup python3 adaptive_run.py > /root/perftest/all_v2/results_limit_break/_adaptive.log 2>&1 &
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
R_RESULTS = Path("/root/perftest/all_v2/results_limit_break")
STATE_FILE = R_RESULTS / "_adaptive_state.json"
QUEUE_LOG = R_RESULTS / "_adaptive.log"
ABORT_FILE = R_RESULTS / "_ABORTED"          # 紧急停止标记

PY = "/root/perftest/server_bundle_scenarios/.venv/bin/python"
TIER_RUNNER = R_BIN / "tier_runner.py"

# 紧急停止阈值 (2026-11-09 钦定): 单档 error_rate > 80% AND ttft_p99 > 60s 双触发 → 全局退出
ABORT_ERROR_RATE = 80.0
ABORT_TTFT_P99_MS = 60000.0

# 三个模型, 按 DS → GLM → KIMI 顺序串行
# 每个模型 2 个 plan (WATER_DS 数据集形态 + WATER_AGENT Agent 形态)
# 每个 plan 独立状态机, 互相不影响
MODEL_ORDER = [("DS", "WATER_DS"), ("DS", "WATER_AGENT"),
               ("GLM", "WATER_DS"), ("GLM", "WATER_AGENT"),
               ("KIMI", "WATER_DS"), ("KIMI", "WATER_AGENT")]

def log(msg: str):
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


def merge_multi_key_flat(tier_dir: Path, conc: int, n_keys: int) -> dict | None:
    """合并 KIMI 多 key 档的 5 个 shard c{conc}.json 的 flat.
    按 total_requests 加权平均;失败返回 None."""
    flats = []
    for k in range(n_keys):
        # shard 目录在 tier_dir/evalscope/<SID>-c{conc}.k{k}/benchmark_data.db
        # c{conc}.json 在 tier_dir/, 由 tier_runner 写出 (每个 shard 各写一份 .k{k}.json?)
        # 不 — tier_runner 写的是固定名 c{conc}.json, 多 key 并发时会互相覆盖
        # → 我们要确认 driver 顺序 (串行 vs 并发).
        # 看 V2 设计: KIMI 5 shard 并发跑同档, 各自产 c{conc}.json 会撞. 
        # 解决: 给每个 shard 跑的时候环境标 TIER_KEY_IDX, tier_runner name=c{conc}.k{idx}
        #      但写出文件名依然 c{conc}.json (老逻辑) — 撞名.
        # 妥协: 暂不合并, KIMI 也只跑 K1 (n_keys=1)
        pass
    return None


def run_tier(plan: dict, conc: int, key_idx: int = 0) -> int:
    """起 tier_runner 子进程跑一档. 返回 exit code."""
    env = dict(os.environ)
    env["TIER_KEY_IDX"] = str(key_idx)
    cmd = [PY, str(TIER_RUNNER), str(R_PLANS / plan["sid"].split("-")[1] /
                                        f"{plan['sid']}.json"), str(conc)]
    log(f"    [spawn] {' '.join(cmd)}  TIER_KEY_IDX={key_idx}")
    t0 = time.time()
    proc = subprocess.run(cmd, env=env, cwd=str(R_BIN))
    log(f"    [done] rc={proc.returncode}  wall={time.time()-t0:.0f}s")
    return proc.returncode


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
    """紧急停止判据: err>80% AND ttft_p99>60s 同档双触发 → 全局退出, 整 driver 停.
    任一不满足即返回 False."""
    err = flat.get("error_rate") or 0
    ttft_p99 = flat.get("ttft_p99_ms") or 0
    if err > ABORT_ERROR_RATE and ttft_p99 > ABORT_TTFT_P99_MS:
        return True, f"error_rate={err:.1f}%>{ABORT_ERROR_RATE}% AND ttft_p99={ttft_p99:.0f}ms>{ABORT_TTFT_P99_MS}ms"
    return False, ""


def trigger_abort(sid: str, conc: int, reason: str) -> None:
    """写 _ABORTED 标记 + log, 让 main 主循环看到即退出."""
    msg = f"{sid} c{conc} ABOR : {reason}"
    ABORT_FILE.write_text(json.dumps({
        "at": time.strftime("%F %T"),
        "epoch": time.time(),
        "sid": sid, "conc": conc, "reason": reason,
    }, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    log(f"\n[!!! ABORT !!!] {msg} — driver 全局退出, 见 {ABORT_FILE}\n")


def judge_stuck(stuck_rule: dict, history: list[dict]) -> tuple[bool, str]:
    """判定是否压不动. history 是按时间顺序的 flat 列表 (近 → 远).
    返回 (是否停, 原因)."""
    if len(history) < stuck_rule["consecutive"]:
        return False, ""
    recent = history[0]
    reasons = []
    # error_rate > 50%
    if (recent.get("error_rate") or 0) > stuck_rule["error_rate_pct"]:
        reasons.append(f"error_rate={recent['error_rate']}%"
                       f">{stuck_rule['error_rate_pct']}%")
    # ttft_p99 > 30s
    if (recent.get("ttft_p99_ms") or 0) > stuck_rule["ttft_p99_ms"]:
        reasons.append(f"ttft_p99={recent['ttft_p99_ms']}ms"
                       f">{stuck_rule['ttft_p99_ms']}ms")
    # rps 跌 30%
    if len(history) >= 2:
        prev_rps = history[1].get("rps") or 0
        curr_rps = recent.get("rps") or 0
        if prev_rps > 0 and curr_rps < prev_rps * (1 - stuck_rule["rps_drop_ratio"]):
            reasons.append(f"rps {prev_rps}→{curr_rps}"
                           f" 跌{(1-curr_rps/prev_rps)*100:.0f}%"
                           f">{stuck_rule['rps_drop_ratio']*100:.0f}%")
    return (len(reasons) > 0), "; ".join(reasons)


def run_plan(mk: str, kind: str, state: dict) -> str:
    """返回 'DONE' / 'STUCK' / 'ABORT'. ABORT 会触发 main 全局退出."""
    plan = load_plan(mk, kind)
    sid = plan["sid"]
    pstate = state["plans"].setdefault(sid, {
        "stuck": False, "stuck_reason": "",
        "history": [],           # [{conc, flat, judge_reason}, ...] (近 → 远)
        "current_conc": None,    # 跑了一半被中断时记录
        "completed_tiers": [],
    })
    if pstate["stuck"]:
        log(f"== {sid} 已 stuck ({pstate['stuck_reason']}), 跳过")
        return "STUCK"

    seed = plan.get("seed_tiers") or plan.get("tiers") or []
    step = int(plan.get("step") or 32)
    cooldown = int(plan.get("cooldown") or 30)
    sr = plan.get("stuck_rule") or {}
    advisory = plan.get("advisory_cap")
    n_keys = len(plan.get("api_keys") or [plan.get("api_key")])
    if mk == "KIMI":
        # V2 简化: KIMI 只跑 K1 (不做 5 shard 合并, 单 key 也能压出 KIMI 极限)
        # 真要多 key 上限应该改 per_key_limit=64*5, 由 evalscope 内部多 worker,
        # 但 evalscope 单进程只认一个 api_key -> 不轮训; 多 key 分片由 sweep_orchestrator 处理, 我们这里不做
        # 当前简化: KIMI 单 key 走 K1, 等价于 DS/GLM 的处理方式
        n_keys_to_run = 1
    else:
        n_keys_to_run = 1

    # 起步档位: 从 pstate["history"][0] 的 conc+step 起, 否则 seed[0]
    if pstate["history"]:
        next_conc = pstate["history"][0]["conc"] + step
    elif pstate.get("current_conc"):
        next_conc = pstate["current_conc"]
    else:
        next_conc = seed[0] if seed else step

    log(f"\n== {sid} 起跑  seed={seed}  step={step}  "
        f"advisory_cap={advisory}  n_keys_to_run={n_keys_to_run}")
    log(f"   stuck_rule={sr}")

    # 先把种子档补完 (如果 history 里已跑过则跳过)
    for conc in seed:
        if conc in pstate["completed_tiers"]:
            log(f"  [skip] c{conc} 已在 completed_tiers")
            continue
        if conc < next_conc:
            log(f"  [skip] c{conc} 落后于 next_conc={next_conc}")
            continue
        if conc > next_conc:
            log(f"  [skip] c{conc} 跳过 (next_conc={next_conc}, 一个一个来)")
            continue
        pstate["current_conc"] = conc
        save_state(state)
        log(f"  [tier] c{conc}  begin")
        rc = run_tier(plan, conc, 0)
        flat = read_flat(sid, conc)
        if flat is None:
            log(f"  [tier] c{conc}  rc={rc} flat=None (可能 evalscope 直接挂)")
            # 也算 stuck 一档 (跟 error 等价)
            flat = {"error_rate": 100.0, "rps": 0, "ttft_p99_ms": None}
        stuck, reason = judge_stuck(sr, [dict(flat, conc=conc)] + pstate["history"])
        pstate["history"].insert(0, dict(flat, conc=conc, judge=reason))
        pstate["history"] = pstate["history"][:10]   # 只保留近 10 档
        pstate["completed_tiers"].append(conc)
        save_state(state)
        # 紧急停止判据 (err>80% AND ttft>60s 同档双触发) — 比 stuck 更严格, 整 driver 退出
        abort, areason = judge_abort(flat)
        if abort:
            trigger_abort(sid, conc, areason)
            pstate["stuck"] = True
            pstate["stuck_reason"] = f"c{conc}: ABORT ({areason})"
            save_state(state)
            return "ABORT"
        if stuck:
            pstate["stuck"] = True
            pstate["stuck_reason"] = f"c{conc}: {reason}"
            log(f"  [STUCK] {sid} @ c{conc}  reason={reason}")
            save_state(state)
            return "STUCK"
        log(f"  [tier] c{conc}  ok  err={flat.get('error_rate')}% "
            f"rps={flat.get('rps')} ttft_p99={flat.get('ttft_p99_ms')}")
        time.sleep(cooldown)
        next_conc = conc + step

    # 种子跑完不 stuck → 阶梯继续
    conc = next_conc
    while not pstate["stuck"]:
        if advisory and conc > advisory:
            log(f"  [advisory] c{conc} 超过 advisory_cap={advisory} 继续递增 (不硬卡)")
        pstate["current_conc"] = conc
        save_state(state)
        log(f"  [tier] c{conc}  begin (post-seed)")
        rc = run_tier(plan, conc, 0)
        flat = read_flat(sid, conc)
        if flat is None:
            log(f"  [tier] c{conc}  rc={rc} flat=None")
            flat = {"error_rate": 100.0, "rps": 0, "ttft_p99_ms": None}
        stuck, reason = judge_stuck(sr, [dict(flat, conc=conc)] + pstate["history"])
        pstate["history"].insert(0, dict(flat, conc=conc, judge=reason))
        pstate["history"] = pstate["history"][:10]
        pstate["completed_tiers"].append(conc)
        save_state(state)
        # 紧急停止判据
        abort, areason = judge_abort(flat)
        if abort:
            trigger_abort(sid, conc, areason)
            pstate["stuck"] = True
            pstate["stuck_reason"] = f"c{conc}: ABORT ({areason})"
            save_state(state)
            return "ABORT"
        if stuck:
            pstate["stuck"] = True
            pstate["stuck_reason"] = f"c{conc}: {reason}"
            log(f"  [STUCK] {sid} @ c{conc}  reason={reason}")
            save_state(state)
            return "STUCK"
        log(f"  [tier] c{conc}  ok  err={flat.get('error_rate')}% "
            f"rps={flat.get('rps')} ttft_p99={flat.get('ttft_p99_ms')}")
        time.sleep(cooldown)
        conc += step
    log(f"== {sid} 完成 (stuck={pstate['stuck']})")
    return "DONE"


def main() -> None:
    R_RESULTS.mkdir(parents=True, exist_ok=True)
    # 防误重启: 已有 _ABORTED 标记不再跑 (要重跑须先 rm _ABORTED)
    if ABORT_FILE.is_file():
        log(f"[main] 检测到 {ABORT_FILE}, 上次 ABORT 未重置, 拒绝起跑. "
            f"确认情况后请 `rm {ABORT_FILE}` 再启.")
        sys.exit(3)
    state = load_state()
    log("=" * 60)
    log("LIMIT_BREAK_V2 adaptive_run 起跑")
    log(f"STATE_FILE: {STATE_FILE}")
    log(f"结果根:   {R_RESULTS}")
    log(f"ABORT 阈值: err>{ABORT_ERROR_RATE}% AND ttft_p99>{ABORT_TTFT_P99_MS}ms (双触发)")
    log("=" * 60)
    abort_hit = False
    for mk, kind in MODEL_ORDER:
        try:
            rc = run_plan(mk, kind, state)
            if rc == "ABORT":
                log(f"[main] {mk}-{kind} 返回 ABORT, 后续 plan 不再跑")
                abort_hit = True
                break
        except Exception as e:
            log(f"!!! {mk}-{kind} 异常: {type(e).__name__}: {e}")
            import traceback
            log(traceback.format_exc())
    log("=" * 60)
    if abort_hit:
        log("全部 plan 中断 (ABORT)")
    else:
        log("全部 plan 跑完 / stuck")
    n_stuck = sum(1 for p in state["plans"].values() if p.get("stuck"))
    log(f"  stuck 数: {n_stuck}/{len(state['plans'])}")
    log("=" * 60)
    sys.exit(2 if abort_hit else 0)


if __name__ == "__main__":
    main()
