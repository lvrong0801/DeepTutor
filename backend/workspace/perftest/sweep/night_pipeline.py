#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""夜间全链路调度器 v2（研发优化后复测 · 2026-11-04 18:40 起 · GLM 后置门禁版）

用户裁定（2026-11-04 20:25）: GLM 等其他模型的脚本全部跑完后再重跑一遍；
若错误率仍高, GLM 整个模型的场景先不跑。

流程:
P0 18:40 闸门(已过, 保留兼容)
P1 EXTEND（300s 档间静置版, 多 key 分片）:
    GLM: 首轮(R1)已于 19:53 跑完且 8 档错误率 77-91%, 数据留档, 本轮跳过
    KIMI 48-128（断点续跑）→ DS 256-480（渠道 503 时 10min 探活, 截止 23:00, 失败则跳过打标）
P2/P3 体验拐点分析(KIMI/DS; GLM 用 R1 数据出 N/A) → 拐点>旧水位才能自动改档
P4 后续场景: 只跑 KIMI → DS（GLM 等待 P5 门禁）
P5 GLM 门禁复跑:
    重跑 GLM EXTEND 全套档位(新 sid=SWEEP-EXTEND-GLM-PROD-R2, 独立结果目录, R1 数据不动)
    判定: c256 档(单 key 上限内) 错误率 ≤ 5% → 模型健康, 继续跑 GLM 全部后续场景;
          否则 → 写 NIGHT_GLM_SKIPPED(含各档错误率), GLM 后续场景一律不跑
P6 NIGHT_DONE 总标记 + 各模型完成/跳过摘要

用法（远端）: nohup python night_pipeline.py >> night_pipeline.log 2>&1 &
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable

GATE = "18:40"
DS_RETRY_UNTIL = "23:00"
PER_KEY = {"DS": 256, "GLM": 256, "KIMI": 64}
TOTAL_LIM = {"DS": 1024, "GLM": 512, "KIMI": 128}
WATER = {"DS": 160, "GLM": 288, "KIMI": 128}
MODELS_EXTEND = ["KIMI", "DS"]          # GLM 首轮已跑(异常), 不入本轮
MODELS_SCEN = ["KIMI", "DS"]            # 后续场景先跑这两个, GLM 留到门禁后
BUNDLE = os.path.join(HERE, "bundle_v2")
RESULTS = os.path.join(BUNDLE, "results")
SWEEP_RES = "/root/perftest/sweep/results_extend"

TTFT_P95_MAX_MS = 1000.0
LAT_P95_MAX_MS = 10000.0
ERR_MAX_PCT = 1.0
GLM_GATE_TIER = 256                     # GLM 门禁档位(单 key 上限内最低档)
GLM_GATE_ERR_MAX = 5.0                  # 门禁错误率阈值 %


def log(msg):
    print(f"[{time.strftime('%F %T')}] {msg}", flush=True)


def wait_gate(gate):
    while True:
        if time.strftime("%H:%M") >= gate:
            return
        log(f"等待闸门 {gate}（现在 {time.strftime('%H:%M')}）")
        time.sleep(30)


