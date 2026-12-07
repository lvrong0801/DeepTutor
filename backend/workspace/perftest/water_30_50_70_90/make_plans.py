#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""新场景(2026-11-07): 数据集水位线 + Agent 形态水位线 四档 30/50/70/90%

与既有 59 场景(30/70/90% 三档)完全独立:
  - 写入独立目录 water_30_50_70_90/plans/<MODEL>/S-*-WATER_{DS,AGENT}-4T.json(全新 sid,带 -4T 后缀)
  - 不碰 sweep/bundle_v2 / run_queue_all_v2,避免与已打 tag `perftest-allscenes-20261107` 混淆

档位锚点 = 2026-11-07 重判的产能拐点(用户审定方案 B: 双形态分列):
  WATER_DS    DS=112, GLM=114, KIMI=38
  WATER_AGENT DS=144, GLM=202, KIMI=115
  四档 = round(anchor × [0.30, 0.50, 0.70, 0.90])
  拐点判据: rps 回落>10% / err>1% / TTFT p95>3×基线(PERFTEST_HANDOVER §5 百度口径)
  拐点溯源: 每个 plan 的 "inflection" 字段(gen_report 直接引用)

产物: plans/<MODEL>/S-*-{WATER_DS,WATER_AGENT}-4T.json, 共 3 模型 × 2 形态 × 4 档
字段与 sweep/bundle_v2 现有 plan 完全同构(复用远端 bin/tier_runner.py + bin/agent_runner.py)。
"""
from __future__ import annotations

import json
import os
import sys

# 凭据/模型 ID 唯一真源(PERFTEST_HANDOVER §1)
sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(__file__), "..")))
from creds import (  # noqa: E402
    API_KEYS,
    CONC_LIMITS,
    GW_CHAT,
    KEY_LIST,
    MODEL_IDS,
    R_BIN,
    R_PY,
    R_RESULTS,
)

HERE = os.path.dirname(os.path.abspath(__file__))
PLANS_DIR = os.path.join(HERE, "plans")

ROOT_REMOTE = "/root/perftest/all_v2"
# 远端路径必须用正斜杠——直接拼字符串,禁 os.path.join(Windows 会生成反斜杠污染 plan)
R_PLANS = ROOT_REMOTE + "/plans_water_4t"
R_RESULTS_4T = ROOT_REMOTE + "/results_water_4t"

# 2026-11-07 拐点重估锚点(用户确认方案 B: 双形态分列)
# 数据源: sweep/results_all_v2_20261107 扫描 + PERFTEST_HANDOVER §5 拐点判据
#   (rps 回落>10% / err>1% / TTFT p95 > 3×基线 → 百度口径)
#
# 判读要点(详见下方 INFLECTION_NOTES):
#   DS   WATER_DS:    c112 (c112 rps 回落 10.7%, TTFT×1.7)c4 之后 c144 仍涨,取最早触发点
#   DS   WATER_AGENT: c144 (agent 三档 c48/112/144 全在涨未达墙,c144 ttft_avg 1523ms)
#   GLM  WATER_DS:    c114 (c129 TTFT×9.6 暴 3698ms 触发;§10 网关自激,拐在 c115~c129 之间)
#   GLM  WATER_AGENT: c202 (agent c86/202/259 全在涨未达墙,但 c259 ttft_avg 已 4.2s,取 c202)
#   KIMI WATER_DS:    c38  (c45 TTFT×3.7 跳 1931ms;per_key=64 单 key 撞顶区)
#   KIMI WATER_AGENT: c115 (agent c38/90/115 全在涨未达墙,取测试过的最大安全档)
WATERLINE = {
    "WATER_DS":    {"DS": 112, "GLM": 114, "KIMI": 38},
    "WATER_AGENT": {"DS": 144, "GLM": 202, "KIMI": 115},
}
# 拐点溯源说明 — 报告生成时引用
INFLECTION_NOTES = {
    ("DS", "WATER_DS"): "c112: rps 较 c48 涨后回落 10.7%(56.75→50.66),触发 rps 回落>10% 判据;c144 再次回升属平台震荡",
    ("DS", "WATER_AGENT"): "c144: agent 形态三档(c48/112/144)rps 均线性增长未达墙,取已测最大档为产能代理",
    ("GLM", "WATER_DS"): "c114: c129 档 TTFT×9.6 基线跳至 3698ms(触发 TTFT×3 判据),按 §10 网关限流自激记录,拐点落在 c115~c129 之间取 114",
    ("GLM", "WATER_AGENT"): "c202: agent 形态 c86/202/259 均未见 rps 回落,c259 ttft_avg 已 4.2s,取 c202 为体验拐点",
    ("KIMI", "WATER_DS"): "c38: c45 档 TTFT×3.7 基线跳至 1931ms(触发 TTFT×3 判据),per_key=64 单 key 撞顶区,拐点取 c38",
    ("KIMI", "WATER_AGENT"): "c115: agent 形态 c38/90/115 未见产能墙,c115 为已测最大档",
}
PERCENTS = [0.30, 0.50, 0.70, 0.90]

DURATION_S = 1800        # 每档 30 min,与旧 WATER 口径一致
COOLDOWN_S = 20          # 单档内 runner 的段间冷却
MIN_ELAPSED_S = 1700     # tier_valid 心跳


def tiers_of(model_key: str, kind: str) -> list[int]:
    water = WATERLINE[kind][model_key]
    per_key, total_cap = CONC_LIMITS[model_key]
    n_keys = len(KEY_LIST)
    cap = min(total_cap, per_key * n_keys)
    # PERFTEST_HANDOVER §2 并发天花板检查(保险丝)
    return sorted({min(round(water * p), cap) for p in PERCENTS})


def inflection_of(model_key: str, kind: str) -> dict:
    """拐点溯源信息,写入 plan 供 gen_report 引用"""
    return {
        "anchor": WATERLINE[kind][model_key],
        "judgment_basis": "rps 回落>10% / err>1% / TTFT p95>3×基线(PERFTEST_HANDOVER §5,百度口径)",
        "note": INFLECTION_NOTES[(model_key, kind)],
    }


def _mk_plan(model_key: str, kind: str) -> dict:
    """kind: 'WATER_DS'(runner=sweep / tier_runner.py) 或 'WATER_AGENT'(runner=agent / agent_runner.py)"""
    sid = f"S-{model_key}-{kind}-4T"
    base = {
        "sid": sid,
        "scenario": kind,
        "title": ("产能水位验证(数据集口径 30/50/70/90%×30min)" if kind == "WATER_DS"
                  else "产能水位验证(Agent 调用形态 30/50/70/90%×30min)"),
        "url": GW_CHAT,
        "model": MODEL_IDS[model_key],
        "api_key": KEY_LIST[0],
        "api_keys": KEY_LIST,
        "tiers": tiers_of(model_key, kind),
        "duration": DURATION_S,
        "read_timeout": 600,
        "cooldown": COOLDOWN_S,
        "outputs_dir": R_RESULTS_4T,   # 独立结果目录,绝对不与旧 59 场景/旧 WATER 产物混
        "per_key_limit": CONC_LIMITS[model_key][0],
        # 关键: 独立结果目录,绝对不与旧 59 场景/旧 WATER 产物混
        "results_tag": "water_4t",
        # 拐点溯源(gen_report 直接引用)
        "inflection": inflection_of(model_key, kind),
    }
    if kind == "WATER_DS":
        base.update({
            "runner": "sweep",
            "prompt": "用三句话解释什么是性能测试",
            "max_tokens": 512,
        })
    else:  # WATER_AGENT
        base.update({
            "runner": "agent",
            "system_scale": 1600,     # 沿用旧 WATER_AGENT 的 agent 形态系统 prompt 预算
            "think_time": [1.5, 4.0],  # 沿用旧 WATER_AGENT 的思考间隔
            "max_tokens": 320,
        })
    return base


def main() -> int:
    models = ["DS", "GLM", "KIMI"]
    kinds = ["WATER_DS", "WATER_AGENT"]
    written: list[str] = []
    for mkey in models:
        mdir = os.path.join(PLANS_DIR, mkey)
        os.makedirs(mdir, exist_ok=True)
        for kind in kinds:
            plan = _mk_plan(mkey, kind)
            fp = os.path.join(mdir, f"{plan['sid']}.json")
            json.dump(plan, open(fp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            written.append(fp)
            print(f"[write] {os.path.relpath(fp, HERE)}  tiers={plan['tiers']}")
    print(f"\n[done] {len(written)} plans; push 目标远端: {R_PLANS}/<MODEL>/")
    print(f"[remote bin] runner 复用 {R_BIN}/*(tier_runner.py / agent_runner.py),py={R_PY}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
