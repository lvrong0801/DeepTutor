#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""泛化性能矩阵计划生成器（客户报告的主数据源）

场景与方法参考业界公开推理性能报告的固定输入/输出长度 × 并发梯度做法，
得出可跨模型横比的基座数据，再按业务场景 SLO 算余量、给承载能力。
（只借鉴场景与方法，不引用第三方数据与机型对比。）

与既有水位场景的分工:
    本文件 = "这套机器在各类业务形态下能接多少并发"（客户报告主体，短窗扫参）
    make_all_scenarios.py = "生产水位能不能扛住"（长稳/混合/突发，内部容量验证）

用法:
    python make_gen_matrix.py --env prod --out bundle_gen [--with-128k] [--corpus-dir DIR]

产物:
    <out>/plans/<KEY>/S-<KEY>-GEN_<IO>.json     每模型每 IO 档一个计划（tiers 为并发梯度）
    <out>/prompts/<IO>.txt                      各 IO 档的固定输入（全局复用同一份字节）
    <out>/gen_matrix_summary.json               本次矩阵的点数账（多少档 × 多少并发 = 多少点）
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from creds import CONC_LIMITS, GW_CHAT, KEY_LIST, MODEL_IDS, R_RESULTS  # noqa: E402

sys.path.insert(0, HERE)
import io_profiles as IO  # noqa: E402
import prompt_synth  # noqa: E402

# GEN 的 prompt_file 部署根：压测机上的目录，固定，
# 避免本地生成时把 D:\... 写进计划（一推送就失效）。
PROMPTS_DEPLOY_ROOT = os.environ.get("GEN_PROMPTS_DEPLOY_ROOT",
                                     "/root/perftest/all_v2/bundle_gen/prompts")

MODELS = {
    "DS": {"model": MODEL_IDS["DS"], "water": 160},
    "GLM": {"model": "GLM-5.3", "water": 288},
    "KIMI": {"model": "Kimi-K3", "water": 128},
}

ENVS = {"prod": {"url": GW_CHAT, "api_key": KEY_LIST[0], "api_keys": KEY_LIST,
                 "outputs_dir": R_RESULTS}}

N_KEYS = len(KEY_LIST)


def cap_of(key):
    per_key, total = CONC_LIMITS[key]
    return min(total, per_key * N_KEYS)


def matrix_ladder(key):
    """矩阵并发梯度（以业务水位为锚，客户能直接对上容量口径）:
        低载 1/4/8/16/32/64（看曲率） → 0.75×水位 → 水位 → 1.3×水位（看饱和拐点）。
    与水位场景不同，这里必须跑到水位以外，否则报告里看不到承载边界。"""
    cap = cap_of(key)
    water = MODELS[key]["water"]

    def r4(v):
        return max(1, int(round(v / 4.0)) * 4)

    rungs = [1, 4, 8, 16, 32, 64, r4(water * 0.75), r4(water), r4(water * 1.3)]
    return sorted({c for c in rungs if 1 <= c <= cap})


def window_for(in_tok):
    """定窗上限（真正起停由请求数决定，这里只是硬超时兜底）。"""
    if in_tok <= 8192:
        return 900
    if in_tok <= 32768:
        return 1800
    return 2400


