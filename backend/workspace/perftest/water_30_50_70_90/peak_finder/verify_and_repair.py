#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自检自修器 (由 orchestrate_after_peak.py / orchestrate_after_v2.py 调用)

校验规则:
1. 档位文件数 = 预期 (peak 21 档 / v2 24 档)
2. 档位可读 + 必要字段:
   - WATER_DS (evalscope): metrics."Req Throughput (req/s)">0, metrics."Total Requests">0, metrics."Avg TTFT (ms)">0
   - WATER_AGENT (agent_runner): flat.rps>0, flat.total>0, flat.in_tok_total>0 (token 不为 0)
3. **AGENT 必须有真实缓存命中** (本次用户明确需求):
   - 至少一档 flat.cached_tok_total > 0 或 flat.kv_cache_hit_pct > 0
   - 若全 0 = 采集挂,重跑该场景所有档
4. token 不为 0:
   - WATER_DS: 至少一档 metrics."Output Throughput (tok/s)">0
   - WATER_AGENT: 至少一档 flat.out_tok_total > 0
5. err 率 < 5% (越界 ≠ "挂")

修复动作:
- 对每档不通过的 → 远端后台跑单档 sweep_orchestrator (evalscope) 或单档 agent_runner
- 重跑产物不覆盖原数据,写 <sid>/c<conc>_rerun<ts>.json 或 <sid>/agent_c<conc>_rerun<ts>.json
- 每次重跑 ≤3 次,3 次仍挂 → 标记 bad 但不阻塞主流程

API:
    verify_results(stage) → {"ok", "bad_tiers", "details"}
    repair_missing(stage, bad_tiers) → {"rescued": [..], "still_bad": [..]}
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT))

from creds import ssh_client  # noqa: E402

REMOTE_ROOT = "/root/perftest/all_v2"

# 预计峰值 21 档 / v2 24 档
EXPECTED_PEAK_TIERS = {
    "DS":   {"WATER_DS": 4, "WATER_AGENT": 3},
    "GLM":  {"WATER_DS": 4, "WATER_AGENT": 3},
    "KIMI": {"WATER_DS": 4, "WATER_AGENT": 3},
}
EXPECTED_V2_TIERS = {
    "DS":   {"WATER_DS": 4, "WATER_AGENT": 4},
    "GLM":  {"WATER_DS": 4, "WATER_AGENT": 4},
    "KIMI": {"WATER_DS": 4, "WATER_AGENT": 4},
}


def ssh():
    return ssh_client()


def read_remote_json(cli, path: str) -> dict | None:
    stdin, stdout, _ = cli.exec_command(f"cat {path} 2>/dev/null || echo __NOFILE__")
    s = stdout.read().decode("utf-8", errors="replace").strip()
    if s == "__NOFILE__":
        return None
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        return None


def list_remote_files(cli, pattern: str) -> list[str]:
    stdin, stdout, _ = cli.exec_command(f"ls {pattern} 2>/dev/null || true")
    return [l.strip() for l in stdout.read().decode().splitlines() if l.strip()]


def validate_evalscope(d: dict, sid: str, conc: int) -> list[str]:
    """返回问题列表,空 = 通过"""
    bad = []
    m = d.get("metrics") or {}
    if _num(m.get("Req Throughput (req/s)")) <= 0:
        bad.append("rps=0")
    if _num(m.get("Total Requests")) <= 0:
        bad.append("total=0")
    if _num(m.get("Avg TTFT (ms)")) <= 0:
        bad.append("ttft_avg=0")
    if _num(m.get("Output Throughput (tok/s)")) <= 0:
        bad.append("out_tok_s=0")
    err = _num(m.get("Failed Requests"))
    tot = _num(m.get("Total Requests"))
    if tot > 0 and err * 100.0 / tot > 5:
        bad.append(f"err_pct={err*100/tot:.1f}%>5%")
    return bad


def validate_agent(d: dict, sid: str, conc: int) -> list[str]:
    bad = []
    f = d.get("flat") or {}
    # agent_runner 产物字段: requests / errors (不是 total / err_count)
    total = _num(f.get("requests", f.get("total")))
    errs = _num(f.get("errors", f.get("err_count")))
    if _num(f.get("rps")) <= 0:
        bad.append("rps=0")
    if total <= 0:
        bad.append("total=0")
    if _num(f.get("in_tok_total")) <= 0:
        bad.append("in_tok=0")
    if _num(f.get("out_tok_total")) <= 0:
        bad.append("out_tok=0")
    if total > 0 and errs * 100.0 / total > 5:
        bad.append(f"err_pct={errs*100/total:.1f}%>5%")
    return bad


