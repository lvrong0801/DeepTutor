# -*- coding: utf-8 -*-
"""按真实拐 anchor 生成 WATER_DS / WATER_AGENT 30/50/70/90% × 30min v2 plans

输入: results_ds_glm_peak/*/* 21 档实测数据
输出: plans_water_v2/{DS,GLM,KIMI}/S-*-WATER_{DS,AGENT}-V2.json (6 个)

逻辑:
1. 扫描 results_ds_glm_peak/ 下每个 plan 的所有档位结果
2. 按"TTFT p95 > 2000ms 或 TTFT_avg > 2000ms 或 err > 1% 或 rps 拐点回落 >10%"判,
   定位真实拐并取 anchor(若都不触,取已测最大档)
3. 各模型 (anchor × [0.30, 0.50, 0.70, 0.90]) 生成 v2 档位(同样 4 档 × 30min)
4. WATER_DS / WATER_AGENT 同 4T 参数(prompt/system_scale/think_time/max_tokens)
5. 结果写 results_water_v2/(独立目录,不覆盖 4T)
"""
from __future__ import annotations

import glob
import json
import os
import sys
from typing import Optional

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from creds import GW_CHAT, MODEL_IDS, API_KEYS  # noqa: E402

ROOT_REMOTE = "/root/perftest/all_v2"
R_RESULTS_V2 = ROOT_REMOTE + "/results_water_v2"
LOCAL_PLANS = os.path.join(HERE, "plans_water_v2")

TTFT_SLO_MS = 2000  # 用户钦定 ttfp<2s

# WATER_DS / WATER_AGENT 参数(与 4T 相同)
WATER_DS_PROMPT = "用三句话解释什么是性能测试"
WATER_DS_MAX_TOKENS = 512
AGENT_MAX_TOKENS = 320
AGENT_SYS_SCALE = 1600
AGENT_THINK_TIME = [1.5, 4.0]


def evalscope_tier(conc: int, path: str) -> dict:
    d = json.load(open(path, encoding="utf-8"))
    m = d.get("metrics", {})
    f = d.get("flat", {})
    return {
        "conc": conc,
        "rps": m.get("Req Throughput (req/s)", 0),
        "err_count": m.get("Failed Requests", 0),
        "total": m.get("Total Requests", 0),
        "ttft_avg_ms": m.get("Avg TTFT (ms)", 0),
        "ttft_p95_ms": f.get("ttft_p95_ms", 0),
    }


def agent_tier(conc: int, path: str) -> dict:
    d = json.load(open(path, encoding="utf-8"))
    f = d.get("flat", d)
    return {
        "conc": conc,
        "rps": f.get("rps", 0),
        "err_count": f.get("err_count", 0),
        "total": f.get("total", 0),
        "ttft_avg_ms": f.get("ttft_avg_ms", 0),
        "ttft_p95_ms": f.get("ttft_p95_ms", 0),
    }


def find_anchor(tiers: list[dict]) -> dict:
    """按用户钦定判据定位真实拐。返回 {anchor, trigger, peak_rps, peak_conc}"""
    tiers = sorted(tiers, key=lambda x: x["conc"])
    if not tiers:
        return {"anchor": None, "trigger": "no_data", "peak_rps": 0, "peak_conc": 0}

    # 基线 = 最低档(tiers[0])
    base = tiers[0]
    peak_rps = base["rps"]
    peak_conc = base["conc"]

    for t in tiers[1:]:
        # err > 1%
        err_pct = (t["err_count"] * 100.0 / t["total"]) if t["total"] else 0
        if err_pct > 1.0:
            return {"anchor": t["conc"], "trigger": f"err={err_pct:.1f}%>1%",
                    "peak_rps": peak_rps, "peak_conc": peak_conc}
        # TTFT p95 > 2000
        if t["ttft_p95_ms"] > TTFT_SLO_MS:
            return {"anchor": t["conc"], "trigger": f"TTFT_p95={t['ttft_p95_ms']:.0f}ms>2s",
                    "peak_rps": peak_rps, "peak_conc": peak_conc}
        # TTFT_avg > 2000 (ttfp<2s 也覆盖 avg)
        if t["ttft_avg_ms"] > TTFT_SLO_MS:
            return {"anchor": t["conc"], "trigger": f"TTFT_avg={t['ttft_avg_ms']:.0f}ms>2s",
                    "peak_rps": peak_rps, "peak_conc": peak_conc}
        # rps 回落 >10%
        if t["rps"] < peak_rps * 0.9:
            return {"anchor": t["conc"],
                    "trigger": f"rps {peak_rps:.2f}->{t['rps']:.2f} 回落>{10}%",
                    "peak_rps": peak_rps, "peak_conc": peak_conc}
        # 仍在涨
        if t["rps"] > peak_rps:
            peak_rps, peak_conc = t["rps"], t["conc"]

    # 都没触拐 → 取已测最大档
    last = tiers[-1]
    return {"anchor": last["conc"], "trigger": "no_inflection_in_range",
            "peak_rps": peak_rps, "peak_conc": peak_conc}


