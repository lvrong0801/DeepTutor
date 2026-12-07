#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DS+GLM+KIMI 高并发补测串行队列 v3 (在压测机跑,全量重跑,10min/档)

vs v2 关键变化:
1. **duration 1200 → 600** (用户钦定 2026-11-08 14:07): peak/v2 全 10min 档
2. **JOBS 从 5 场景 → 6 场景**: DS-WATER_DS 也重跑(30min 旧档全部归档)
3. **归档旧档**: 6 场景开工前 把 results_ds_glm_peak/*/ c*.json+agent_c*.json
   挪到 results_ds_glm_peak_old_mixed/<sid>/ 下, 不删, 备查
4. v2 的档间清 evalscope + 磁盘水位哨兵 保留

c208 13:50 起跑的 20min 档留在原 results/, 由 orchestrate_after_peak 走"选档逻辑"
(优先取 600s×N档, 缺失时回填 c208)。

部署: /root/perftest/all_v2/bin_peak/run_queue_peak_v2.py
读 plan: /root/perftest/all_v2/plans_peak/<MODEL>/S-*-PEAK.json
结果: /root/perftest/all_v2/results_ds_glm_peak/
归档: /root/perftest/all_v2/results_ds_glm_peak_old_mixed/
日志: /root/perftest/all_v2/logs_peak/queue_v2.out
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time

ROOT = "/root/perftest/all_v2"
BIN = os.path.join(ROOT, "bin")
PLANS = os.path.join(ROOT, "plans_peak")
RESULTS = os.path.join(ROOT, "results_ds_glm_peak")
LOGS = os.path.join(ROOT, "logs_peak")
PY = "/root/perftest/server_bundle_scenarios/.venv/bin/python"

os.makedirs(LOGS, exist_ok=True)
LOG_PATH = os.path.join(LOGS, "queue_v2.out")

# 全量重跑 JOBS (用户钦定 14:07):peak 全 10min, DS-WATER_DS 也重跑
JOBS = [
    ("DS",   "WATER_DS",    "DS/S-DS-WATER_DS-PEAK.json"),   # 4 档 [128,160,192,224]
    ("DS",   "WATER_AGENT", "DS/S-DS-WATER_AGENT-PEAK.json"), # 3 档 [144,176,208]
    ("GLM",  "WATER_DS",    "GLM/S-GLM-WATER_DS-PEAK.json"), # 4 档 [128,160,192,224]
    ("GLM",  "WATER_AGENT", "GLM/S-GLM-WATER_AGENT-PEAK.json"), # 3 档 [200,224,256]
    ("KIMI", "WATER_DS",    "KIMI/S-KIMI-WATER_DS-PEAK.json"), # 4 档 [48,96,144,192]
    ("KIMI", "WATER_AGENT", "KIMI/S-KIMI-WATER_AGENT-PEAK.json"), # 3 档 [128,160,192]
]

COOLDOWN_BETWEEN_JOBS = 120
MIN_FREE_GB = 8.0  # 磁盘水位下界,低于直接退出


def log(*a):
    line = f"[{time.strftime('%F %T')}] " + " ".join(str(x) for x in a)
    print(line, flush=True)
    for p in (LOG_PATH, os.path.join(LOGS, "queue.out")):
        try:
            with open(p, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


def disk_free_gb() -> float:
    """返回 /root 分区可用空间(GB)"""
    st = shutil.disk_usage(ROOT)
    return st.free / (1024 ** 3)


def disk_sentinel() -> bool:
    """True=安全,False=磁盘不足"""
    free = disk_free_gb()
    if free < MIN_FREE_GB:
        log(f"!!! disk sentinel: free={free:.1f}G < {MIN_FREE_GB}G, abort")
        return False
    return True


def clean_evalscope_artifacts(sid: str) -> int:
    """每档完成后清掉 evalscope per-request trace(保留浓缩件 c*.json/logs/sweep_summary)"""
    eva_dir = os.path.join(RESULTS, sid, "evalscope")
    if not os.path.isdir(eva_dir):
        return 0
    freed = 0
    for entry in os.listdir(eva_dir):
        ep = os.path.join(eva_dir, entry)
        if os.path.isdir(ep):
            try:
                sz = sum(os.path.getsize(os.path.join(dp, f))
                         for dp, _, fs in os.walk(ep) for f in fs)
                shutil.rmtree(ep, ignore_errors=True)
                freed += sz
            except OSError:
                pass
    try:
        os.rmdir(eva_dir)
    except OSError:
        pass
    if freed:
        log(f"  clean_evalscope {sid}: freed {freed / 1024 ** 3:.2f} GB")
    return freed


def _check_tier_result(sid: str, conc: int, kind: str) -> tuple[bool, str]:
    """读最新一档浓缩 JSON,按判拐判据判断. 返回 (triggered, reason)
    - WATER_DS: results/<sid>/c<conc>.json (sweep evalscope 浓缩)
    - WATER_AGENT: results/<sid>/agent_c<conc>.json (agent_runner flat)
    判拐判据(用户钦定): TTFT_p95>2000ms OR TTFT_avg>2000ms OR err>1% OR rps 较峰值回落>10%
    """
    if kind == "WATER_DS":
        path = os.path.join(RESULTS, sid, f"c{conc}.json")
    else:
        path = os.path.join(RESULTS, sid, f"agent_c{conc}.json")
    if not os.path.isfile(path):
        return False, "no_file"
    try:
        d = json.load(open(path, encoding="utf-8"))
    except Exception as e:
        return False, f"json_err:{e}"

    if kind == "WATER_DS":
        m = d.get("metrics") or {}
        f = d.get("flat") or {}
        rps = float(m.get("Req Throughput (req/s)") or f.get("rps") or 0)
        ttft_avg = float(m.get("Avg TTFT (ms)") or f.get("ttft_avg_ms") or 0)
        ttft_p95 = float(f.get("ttft_p95_ms") or 0)  # evalscope 浓缩里 p95 在 flat
        total = int(m.get("Total Requests") or f.get("total_requests") or 0)
        err = int(m.get("Failed Requests") or f.get("failed_requests") or 0)
    else:
        f = d.get("flat") or d
        rps = float(f.get("rps") or 0)
        ttft_avg = float(f.get("ttft_avg_ms") or 0)
        ttft_p95 = float(f.get("ttft_p95_ms") or 0)
        total = int(f.get("total") or f.get("requests") or 0)
        err = int(f.get("err_count") or f.get("errors") or 0)

    err_pct = (err * 100.0 / total) if total else 0
    if err_pct > 1.0:
        return True, f"err={err_pct:.2f}%>1%"
    if ttft_p95 > 2000:
        return True, f"TTFT_p95={ttft_p95:.0f}ms>2000"
    if ttft_avg > 2000:
        return True, f"TTFT_avg={ttft_avg:.0f}ms>2000"
    return False, f"rps={rps:.2f} ttft_avg={ttft_avg:.0f}ms ttft_p95={ttft_p95:.0f}ms err={err}/{total}"


class InflectionTracker:
    """跟踪一个场景内已跑档位, 记录峰值 rps 用于 'rps 回落>10%' 判定"""
    def __init__(self):
        self.peak_rps = 0.0
        self.peak_conc = 0

    def update(self, sid: str, conc: int, kind: str) -> tuple[bool, str]:
        if kind == "WATER_DS":
            path = os.path.join(RESULTS, sid, f"c{conc}.json")
        else:
            path = os.path.join(RESULTS, sid, f"agent_c{conc}.json")
        try:
            d = json.load(open(path, encoding="utf-8"))
            if kind == "WATER_DS":
                m = d.get("metrics") or {}
                f = d.get("flat") or {}
                rps = float(m.get("Req Throughput (req/s)") or f.get("rps") or 0)
            else:
                f = d.get("flat") or d
                rps = float(f.get("rps") or 0)
        except Exception:
            return False, "read_err"
        trig, reason = _check_tier_result(sid, conc, kind)
        if trig:
            return True, reason
        # rps 回落判定
        if self.peak_rps > 0 and rps < self.peak_rps * 0.9:
            return True, f"rps {self.peak_rps:.2f}→{rps:.2f} 回落>10%"
        if rps > self.peak_rps:
            self.peak_rps, self.peak_conc = rps, conc
        return False, reason


def _run_sweep_single_tier(plan_path: str, sid: str, conc: int) -> int:
    """构造单 tier plan (tiers=[conc]), 调 sweep_orchestrator 跑一档"""
    plan = json.load(open(plan_path, encoding="utf-8"))
    plan["tiers"] = [conc]
    plan["expand"] = []
    tmp_dir = os.path.join(ROOT, "bin_peak", "tmp_single_tier_plans")
    os.makedirs(tmp_dir, exist_ok=True)
    single_path = os.path.join(tmp_dir, f"{sid}-c{conc}.json")
    with open(single_path, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=1)
    cmd = [PY, os.path.join(BIN, "sweep_orchestrator.py"), single_path]
    log(f"  cmd (single-tier): {' '.join(cmd)}")
    proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, bufsize=1)
    for line in proc.stdout:
        line = line.rstrip()
        if line:
            log("  " + line[:300])
    return proc.wait()


def run_plan(plan_rel: str) -> bool:
    plan_path = os.path.join(PLANS, plan_rel)
    plan = json.load(open(plan_path, encoding="utf-8"))
    sid = plan["sid"]
    tiers = plan["tiers"]
    kind = plan["scenario"]
    log(f"--- {sid} model={plan['model']} kind={kind} tiers={tiers} criteria=TTFT<2s (档间短路开启)")

    if not disk_sentinel():
        return False

    tracker = InflectionTracker()

    if kind == "WATER_DS":
        # 拆单档跑: 每档跑完立即判拐, 触拐即 break 跳过剩余档
        rc_total = 0
        for conc in tiers:
            if not disk_sentinel():
                return False
            log(f"  -- sweep tier c={conc} start")
            rc = _run_sweep_single_tier(plan_path, sid, conc)
            log(f"  -- sweep tier c={conc} rc={rc}")
            clean_evalscope_artifacts(sid)
            if rc != 0:
                rc_total = rc
                log(f"  !! sweep tier c={conc} rc={rc}, 停止本场景")
                break
            trig, reason = tracker.update(sid, conc, kind)
            log(f"  -- judge c={conc}: triggered={trig} ({reason})")
            if trig:
                log(f"  !! 拐已定位 @ c={conc} ({reason}), 跳过后续档 {tiers[tiers.index(conc)+1:]}")
                break
        log(f"--- {sid} sweep (tier-wise) end, rc={rc_total}")
        return rc_total == 0

    failed_tiers = []
    for conc in tiers:
        if not disk_sentinel():
            return False
        cmd = [PY, os.path.join(BIN, "agent_runner.py"), plan_path, str(conc)]
        ok_this = False
        for attempt in range(1, 4):
            log(f"AGENT {sid} c={conc} attempt={attempt}")
            proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, bufsize=1)
            for line in proc.stdout:
                line = line.rstrip()
                if line:
                    log("  " + line[:300])
            rc = proc.wait()
            if rc == 0:
                ok_this = True
                break
            if rc == 42:
                log(f"  健康探针失败 rc=42, 300s 后重试")
                time.sleep(300)
                continue
            log(f"  fail rc={rc}, 60s 后重试")
            time.sleep(60)
        if not ok_this:
            failed_tiers.append(conc)
            log(f"AGENT {sid} c={conc} 3 次 attempt 均失败,跳过本档")
        # 档间也清(虽然 agent 不写 evalscope,但保险)
        clean_evalscope_artifacts(sid)
        if ok_this:
            trig, reason = tracker.update(sid, conc, kind)
            log(f"  -- judge c={conc}: triggered={trig} ({reason})")
            if trig:
                log(f"  !! 拐已定位 @ c={conc} ({reason}), 跳过后续档 {tiers[tiers.index(conc)+1:]}")
                break
    if failed_tiers:
        log(f"--- {sid} failed_tiers={failed_tiers}")
    return not failed_tiers


def archive_old_mixed_tiers() -> None:
    """把 results_ds_glm_peak/<sid>/(c|agent_c)*.json 整目录挪到 results_ds_glm_peak_old_mixed/
    (c128/c160/c192/c144/c176 30min / c208 20min 都是混合采样, 全归档, c208 由 orchestrate 决定 fallback)
    """
    arch_root = os.path.join(ROOT, "results_ds_glm_peak_old_mixed")
    if not os.path.isdir(RESULTS):
        log(f"  archive_old_mixed_tiers: {RESULTS} 不存在,跳过")
        return
    os.makedirs(arch_root, exist_ok=True)
    for sid in os.listdir(RESULTS):
        sub = os.path.join(RESULTS, sid)
        if not os.path.isdir(sub):
            continue
        n_files = sum(1 for f in os.listdir(sub)
                      if (f.startswith("c") or f.startswith("agent_c")) and f.endswith(".json"))
        if n_files == 0:
            continue
        dst = os.path.join(arch_root, sid)
        if os.path.exists(dst):
            log(f"  archive: {dst} 已存在, skip")
            continue
        try:
            shutil.move(sub, dst)
            log(f"  archive: {sid} ({n_files} 档) -> {dst}")
            # 重建空 sid 目录让后续跑
            os.makedirs(sub, exist_ok=True)
        except OSError as e:
            log(f"  archive: {sid} failed: {e}")


def main() -> int:
    log("=== DS/GLM/KIMI PEAK-FINDER QUEUE v3 (全量重跑,10min/档) criteria=TTFT<2s ===")
    log(f"disk free @ start: {disk_free_gb():.1f}G")
    archive_old_mixed_tiers()
    log(f"disk free after archive: {disk_free_gb():.1f}G")
    failed = []
    for i, (model, kind, rel) in enumerate(JOBS):
        if i:
            log(f"===> cooldown {COOLDOWN_BETWEEN_JOBS}s before next job")
            time.sleep(COOLDOWN_BETWEEN_JOBS)
        ok = run_plan(rel)
        if not ok:
            failed.append(f"{model}/{kind}")
    log(f"=== DS/GLM/KIMI PEAK-FINDER QUEUE v2 DONE failed={failed} ===")  # NOTE: v2 DONE marker 保留, watchdog grep 它
    return 0


if __name__ == "__main__":
    sys.exit(main())