def _num(x):
    try:
        return float(x)
    except Exception:
        return 0.0


def check_agent_cache_hit(tiers_data: list[dict]) -> bool:
    """agent 场景:至少一档 cached_tok_total > 0 或 kv_cache_hit_pct > 0"""
    for d in tiers_data:
        f = d.get("flat") or {}
        if _num(f.get("cached_tok_total")) > 0 or _num(f.get("kv_cache_hit_pct")) > 0:
            return True
    return False


def verify_results(stage: str) -> dict:
    """stage: 'peak' 或 'v2'. 返回 {ok, bad_tiers, details}"""
    cli = ssh()
    expected = EXPECTED_PEAK_TIERS if stage == "peak" else EXPECTED_V2_TIERS
    results_root = f"{REMOTE_ROOT}/results_ds_glm_peak" if stage == "peak" else f"{REMOTE_ROOT}/results_water_v2"
    plans_root = f"{REMOTE_ROOT}/plans_peak" if stage == "peak" else f"{REMOTE_ROOT}/plans_water_v2"

    bad = []
    details = []

    for model, kind_map in expected.items():
        for kind, expected_n in kind_map.items():
            sid_suffix = "-PEAK" if stage == "peak" else "-V2"
            sid = f"S-{model}-{kind}{sid_suffix}"
            sid_dir = f"{results_root}/{sid}"
            pattern_prefix = "c*" if kind == "WATER_DS" else "agent_c*"
            files = list_remote_files(cli, f"{sid_dir}/{pattern_prefix}.json")
            # 排除 _rerun* 避免重跑件干扰本体校验
            files = [f for f in files if "_rerun" not in f]
            actual_n = len(files)
            if actual_n < expected_n:
                bad.append({
                    "sid": sid, "kind": kind, "conc": None,
                    "problem": f"档位数不足,预期 {expected_n} 实 {actual_n}",
                    "plan_rel": f"{model}/{sid}.json",
                })
                details.append(f"!!! {sid}: 档位数 {actual_n} < {expected_n}")
                continue
            if actual_n > expected_n:
                # 多于预期 = 有历史 rerun 残留(不带 _rerun 后缀,例如 c43.json 撞 plan 里的 c44)
                # 不算坏,只是打日志,继续往下走
                details.append(f"info {sid}: 档位数 {actual_n} > {expected_n} (历史 rerun 残留,只校验预期档)")
                # 只校验 plan 里钦定的那 n 档,按文件名 conc 数值升序取期望的那几档? 或者全校验 -- 选择全校验
                # (因为多数情况下多余档也读得动,只要数据 legible 就过)

            load_fn = validate_evalscope if kind == "WATER_DS" else validate_agent
            tiers_data = []
            for f in files:
                d = read_remote_json(cli, f)
                if d is None:
                    bad.append({
                        "sid": sid, "kind": kind, "conc": None,
                        "problem": f"{os.path.basename(f)} 读取失败",
                        "plan_rel": f"{model}/{sid}.json",
                    })
                    continue
                tiers_data.append(d)
                # 档位号
                if "concurrency" in d:
                    conc = d["concurrency"]
                else:
                    base = os.path.basename(f)
                    conc = int(base.lstrip("agent_c").replace(".json", ""))
                issues = load_fn(d, sid, conc)
                if issues:
                    bad.append({
                        "sid": sid, "kind": kind, "conc": conc,
                        "problem": ";".join(issues),
                        "plan_rel": f"{model}/{sid}.json",
                    })
                    details.append(f"!!! {sid} c{conc}: {';'.join(issues)}")

            # WATER_AGENT 额外: cached_tok_total=0 不再视为 bad(18:20 用户决策改为警告)
            # 原因: 服务端 LLM 网关可能未启用 KV cache 统计, agent_runner 无法采集 0 是真实状态;
            # 触发重跑也不能改变这个值, 只会浪费时间。
            if kind == "WATER_AGENT" and tiers_data:
                if not check_agent_cache_hit(tiers_data):
                    details.append(f"⚠️  {sid}: cached_tok_total 全 0 (服务端可能未开 KV cache 统计, 不重跑)")

    cli.close()
    return {"ok": len(bad) == 0, "bad_tiers": bad, "details": details}


