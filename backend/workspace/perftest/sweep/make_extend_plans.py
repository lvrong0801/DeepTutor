#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成三模型「并发极限扩展扫荡（256-480，档间 300s 静置，多 key 分片）」计划 + 远程执行脚本

背景（2026-11-04 排查后制定）：
    GLM-5.3 在 352/384/416 并发档连续两轮 74%—92% 错误率、448/480 恢复 0%，
    怀疑是上一档队列堆积 + 限流计数未及时衰减，导致下一档被限流自激误伤。
    原扩展扫荡设计为档间 cooldown=20 秒，不足以排空队列。
    本场景按"每档结束后强制 300 秒静置"，确认服务端泄压、限流计数归位后再发下一档。

并发硬限制（2026-11-04 17:42 用户核定，网关按 key 限流）：
    模型           单key上限  总并发上限
    DS             256        1024
    GLM-5.3        256         512
    Kimi-K3         64         128
    Qwen3.8-27B    128         256
    → 超过单 key 上限的档位由 sweep_orchestrator 拆成多 key 子进程分片跑（api_keys + per_key_limit）。

用法:
    python make_extend_plans.py --env prod

产出:
    plans/SWEEP-EXTEND-{DS/GLM/KIMI}-PROD.json    三个模型的场景计划（含 api_keys/per_key_limit）
    run_sweep_extend_prod.sh                      远程逐模型串行执行脚本
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from creds import GW_CHAT, KEY_LIST, MODEL_IDS, R_RESULTS_EXTEND  # noqa: E402

# key 池来自 creds.py（唯一凭据源, 2026-11-04 用户指示）
KEYS = KEY_LIST

MODELS = [
    # (key, model, per_key_limit, total_limit)
    ("DS", MODEL_IDS["DS"], 256, 1024),
    ("GLM", "GLM-5.3", 256, 512),
    ("KIMI", "Kimi-K3", 64, 128),
]

ENVS = {
    "prod": {
        "url": GW_CHAT,
        "outputs_dir": R_RESULTS_EXTEND,
    },
}

TIERS = [256]               # 扩展扫荡起点（与原扫描资料交界处，做新对照）
EXPAND = [288, 320, 352, 384, 416, 448, 480]
POST_TIER_COOLDOWN = 300    # 档间静置（服务端泄压 + 限流计数衰减）
COOLDOWN = 20               # 常规冷却（预处理期间收尾）
DURATION = 100              # 每档定窗
MAX_TOKENS = 512
PROMPT = "用三句话解释什么是性能测试"

# 各模型扩展档上限裁剪：总并发上限以内的档位才保留（DS 1024 全保留、GLM 截到 512、KIMI 截到 128）
# 注意 KIMI：单 key 64、总 128 → 256-480 档全部超总上限，EXTEND-KIMI 改为 48/56/64/96/128 阶梯
KIMI_TIERS = [48, 56, 64]
KIMI_EXPAND = [80, 96, 112, 128]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", default="prod", choices=list(ENVS))
    args = ap.parse_args()
    env = ENVS[args.env]

    plans_dir = os.path.join(HERE, "plans")
    os.makedirs(plans_dir, exist_ok=True)
    names = []
    for key, model, per_lim, total_lim in MODELS:
        if key == "KIMI":
            tiers, expand = KIMI_TIERS, KIMI_EXPAND
        else:
            tiers = TIERS[:1] + [c for c in TIERS[1:] if c <= total_lim]
            expand = [c for c in EXPAND if c <= total_lim]
        plan = {
            "sid": f"SWEEP-EXTEND-{key}-PROD",
            "display": model,
            "model": model,
            "url": env["url"],
            "api_key": KEYS[0],
            "api_keys": KEYS,          # 多 key 分片：orchestrator 按档位并发自动拆
            "per_key_limit": per_lim,  # 单 key 并发上限（超则拆分片）
            "max_tokens": MAX_TOKENS,
            "duration": DURATION,
            "read_timeout": 600,
            "prompt": PROMPT,
            "outputs_dir": env["outputs_dir"],
            "tiers": tiers,
            "expand": expand,
            "cooldown": COOLDOWN,
            "post_tier_cooldown": POST_TIER_COOLDOWN,
        }
        path = os.path.join(plans_dir, f"{plan['sid']}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(plan, f, ensure_ascii=False, indent=1)
        names.append(f"plans/{os.path.basename(path)}")
        n_tiers = len(tiers) + len(expand)
        print(f"写计划: {path} | {n_tiers} 档 {tiers + expand} | 单key上限 {per_lim} 总上限 {total_lim}"
              f" | 档间静置 {POST_TIER_COOLDOWN}s")

    script = os.path.join(HERE, "run_sweep_extend_prod.sh")
    lines = [
        "#!/usr/bin/env bash",
        "set -u",
        'cd "$(dirname "$0")"',
        "unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY all_proxy",
        "export NO_PROXY='*' no_proxy='*'",
        "PY=${PY:-/root/perftest/server_bundle_scenarios/.venv/bin/python}",
        "",
        "# 三模型逐模型串行，档间 20s 常规冷却 + 300s 静置；超单key上限的档位自动多 key 分片",
        f"for plan in {' '.join(names)}; do",
        '  echo "=== $(date +%T) === $plan ==="  | tee -a run_sweep_extend.log',
        '  $PY sweep_orchestrator.py "$plan" --resume --retry-bad 1 2>&1 | tee -a run_sweep_extend.log',
        "done",
    ]
    with open(script, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(script, 0o755)
    print("写脚本:", script)
    print("时长估算（每模型）: 8 档 × (100s 定窗 + 20s 冷却 + 300s 静置) ≈ 56 min；三模型串行 ≈ 2.8 h")


if __name__ == "__main__":
    main()
