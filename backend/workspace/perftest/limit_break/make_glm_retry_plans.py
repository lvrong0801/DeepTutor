"""GLM 阶梯重测 plan 生成器 — 只对错误档位重测, 5 key 池化
用户钦定 (2026-11-09):
  1. 5 key = creds.API_KEYS[K1..K5]
  2. 复测范围只跑出现错误率飙升的档位 — GLM-DS 是 c224/c256, GLM-AGENT 出错档位也复测
  3. KIMI 跑完后再起复测, 不打乱当前进度
"""
from __future__ import annotations
import json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from creds import API_KEYS, MODEL_IDS

HERE = Path(__file__).resolve().parent
OUT_LOCAL = HERE / "plans_retry"
OUT_LOCAL.mkdir(exist_ok=True)

GLM_KEYS = [API_KEYS[k] for k in ("K1","K2","K3","K4","K5")]

# V2 stuck_rule 一致
STUCK_RULE = {
    "consecutive": 2,
    "error_rate_pct": 50.0,
    "ttft_p99_ms": 30000,
    "rps_drop_ratio": 0.3,
}

# GLM 错误档位 (2026-11-09 实测)
# DS: c224 err=82.83%, c256 err=73.57% → 这两档就是错误现场, 重测就起这两档
RETRY_DS_TIERS = [224, 256]

# AGENT 还没跑完, 但用户说"只跑出现错误率飙升的档位" — 等今晚 driver 跑完看
# GLM-AGENT 跑出来的错误档位再补; 现在不知道哪档错, 先放空数组,
# runner 跑完 GLM-AGENT 后看 _adaptive_state.json 里 history 中 error_rate>5% 的档
# 自动塞到 RETRY_AGENT_TIERS 里 (由 runner 动态决定, 或 make_retry_agent_plan() 生成)

def make_plan(sid: str, scenario: str, runner: str, tiers: list[int],
              max_tokens: int, prompt: str = "用三句话解释什么是性能测试") -> dict:
    plan = {
        "sid": sid,
        "scenario": scenario,
        "title": f"GLM 错误率重测 ({scenario}) — 5 key 池化, 只对错误档复测",
        "url": "http://39.107.51.102:50002/v1/chat/completions",
        "model": MODEL_IDS["GLM"],
        "seed_tiers": tiers,
        "step": 32,
        "advisory_cap": max(tiers),
        "hard_cap": max(tiers),
        "stuck_rule": STUCK_RULE,
        "duration": 900,
        "read_timeout": 1800,
        "cooldown": 30,
        "outputs_dir": "/root/perftest/all_v2/results_limit_break",
        "per_key_limit": 512,
        "min_success_ratio": 0.0,
        "results_tag": "limit_break_v2_retry",
        "notes": {
            "stage": "limit_break_v2_retry_glm",
            "purpose": "GLM 高并发错误率复测 — 5 key 池化 + 错误档位重跑",
            "original_failure": "S-GLM-WATER_DS c224=82.83% c256=73.57% (空 stream chunk)",
            "design": "5 key 摊开 quota, 加 errlog.jsonl 抓 err_class 分布",
            "user_prompt": "restried only on failed tiers",
        },
        "tiers": tiers,
        "api_key": GLM_KEYS[0],
        "api_keys": GLM_KEYS,
        "n_keys_to_run": len(GLM_KEYS),
        "runner": runner,
        "prompt": prompt,
        "max_tokens": max_tokens,
    }
    if runner == "agent":
        plan["system_scale"] = 1600
        plan["think_time"] = [1.5, 4.0]
    return plan


def write_plan(plan: dict) -> Path:
    fp = OUT_LOCAL / f"{plan['sid']}.json"
    fp.write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")
    return fp


def main() -> list[Path]:
    plans = []
    # DS 形态: 错误档 224/256
    p1 = make_plan("S-GLM-WATER_DS-RETRY", "WATER_DS", "sweep",
                   tiers=RETRY_DS_TIERS, max_tokens=512,
                   prompt="用三句话解释什么是性能测试")
    plans.append(write_plan(p1))

    # AGENT 形态: 由后续 wait_driver_done.py 从 _adaptive_state.json 抽出
    # error_rate>5% 的档后调用 make_retry_agent_plan(tiers) 补;
    # 这里只先放空 ds 模式 Plan, AGENT 待 runner 接力

    return plans


def make_retry_agent_plan(failed_tiers: list[int]) -> Path:
    """GLM-AGENT 错误档复测 — 在 driver 跑完后调用"""
    assert failed_tiers, "failed_tiers must not be empty"
    p = make_plan("S-GLM-WATER_AGENT-RETRY", "WATER_AGENT", "agent",
                  tiers=sorted(set(failed_tiers)), max_tokens=320,
                  prompt="")  # agent 用 system_scale, prompt 从 prompts/ 读
    return write_plan(p)


if __name__ == "__main__":
    # 默认行为: 只产 DS plan. AGENT 由 _glm_pick_agent_failed_tiers 流程后续调用
    # 如果命令行带 --agent-tiers "c288,c320", 就直接也产 AGENT plan
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent-tiers", default="", help="逗号分隔的 AGENT 错误档(可选, 由 state.json 自动抽取时无需)")
    args = ap.parse_args()
    plans = main()
    print(f"[RETRY] DS plan: {plans[0]}")
    if args.agent_tiers:
        tiers = [int(s.strip().lstrip('c')) for s in args.agent_tiers.split(",") if s.strip()]
        agent_p = make_retry_agent_plan(tiers)
        print(f"[RETRY] AGENT plan: {agent_p}")
