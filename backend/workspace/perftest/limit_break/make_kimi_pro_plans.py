# -*- coding: utf-8 -*-
"""LIMIT_BREAK_KIMI_PRO — Kimi-K3.1-Pro 首测极限探 plan 生成器 (产物已在 git 工作区, 本脚本只作再生成入口)

与 make_limit_plans.py 的差异:
1. 模型仅 KIMI_PRO (Kimi-K3.1-Pro), 网关 ID 大小写逐字
2. seed 档位 = 1..128 翻倍 (首测无已知水位), 之后 +32
3. advisory_cap = None (不限定总并发, 由 stuck_rule 探顶)
4. 低并发档 (c<=16) 窗口 600s (单流基线性质, 900s 浪费)
5. 结果目录独立 results_limit_break_kimi_pro (不与 DS/GLM/KIMI 混)
6. 单 key (K1), 撞单 key 上限出现 quota 502 时由仪表盘区分"撞配额"与"撞模型墙
    ——新模型产能未知, 先把真实水位测出来, 需要再增发 key 做并联)"

跑法:  python make_kimi_pro_plans.py
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
from creds import GW_CHAT, API_KEYS  # noqa: E402

PRO_DIR = HERE / "plans" / "KIMI_PRO"
R_RESULTS = "/root/perftest/all_v2/results_limit_break_kimi_pro"

MODEL_ID_PRO = "Kimi-K3.1-Pro"        # 网关 ID (大小写敏感, 首测待 /v1/models 证实)
GRAFANA_LABEL_PRO = "kimi-k3.1-pro"   # sglang 侧 model_name (全小写)

SEED = [1, 2, 4, 8, 16, 32, 64, 128]  # c1 起步翻倍, 到 c128 后 +32
STEP = 32

WATER_DS_PROMPT = "用三句话解释什么是性能测试"
WATER_DS_MAX_TOKENS = 512
AGENT_MAX_TOKENS = 320
AGENT_SYS_SCALE = 1600
AGENT_THINK_TIME = [1.5, 4.0]

COMMON = {
    "url": GW_CHAT,
    "model": MODEL_ID_PRO,
    "model_key": "KIMI_PRO",
    "seed_tiers": SEED,
    "step": STEP,
    "starting_step": "x2",
    "advisory_cap": None,
    "hard_cap": None,
    "stuck_rule": {"consecutive": 2, "error_rate_pct": 50.0,
                   "ttft_p99_ms": 30000, "rps_drop_ratio": 0.3},
    "abort_rule": {"error_rate_pct": 80.0, "ttft_p99_ms": 60000},
    "duration": 900,
    "read_timeout": 1800,
    "cooldown": 30,
    "tier_duration_low": 600, "tier_duration_low_max_conc": 16,
    "outputs_dir": R_RESULTS,
    "per_key_limit": None,
    "min_success_ratio": 0.0,
    "results_tag": "limit_break_kimi_pro_v1",
    "api_key": API_KEYS["K1"],
    "api_keys": [API_KEYS["K1"]],
}


def plan_of(kind: str) -> dict:
    sid = f"S-KIMI_PRO-{kind}-LIMIT"
    base = dict(COMMON)
    base["sid"] = sid
    base["scenario"] = kind
    base["title"] = (f"Kimi-K3.1-Pro {'数据集' if kind == 'WATER_DS' else 'Agent'}形态 "
                     f"首测极限压测 (c1 起步翻倍→c128 后 +32, 撞产能墙自动停)")
    base["tiers"] = list(SEED)
    if kind == "WATER_DS":
        base.update({"runner": "sweep", "prompt": WATER_DS_PROMPT,
                     "max_tokens": WATER_DS_MAX_TOKENS})
    else:
        base.update({"runner": "agent", "system_scale": AGENT_SYS_SCALE,
                     "think_time": AGENT_THINK_TIME, "max_tokens": AGENT_MAX_TOKENS})
    return base


def main() -> None:
    PRO_DIR.mkdir(parents=True, exist_ok=True)
    for kind in ("WATER_DS", "WATER_AGENT"):
        plan = plan_of(kind)
        fp = PRO_DIR / f"{plan['sid']}.json"
        fp.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"wrote {fp.relative_to(HERE)}  seed={SEED}  step={STEP}  "
              f"advisory_cap=None  keys=1  model={MODEL_ID_PRO}")


if __name__ == "__main__":
    main()