def build(out_root, env, corpus_dir, prompts_dir=None, with_128k=False):
    prompt_dir = prompts_dir or os.path.join(out_root, "prompts")
    os.makedirs(prompt_dir, exist_ok=True)
    calib = {}
    calib_fp = os.path.join(prompt_dir, "calibration.json")
    if os.path.exists(calib_fp):
        for r in json.load(open(calib_fp, encoding="utf-8")):
            calib[(r["key"], r["io"])] = r
    rows = []
    profiles = [p for p in IO.IO_PROFILES if p["id"] != "128K_1K" or with_128k]

    for key, m in MODELS.items():
        d = os.path.join(out_root, "plans", key)
        os.makedirs(d, exist_ok=True)
        ladder = matrix_ladder(key)
        for prof in profiles:
            pid = prof["id"]
            # 128K 只跑低并发档（2026-11-06 复核）:
            #   长上下文下服务端 KV 池按 token 总额分配（SGLang max_total_tokens），
            #   并发 × 序列长度不能超过池容量 —— 同样的池子，1K 档能放数百路、128K 档只能放个位数。
            #   具体能到 4 还是 8 取决于 KV 池配置（未拿到），故从 1/2/4 保守起步；
            #   跑批后若 c=4 时 token_usage 与错误率仍宽裕，再补 [8] 探顶。此限制须写进报告，否则客户会问"为何只测到 4"。
            tiers = ladder if prof["in"] <= 65536 else [1, 2, 4]
            tiers = [t for t in tiers if t <= cap_of(key)]
            pf = os.path.join(prompt_dir, f"{key}_{pid}.txt")
            if not os.path.exists(pf):
                print(f"!! 缺 prompt 文件 {pf} —— 请先在压测机跑 build_gen_prompts.py 校准", flush=True)
                continue
            c = calib.get((key, pid))
            actual = int(c["rounds"][-1]["server_tokens"]) if c else prof["in"]
            tok_src = "server_calibrated" if c else "tiktoken_estimate"
            n_lines = sum(1 for _ in open(pf, encoding="utf-8"))
            plan = {
                "sid": f"S-{key}-GEN_{pid}",
                "scenario": f"GEN_{pid}",
                "title": f"泛化矩阵 {pid}（输入 {actual} tok / 输出 {prof['out']} tok）",
                "runner": "sweep",
                "url": env["url"], "api_key": env["api_key"], "api_keys": env["api_keys"],
                "per_key_limit": CONC_LIMITS[key][0],
                "model": m["model"],
                "model_key": key,            # tier_runner 用它查单请求耗时标定、做样本预算裁剪
                "outputs_dir": env["outputs_dir"],
                "tiers": tiers,
                "duration": window_for(prof["in"]),
                "read_timeout": 1800,
                "cooldown": 15,
                "max_tokens": prof["out"],
                "io_profile": pid,
                "io_in_tok": actual,
                "io_out_tok": prof["out"],
                "io_in_tok_target": prof["in"],
                "io_tokens_source": tok_src,
                "requests_policy": "io",
                "min_success_ratio": 0.95,   # 成功数 < 预期 95% 即标低置信度（失败率高或样本不足）
                # 2026-11-06 合并口径：plan 跟随 run_queue_all_v2 在压测机上运行，
                # prompt_file 必须写压测机上的绝对路径（本地绝对路径一推送即失效）。
                # prompts_dir 传本地路径时，把文件名取出来拼到压测机 prompts 根下。
                # POSIX 拼接：Windows 上 os.path.join 会写成 "...\xxx.txt" 反斜杠，
                # 到压测机 tier_runner 的 dataset_path 就读不到文件。
                "prompt_file": PROMPTS_DEPLOY_ROOT.rstrip("/") + "/" + os.path.basename(pf),
                "prompt_lines": n_lines,
                "report_group": "gen_matrix",
            }
            json.dump(plan, open(os.path.join(d, f"{plan['sid']}.json"), "w", encoding="utf-8"),
                      ensure_ascii=False, indent=1)
            rows.append({"key": key, "io": pid, "tiers": tiers, "points": len(tiers),
                         "in_tok": actual, "out_tok": prof["out"], "prompt_lines": n_lines,
                         # 每档请求数（运行期 tier_runner 用同一函数重算，这里只是台账与核对）
                         "req_by_tier": {str(c): IO.requests_for(actual, c, prof["out"], key)
                                         for c in tiers},
                         "single_s": round(IO.est_single_s(key, actual, prof["out"]) or 0, 1)})

    summary = {
        "env": env["url"],
        "generated_at": __import__("time").strftime("%F %T"),
        "with_128k": with_128k,
        "corpus_dir": corpus_dir or "",
        "per_model": {k: {"cap": cap_of(k), "ladder": matrix_ladder(k)} for k in MODELS},
        "rows": rows,
        "total_points": sum(r["points"] for r in rows),
    }
    json.dump(summary, open(os.path.join(out_root, "gen_matrix_summary.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    return summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", default="prod", choices=list(ENVS))
    ap.add_argument("--out", default=os.path.join(HERE, "bundle_gen"))
    ap.add_argument("--corpus-dir", default="", help="真实长文语料目录(*.txt)，留空则用合成 filler")
    ap.add_argument("--prompts-dir", default="", help="已校准的 prompt 目录（默认 <out>/prompts）")
    ap.add_argument("--with-128k", action="store_true")
    args = ap.parse_args()

    out_root = os.path.abspath(args.out)
    if os.path.isdir(out_root):
        shutil.rmtree(out_root)
    os.makedirs(out_root, exist_ok=True)

    s = build(out_root, ENVS[args.env], args.corpus_dir or None,
              prompts_dir=args.prompts_dir or None, with_128k=args.with_128k)
    for r in s["rows"]:
        print(f"[{r['key']:4}] {r['io']:>7}  in={r['in_tok']:>6}  out={r['out_tok']:>4}  "
              f"{len(r['tiers'])} 档 {r['tiers']}")
    print(f"\n合计 {s['total_points']} 个数据点，三模型梯度: "
          + ", ".join(f"{k}={v['ladder']}" for k, v in s["per_model"].items()))
    print("根目录:", out_root)


if __name__ == "__main__":
    main()