def probe_model(plan_file):
    import urllib.request
    p = json.load(open(plan_file, encoding="utf-8"))
    body = json.dumps({"model": p["model"], "messages": [{"role": "user", "content": "ping"}],
                       "max_tokens": 1, "stream": False}).encode()
    req = urllib.request.Request(p["url"], data=body,
                                 headers={"Authorization": "Bearer " + (p.get("api_key")
                                                                        or (p.get("api_keys") or [""])[0]),
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status < 400
    except Exception:
        return False


def run_extend(key, sid_suffix=""):
    plan = os.path.join(HERE, "plans", f"SWEEP-EXTEND-{key}-PROD{sid_suffix}.json")
    if not os.path.exists(plan):
        log(f"[{key}] 无 EXTEND 计划 {plan} , 跳过")
        return None
    r = subprocess.run([PY, os.path.join(HERE, "sweep_orchestrator.py"), plan,
                        "--resume", "--retry-bad", "1"])
    log(f"[{key}] EXTEND{sid_suffix} exit={r.returncode}")
    sp = os.path.join(SWEEP_RES, f"SWEEP-EXTEND-{key}-PROD{sid_suffix}", "sweep_summary.json")
    return sp if os.path.exists(sp) else None


def analyze_inflection(summary_path, key):
    s = json.load(open(summary_path, encoding="utf-8"))
    tiers = sorted([t for t in s.get("tiers", []) if t.get("status", "").startswith("completed")],
                   key=lambda t: int(t["concurrency"]))
    if not tiers:
        return None, []
    rows = []
    for t in tiers:
        fl = t.get("flat") or {}
        err = fl.get("error_rate") or 0
        ttft_p95 = fl.get("ttft_p95_ms")
        p95 = fl.get("p95_ms")
        ok = (err <= ERR_MAX_PCT and
              ttft_p95 is not None and ttft_p95 <= TTFT_P95_MAX_MS and
              p95 is not None and p95 <= LAT_P95_MAX_MS)
        rows.append({"c": int(t["concurrency"]), "ok": ok,
                     "err": err, "ttft_p95": ttft_p95, "p95": p95,
                     "rps": fl.get("rps"), "tok_s": fl.get("tok_s")})
    infl = 0
    for r in rows:
        if r["ok"]:
            infl = r["c"]
        else:
            break
    return (infl or None), rows


def _round_kimi(c):
    c = min(c, TOTAL_LIM["KIMI"])
    return max(8, round(c / 8) * 8)


def update_plans_for_inflexion(key, infl):
    changes = []
    total = TOTAL_LIM[key]
    cap = lambda c: min(c, total)

    def water_tiers(base):
        if key == "KIMI":
            t = [_round_kimi(round(base * p)) for p in (0.3, 0.7, 0.9)]
        else:
            t = [max(1, min(total, round(base * p))) for p in (0.3, 0.7, 0.9)]
        return sorted(set(t)) if len(set(t)) == 3 else t

    pd = os.path.join(BUNDLE, "plans", key)
    for fn in sorted(os.listdir(pd)):
        fp = os.path.join(pd, fn)
        p = json.load(open(fp, encoding="utf-8"))
        sc = p.get("scenario") or ""
        dirty = False
        if sc in ("WATER_DS", "WATER_AGENT"):
            new = water_tiers(infl)
            if p.get("tiers") != new:
                changes.append(f"{fn}: tiers {p.get('tiers')} -> {new}")
                p["tiers"] = new
                dirty = True
        elif sc == "SOAK":
            new = [cap(round(infl * 0.9))]
            if p.get("tiers") != new:
                changes.append(f"{fn}: tier {p.get('tiers')} -> {new}")
                p["tiers"] = new
                dirty = True
        elif sc == "MIXED":
            new = cap(round(infl * 0.9))
            if p.get("conc") != new:
                changes.append(f"{fn}: conc {p.get('conc')} -> {new}")
                p["conc"] = new
                dirty = True
        elif sc == "BURST":
            nb = max(2, cap(round(infl * 0.15)))
            ns = cap(round(infl * 1.6))
            if p.get("base_conc") != nb or p.get("burst_conc") != ns:
                changes.append(f"{fn}: base {p.get('base_conc')}->{nb}, burst {p.get('burst_conc')}->{ns}")
                p["base_conc"], p["burst_conc"] = nb, ns
                dirty = True
        if dirty:
            with open(fp, "w", encoding="utf-8") as f:
                json.dump(p, f, ensure_ascii=False, indent=1)
    return changes


def scenario_order(p):
    order = {"WARMUP": 1, "BASELINE": 2, "TTFT_GRID_SHORT": 3, "TTFT_GRID_LONG": 4,
             "BURST": 5, "LONGTEXT": 6, "DENSE": 7, "SOAK": 8, "MIXED": 9,
             "WATER_DS": 10, "WATER_AGENT": 11}
    return order.get(p.get("scenario") or "", 99)


def scenario_done(p):
    sid, runner = p["sid"], p["runner"]
    out_dir = os.path.join(RESULTS, sid)
    if runner == "sweep":
        need = len(p.get("tiers") or []) + len(p.get("expand") or [])
        ok = 0
        for c in (p.get("tiers") or []) + (p.get("expand") or []):
            fp = os.path.join(out_dir, f"c{c}.json")
            if os.path.exists(fp):
                try:
                    if json.load(open(fp, encoding="utf-8")).get("status", "").startswith("completed"):
                        ok += 1
                except Exception:
                    pass
        return ok >= need and need > 0, ok, need
    if runner == "agent":
        need = len(p.get("tiers") or [])
        ok = 0
        for c in (p.get("tiers") or []):
            fp = os.path.join(out_dir, f"agent_c{c}.json")
            if os.path.exists(fp):
                try:
                    if json.load(open(fp, encoding="utf-8")).get("status", "").startswith("completed"):
                        ok += 1
                except Exception:
                    pass
        return ok >= need and need > 0, ok, need
    if runner in ("burst", "mixed"):
        fp = os.path.join(out_dir, f"{runner}.json")
        return os.path.exists(fp), (1 if os.path.exists(fp) else 0), 1
    return False, 0, 0


def run_one(p):
    runner = p["runner"]
    sid = p["sid"]
    plan_file = os.path.join(BUNDLE, "plans", sid.split("-")[1], f"{sid}.json")
    log(f"=== SCENARIO START {sid} ({p.get('title')}) ===")
    if runner == "sweep":
        cmd = [PY, os.path.join(BUNDLE, "bin", "sweep_orchestrator.py"), plan_file,
               "--resume", "--retry-bad", "1"]
        to = int(p.get("duration") or 100) * (len(p.get("tiers") or []) + len(p.get("expand") or []) + 2) + 3600
        subprocess.run(cmd, timeout=to)
    elif runner == "agent":
        for c in (p.get("tiers") or []):
            fp = os.path.join(RESULTS, sid, f"agent_c{c}.json")
            if os.path.exists(fp):
                continue
            r = subprocess.run([PY, os.path.join(BUNDLE, "bin", "agent_runner.py"), plan_file, str(c)])
            if r.returncode == 42:
                log(f"{sid} c={c} 推迟(健康探针失败)")
                break
    elif runner == "burst":
        subprocess.run([PY, os.path.join(BUNDLE, "bin", "burst_runner.py"), plan_file], timeout=7200)
    elif runner == "mixed":
        subprocess.run([PY, os.path.join(BUNDLE, "bin", "mixed_runner.py"), plan_file], timeout=7200)
    log(f"=== SCENARIO END {sid} ===")
    with open(os.path.join(HERE, "NIGHT_PROGRESS.json"), "w", encoding="utf-8") as f:
        json.dump({"last_finished": sid, "ts": time.strftime("%F %T")}, f)


def run_followup(key):
    pd_ = os.path.join(BUNDLE, "plans", key)
    if not os.path.isdir(pd_):
        log(f"[{key}] plans 目录不存在, 跳过")
        return
    plans = []
    for fn in sorted(os.listdir(pd_)):
        p = json.load(open(os.path.join(pd_, fn), encoding="utf-8"))
        if p.get("runner") in ("sweep", "agent", "burst", "mixed"):
            plans.append(p)
    plans.sort(key=scenario_order)
    for p in plans:
        ok, have, need = scenario_done(p)
        if ok:
            log(f"[{p['sid']}] 已完成 {have}/{need}, 跳过")
            continue
        run_one(p)
        ok, have, need = scenario_done(p)
        if not ok:
            log(f"[{p['sid']}] 档位不全 {have}/{need}, 补跑一轮")
            run_one(p)


def model_summary(sp):
    out = []
    s = json.load(open(sp, encoding="utf-8"))
    for t in sorted(s.get("tiers", []), key=lambda x: int(x["concurrency"])):
        fl = t.get("flat") or {}
        out.append((int(t["concurrency"]), fl.get("error_rate"), t.get("status")))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gate", default=GATE)
    args = ap.parse_args()

    log("=== NIGHT PIPELINE v2 START (GLM 后置门禁版) ===")
    wait_gate(args.gate)

    infl = {}
    rows_all = {}
    ds_skipped = False

    # P1: EXTEND（GLM 跳过, KIMI 断点续跑, DS 等渠道恢复）
    for key in MODELS_EXTEND:
        plan = os.path.join(HERE, "plans", f"SWEEP-EXTEND-{key}-PROD.json")
        if key == "DS":
            while time.strftime("%H:%M") < DS_RETRY_UNTIL:
                if probe_model(plan):
                    break
                log(f"[DS] 渠道不可用(503), 10min 后重探(截止 {DS_RETRY_UNTIL})")
                time.sleep(600)
            if not probe_model(plan):
                log(f"[DS] {DS_RETRY_UNTIL} 后渠道仍不可用, DS EXTEND 与后续场景留给白天补跑")
                ds_skipped = True
                continue
        sp = run_extend(key)
        if sp:
            c, rows = analyze_inflection(sp, key)
            infl[key], rows_all[key] = c, rows
            log(f"[{key}] EXTEND 完成, 档位判定: "
                + ", ".join(f"c{r['c']}{'✓' if r['ok'] else '✗'}" for r in rows)
                + f" → 体验拐点 {c or 'N/A'}")
        else:
            log(f"[{key}] EXTEND 无产物!")

    # GLM: R1 已跑完(异常留档), 计入档案但不允许其参与"改档"
    glm_r1 = os.path.join(SWEEP_RES, "SWEEP-EXTEND-GLM-PROD", "sweep_summary.json")
    if os.path.exists(glm_r1):
        _, rows_all["GLM"] = analyze_inflection(glm_r1, "GLM")
        infl["GLM"] = None
        log("[GLM] 首轮 EXTEND 已留档(8 档错误率 77-91%), 不入拐点改档, 留待 P5 门禁复跑")

    # P2/P3: 拐点落盘 + 计划改写(只有 KIMI/DS 出拐点才可能触发)
    with open(os.path.join(HERE, "NIGHT_INFLECTION.json"), "w", encoding="utf-8") as f:
        json.dump({"ts": time.strftime("%F %T"), "water_old": WATER,
                   "inflection": infl, "rows": rows_all,
                   "note": "GLM 为 R1 数据; 门禁 R2 结果见 NIGHT_GLM_GATE.json"},
                  f, ensure_ascii=False, indent=1)
    for key, c in infl.items():
        if c and c > WATER.get(key, 0):
            log(f"[{key}] 拐点 {WATER.get(key)} → {c}, 改写后续场景并发")
            for line in update_plans_for_inflexion(key, c):
                log(f"  改档: {line}")
        elif c:
            log(f"[{key}] 拐点 {c} 未超旧水位 {WATER.get(key)}, 计划不改")
        else:
            log(f"[{key}] 无有效拐点, 计划不改")

    # P4: 后续场景 KIMI → DS（GLM 等待门禁）
    for key in MODELS_SCEN:
        if key == "DS" and ds_skipped:
            log("[DS] 渠道不可用, 场景留白天")
            continue
        log(f"=== {key} 后续场景开始 ===")
        run_followup(key)

    # P5: GLM 门禁复跑 R2（全套档位, 独立 sid, R1 数据不动）
    log("=== GLM 门禁复跑(R2) 开始 ===")
    src = json.load(open(os.path.join(HERE, "plans", "SWEEP-EXTEND-GLM-PROD.json"), encoding="utf-8"))
    src["sid"] = "SWEEP-EXTEND-GLM-PROD-R2"
    r2_plan = os.path.join(HERE, "plans", "SWEEP-EXTEND-GLM-PROD-R2.json")
    with open(r2_plan, "w", encoding="utf-8") as f:
        json.dump(src, f, ensure_ascii=False, indent=1)
    sp2 = run_extend("GLM", sid_suffix="-R2")

    gate = {"gate_tier": GLM_GATE_TIER, "gate_err_max": GLM_GATE_ERR_MAX,
            "ts": time.strftime("%F %T")}
    if sp2:
        rows2 = model_summary(sp2)
        gate["rows"] = [{"c": c, "err": e, "status": s} for c, e, s in rows2]
        c256 = next((e for c, e, s in rows2 if c == GLM_GATE_TIER), None)
        gate["c256_err"] = c256
        if c256 is not None and c256 <= GLM_GATE_ERR_MAX:
            gate["verdict"] = "PASS"
            log(f"[GLM] 门禁通过: c256 错误率 {c256}% ≤ {GLM_GATE_ERR_MAX}%, 继续跑 GLM 后续场景")
            run_followup("GLM")
        else:
            gate["verdict"] = "SKIP-ALL-GLM"
            log(f"[GLM] 门禁未过: c256 错误率 {c256}% （阈值 {GLM_GATE_ERR_MAX}%）, "
                "按用户指示 GLM 全部场景不跑")
    else:
        gate["verdict"] = "R2-NO-OUTPUT"
        gate["c256_err"] = None
        log("[GLM] 门禁复跑无产物, 保守起见 GLM 场景不跑")

    if gate["verdict"] != "PASS":
        with open(os.path.join(HERE, "NIGHT_GLM_SKIPPED"), "w", encoding="utf-8") as f:
            f.write(json.dumps(gate, ensure_ascii=False, indent=1) + "\n")

    # P6: 门禁结果 + 总标记
    with open(os.path.join(HERE, "NIGHT_GLM_GATE.json"), "w", encoding="utf-8") as f:
        json.dump(gate, f, ensure_ascii=False, indent=1)
    summary = {"ts": time.strftime("%F %T"), "ds_skipped": ds_skipped,
               "glm_verdict": gate["verdict"], "inflection": infl}
    with open(os.path.join(HERE, "NIGHT_DONE"), "w", encoding="utf-8") as f:
        f.write(time.strftime("%F %T") + " " + json.dumps(summary, ensure_ascii=False) + "\n")
    log("=== NIGHT PIPELINE v2 DONE ===")


if __name__ == "__main__":
    main()