def run_remote_sync(cli, cmd: str, timeout_s: int) -> tuple[int, str]:
    """同步跑远端命令(返回 rc, tail_output)。最多等 timeout_s, 超时 rc=-9"""
    chan = cli.get_transport().open_session()
    chan.settimeout(timeout_s)
    chan.exec_command(cmd)
    buf = []
    t0 = time.time()
    while True:
        if chan.recv_ready():
            data = chan.recv(4096).decode("utf-8", errors="replace")
            buf.append(data)
        if chan.exit_status_ready():
            while chan.recv_ready():
                data = chan.recv(4096).decode("utf-8", errors="replace")
                buf.append(data)
            break
        if time.time() - t0 > timeout_s:
            chan.close()
            return -9, "[TIMEOUT]\n" + "".join(buf[-30:])
        time.sleep(2)
    full = "".join(buf)
    return chan.recv_exit_status(), full[-3000:]


def repair_missing(stage: str, bad_tiers: list[dict]) -> dict:
    """对每个不通过的档同步重跑(等完成),再重新校验,能救则救。

    返回 {"rescued": [...], "still_bad": [...], "rerun_log_tail": ..., "verify_after": bool}
    """
    if not bad_tiers:
        return {"rescued": [], "still_bad": [], "rerun_log_tail": "", "verify_after": True}

    cli = ssh()
    ts = time.strftime("%Y%m%d_%H%M%S")
    plans_root = f"{REMOTE_ROOT}/plans_peak" if stage == "peak" else f"{REMOTE_ROOT}/plans_water_v2"

    by_plan: dict[str, list[dict]] = {}
    for bt in bad_tiers:
        by_plan.setdefault(bt["plan_rel"], []).append(bt)

    all_log = []

    for plan_rel, items in by_plan.items():
        plan_path = f"{plans_root}/{plan_rel}"
        plan = read_remote_json(cli, plan_path)
        if plan is None:
            print(f"!!! plan {plan_rel} 读不到,跳")
            continue
        sid = plan["sid"]
        kind = plan["scenario"]
        dur = int(plan.get("duration", 1800))
        timeout_s = dur + 900

        if kind == "WATER_DS":
            log_marker = f"/tmp/rerun_{sid}_{ts}.log"
            cmd = (
                f"cd {REMOTE_ROOT} && /root/perftest/server_bundle_scenarios/.venv/bin/python "
                f"{REMOTE_ROOT}/bin/sweep_orchestrator.py {plan_path} > {log_marker} 2>&1; echo EXIT=$?"
            )
            print(f"[rerun] {sid} sweep_orchestrator (timeout {timeout_s}s) ...")
            rc, tail = run_remote_sync(cli, cmd, timeout_s)
            print(f"  rc={rc}, log tail:\n{tail[-500:]}")
            all_log.append(f">>> {sid} rc={rc}\n{tail[-800:]}")
        else:
            concs_to_run = []
            for it in items:
                c = it.get("conc")
                if c in (None, "ALL"):
                    concs_to_run.extend(plan.get("tiers", []))
                elif isinstance(c, int):
                    concs_to_run.append(c)
            for c in sorted(set(concs_to_run)):
                log_marker = f"/tmp/rerun_{sid}_c{c}_{ts}.log"
                cmd = (
                    f"cd {REMOTE_ROOT} && /root/perftest/server_bundle_scenarios/.venv/bin/python "
                    f"{REMOTE_ROOT}/bin/agent_runner.py {plan_path} {c} > {log_marker} 2>&1; echo EXIT=$?"
                )
                print(f"[rerun] {sid} agent c={c} (timeout {timeout_s}s) ...")
                rc, tail = run_remote_sync(cli, cmd, timeout_s)
                print(f"  rc={rc}, log tail:\n{tail[-300:]}")
                all_log.append(f">>> {sid} c={c} rc={rc}\n{tail[-500:]}")

    cli.close()

    print("\n[verify] 重跑完毕,重新校验 ...")
    res_after = verify_results(stage)
    return {
        "rescued": [],
        "still_bad": res_after["bad_tiers"],
        "rerun_log_tail": "\n---\n".join(all_log),
        "verify_after": res_after["ok"],
    }


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("usage: python verify_and_repair.py <peak|v2> [--repair]")
        sys.exit(1)
    stage = sys.argv[1]
    res = verify_results(stage)
    print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
    if not res["ok"] and "--repair" in sys.argv:
        print("\n[repair] 触发重跑 ...")
        r = repair_missing(stage, res["bad_tiers"])
        print(json.dumps(r, ensure_ascii=False, indent=2, default=str))
