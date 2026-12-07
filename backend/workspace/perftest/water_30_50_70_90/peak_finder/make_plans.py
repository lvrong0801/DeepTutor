# -*- coding: utf-8 -*-
"""DS + GLM 高并发补测 plan 生成器(2026-11-08)

目标:定位 DS/GLM 在 WATER_DS / WATER_AGENT 两形态下的**真实产能拐点**,
新拐点判据:TTFT p95 > 2000ms 或 TTFT_avg > 2000ms(用户钦定"ttfp要求小于2秒")。

为什么需要补测:
- 4T 实测 DS-WATER_DS c101 rps=65.11 TTFT_avg=573ms 仍上涨,锚 112 是 59 场景
  判读的旧值,4T 数据下根本没触拐;
- DS-WATER_AGENT c130 TTFT_avg=1234ms 接近 SLO,再往上探才能定位真拐;
- GLM-WATER_DS c103 TTFT_avg=384ms 也仍健康。

档位设计(永远向上探,不复测已测档):
  WATER_DS (evalscope,单 key 上限 256):
    DS:  c128 / c160 / c192 / c224   (贴 DS 单 key 上限 256)
    GLM: c128 / c160 / c192 / c224   (GLM 单 key 也是 256,留 32 头room)
  WATER_AGENT (agent_runner, DS 单 key 256 / GLM 单 key 256):
    DS:  c144 / c176 / c208
    GLM: c200 / c224 / c256

档位时长 1800s/档,共 14 档 ≈ 14×30min = 7h(含档间冷场 + 场景间冷场,
预计 ~7.5h 完工,从 09:00 起跑 → ~16:30 出全部数据)。

每档判据(写入 inflection.judgment_basis 供报告引用):
  ttft_p95_ms > 2000 | ttft_avg_ms > 2000 | err>1% | rps 较峰值回落>10%

部署位置:
  本地: backend/workspace/perftest/water_30_50_70_90/peak_finder/plans/<MODEL>/
  远端: /root/perftest/all_v2/plans_peak/<MODEL>/
  结果: /root/perftest/all_v2/results_ds_glm_peak/
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PLANS_ROOT = os.path.join(HERE, "plans")
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
from creds import GW_CHAT, MODEL_IDS, API_KEYS  # noqa: E402

ROOT_REMOTE = "/root/perftest/all_v2"
R_RESULTS = ROOT_REMOTE + "/results_ds_glm_peak"

# 拐点判据(用户钦定):ttfp < 2s = TTFT p95/avg 不得破 2000ms
JUDGMENT = ("TTFT p95 > 2000ms 或 TTFT_avg > 2000ms(用户钦定 ttfp<2s) "
            "或 err>1% 或 rps 较峰值回落>10%")

PLANS_SPECS = [
    # (model_key, scenario, tiers, base_note)
    ("DS",  "WATER_DS",    [128, 160, 192, 224],
        "DS-WATER_DS 4T 已测至 c101 rps=65.11 仍上涨,锚 112 偏保守;"
        "本轮向上探 c128-c224,定位真实产能拐"),
    ("DS",  "WATER_AGENT", [144, 176, 208],
        "DS-WATER_AGENT 4T 已测至 c130 TTFT_avg=1234ms 刚破 SLO,"
        "rps 仍涨,锚 144 偏保守;本轮 c144-c208 定位真拐"),
    ("GLM", "WATER_DS",    [128, 160, 192, 224],
        "GLM-WATER_DS 4T 已测至 c103 TTFT_avg=384ms rps 仍稳;"
        "锚 114 来自 59 场景 c129 TTFT×9.6 跳变,需在 c128-c224 复测"),
    ("GLM", "WATER_AGENT", [200, 224, 256],
        "GLM-WATER_AGENT 4T 已测至 c182,锚 202 为体验拐;"
        "本轮 c200-c256 上限贴 GLM 单 key 256"),
    # KIMI 用户钦定:不看单 key 限流,用 3 key 总分片(总并发上限 192)
    # 把 KIMI 当总并发口径下的普通模型,看真实拐点在哪
    ("KIMI", "WATER_DS",    [48, 96, 144, 192],
        "KIMI-WATER_DS 4T c34 仍涨;"
        "用户钦定:不看单 key 限流,看 3 key 总分片(总并发上限 192)口径下的真实拐;"
        "探 c48-c192 满打贴顶,定位 KIMI 在总并发口径下什么时刻真拐"),
    ("KIMI", "WATER_AGENT", [128, 160, 192],
        "KIMI-WATER_AGENT 4T c104 TTFT_avg=1838ms 贴 SLO;"
        "总并发口径下,探 c128-c192 看 KIMI-Agent 什么时候真拐"),
]

WATER_DS_PROMPT = "用三句话解释什么是性能测试"
WATER_DS_MAX_TOKENS = 512
AGENT_MAX_TOKENS = 320
AGENT_SYS_SCALE = 1600
AGENT_THINK_TIME = [1.5, 4.0]


def plan_of(model_key: str, scenario: str, tiers: list[int], note: str) -> dict:
    model_id = MODEL_IDS[model_key]
    sid = f"S-{model_key}-{scenario}-PEAK"
    base = {
        "sid": sid,
        "scenario": scenario,
        "url": GW_CHAT,
        "model": model_id,
        "api_key": API_KEYS["K1"],
        "api_keys": list(API_KEYS.values()),
        "tiers": tiers,
        "duration": 1800,
        "read_timeout": 600,
        "cooldown": 20,
        "outputs_dir": R_RESULTS,
        "per_key_limit": 256,
        "results_tag": "peak_ds_glm",
        "inflection": {
            "anchor": None,
            "judgment_basis": JUDGMENT,
            "note": note,
        },
    }
    if scenario == "WATER_DS":
        base.update({
            "title": "DS/GLM 真实产能拐定位(数据集口径,TTFT<2s)",
            "runner": "sweep",
            "prompt": WATER_DS_PROMPT,
            "max_tokens": WATER_DS_MAX_TOKENS,
        })
    else:
        base.update({
            "title": "DS/GLM 真实产能拐定位(Agent 调用形态,TTFT<2s)",
            "runner": "agent",
            "system_scale": AGENT_SYS_SCALE,
            "think_time": AGENT_THINK_TIME,
            "max_tokens": AGENT_MAX_TOKENS,
        })
    return base


def main() -> None:
    written = []
    for model_key, scenario, tiers, note in PLANS_SPECS:
        plan = plan_of(model_key, scenario, tiers, note)
        out_dir = os.path.join(PLANS_ROOT, model_key)
        os.makedirs(out_dir, exist_ok=True)
        out_path = os.path.join(out_dir, plan["sid"] + ".json")
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(plan, f, ensure_ascii=False, indent=1)
        written.append(out_path)
        print(f"wrote {out_path}  tiers={tiers}")
    print(f"\ntotal {len(written)} plans")


if __name__ == "__main__":
    main()