def load_peak_anchor(model_key: str, scenario: str, peak_root: str) -> dict:
    """从 peak_finder 结果算某 (model, scenario) 的真实拐 anchor"""
    sub = os.path.join(peak_root, f"S-{model_key}-{scenario}-PEAK")
    files = sorted(glob.glob(os.path.join(sub, "*.json")))
    if not files:
        return {"anchor": None, "trigger": "peak_dir_missing",
                "peak_rps": 0, "peak_conc": 0, "tiers": []}

    tiers = []
    for f in files:
        bn = os.path.basename(f)
        try:
            if scenario == "WATER_DS" and bn.startswith("c") and bn.endswith(".json") \
                    and not bn.startswith("agent_"):
                conc = int(bn[1:-5])
                tiers.append(evalscope_tier(conc, f))
            elif scenario == "WATER_AGENT" and bn.startswith("agent_c"):
                conc = int(bn[len("agent_c"):-5])
                tiers.append(agent_tier(conc, f))
        except (ValueError, KeyError):
            continue

    if not tiers:
        return {"anchor": None, "trigger": "no_tiers",
                "peak_rps": 0, "peak_conc": 0, "tiers": []}

    anchor_info = find_anchor(tiers)
    anchor_info["tiers"] = tiers
    return anchor_info


def plan_of(model_key: str, scenario: str, anchor: int, anchor_info: dict) -> dict:
    tiers = [max(4, round(anchor * p)) for p in (0.30, 0.50, 0.70, 0.90)]
    sid = f"S-{model_key}-{scenario}-V2"
    note = (f"真实拐 anchor={anchor} 触发原因: {anchor_info.get('trigger', '?')}; "
            f"峰值 rps={anchor_info.get('peak_rps', 0):.2f}@c{anchor_info.get('peak_conc', 0)}")

    base = {
        "sid": sid,
        "scenario": scenario,
        "title": f"{'数据集' if scenario=='WATER_DS' else 'Agent'}水位 v2(锚 {anchor} 的 30/50/70/90% × 10min)",
        "url": GW_CHAT,
        "model": MODEL_IDS[model_key],
        "api_key": API_KEYS["K1"],
        "api_keys": list(API_KEYS.values()),
        "tiers": tiers,
        "duration": 600,
        "read_timeout": 600,
        "cooldown": 20,
        "outputs_dir": R_RESULTS_V2,
        "per_key_limit": {"DS": 256, "GLM": 256, "KIMI": 64}[model_key],
        "results_tag": "water_v2",
        "inflection": {
            "anchor": anchor,
            "trigger": anchor_info.get("trigger"),
            "judgment_basis": "TTFT p95/avg > 2000ms (用户钦定 ttfp<2s) 或 err>1% 或 rps 较峰值回落>10%",
            "note": note,
            "peak_finder_tiers": anchor_info.get("tiers", []),
        },
    }
    if scenario == "WATER_DS":
        base.update({
            "runner": "sweep",
            "prompt": WATER_DS_PROMPT,
            "max_tokens": WATER_DS_MAX_TOKENS,
        })
    else:
        base.update({
            "runner": "agent",
            "system_scale": AGENT_SYS_SCALE,
            "think_time": AGENT_THINK_TIME,
            "max_tokens": AGENT_MAX_TOKENS,
        })
    return base


def main(peak_root: str) -> None:
    os.makedirs(LOCAL_PLANS, exist_ok=True)
    all_plans = []
    for model_key in ("DS", "GLM", "KIMI"):
        model_dir = os.path.join(LOCAL_PLANS, model_key)
        os.makedirs(model_dir, exist_ok=True)
        for scenario in ("WATER_DS", "WATER_AGENT"):
            anchor_info = load_peak_anchor(model_key, scenario, peak_root)
            anchor = anchor_info.get("anchor")
            if not anchor:
                print(f"!!! {model_key}/{scenario} anchor missing ({anchor_info.get('trigger')}); skip")
                continue
            plan = plan_of(model_key, scenario, anchor, anchor_info)
            # anchor_info 不能整存 peak_finder_tiers(里面是 list of dict,行数大)
            out_path = os.path.join(model_dir, plan["sid"] + ".json")
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(plan, f, ensure_ascii=False, indent=1)
            all_plans.append((model_key, scenario, anchor, plan["tiers"], anchor_info.get("trigger")))
            print(f"wrote {out_path}  anchor={anchor}  tiers={plan['tiers']}  ({anchor_info.get('trigger')})")

    print(f"\ntotal {len(all_plans)} plans")
    with open(os.path.join(LOCAL_PLANS, "anchors_summary.json"), "w", encoding="utf-8") as f:
        json.dump([{"model": m, "scenario": s, "anchor": a, "tiers": t, "trigger": tr}
                   for (m, s, a, t, tr) in all_plans], f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    peak_root = sys.argv[1] if len(sys.argv) > 1 else \
        os.path.join(HERE, "results_ds_glm_peak")
    main(peak_root)
