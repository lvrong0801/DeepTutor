#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""泛化矩阵 prompt 构建 + 网关实测校准（在阿里云压测机上执行）

为什么需要这一步（2026-11-06 冒烟实测的教训）:
    tiktoken(cl100k) 计 1010 token 的输入，GLM 服务端只算 594 token —— 各家 tokenizer
    对中文的压缩率差 40%+。若不校准，"1K/1K" 在三个模型上是三种真实长度，跨模型不可比。

流程（每 模型×IO 档）:
    1. tiktoken 生成 n 条互异单行 prompt（目标 = 档位 token 数）
    2. 发 1 条探针请求（max_tokens=1），读 usage.prompt_tokens → 比例 r
    3. tiktoken 目标改为 in_tok / r，重建文件，再探针复核（≤3 轮，±3% 内收工）
    4. 写 prompts/<KEY>_<IO>.txt + calibration.json（记录服务端实测均值）

用法:
    python3 build_gen_prompts.py --gateway http://39.107.51.102:50002/v1/chat/completions \
        --out /root/perftest/all_v2/bundle_gen/prompts [--corpus-dir /root/perftest/corpus_long] \
        [--models GLM,DS,KIMI] [--only 1K_1K,8K_1K]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    from creds import API_KEYS, GW_CHAT, MODEL_IDS  # 唯一凭据源（本地/远端均为 creds.py）
    # API_KEYS 的键是 K1/K2/K3（key 池编号），key 池模型无关，探针统一用 K1
    KEYS = {k: list(API_KEYS.values())[0] for k in ("DS", "GLM", "KIMI")}
    DEFAULT_GW = GW_CHAT
except Exception:
    import traceback
    traceback.print_exc()          # creds 缺失不能静默吞掉，否则表现为 KeyError: 'GLM' 难排查
    KEYS, DEFAULT_GW = {}, "http://39.107.51.102:50002/v1/chat/completions"
    MODEL_IDS = {}
import io_profiles as IO  # noqa: E402
import prompt_synth  # noqa: E402

MODELS = {"DS": "Deepseek-V4.1-Flash", "GLM": "GLM-5.3", "KIMI": "Kimi-K3"}  # 大小写敏感
# 短档请求多（3×conc 封顶 320），长档少（2×conc 封顶 48）
LINES_SHORT, LINES_LONG = 360, 64


def probe(url, key, model, prompt, timeout=180, tries=4):
    """探针请求: 503/超时按 30s 退避重试（DS 渠道 503 是常态病，见 2026-11-04 记录）。"""
    import time
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": prompt}],
                       "max_tokens": 1, "stream": False}).encode()
    last = None
    for i in range(tries):
        req = urllib.request.Request(url, data=body, headers={
            "Authorization": "Bearer " + key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read())
            return int((d.get("usage") or {}).get("prompt_tokens") or 0)
        except urllib.error.HTTPError as e:
            last = e
            body = ""
            try:
                body = e.read().decode()[:300]
            except Exception:
                pass
            # 503 有两种: 上游真挂了(值得重试) vs 模型 ID 写错(model_not_found, 重试无意义)。
            # 后者曾让我们误判成"DS 渠道故障缺席"整整一天，必须立刻炸出来。
            if "model_not_found" in body or "No available channel for model" in body:
                raise RuntimeError(f"网关不识别模型 ID『{model}』(大小写敏感，应为 {MODEL_IDS.get(model, '?')}): {body}")
            if e.code in (502, 503, 504):
                print(f"    probe {model}: HTTP {e.code}, 30s 后重试 ({i + 1}/{tries})", flush=True)
                time.sleep(30)
                continue
            raise
        except Exception as e:
            last = e
            print(f"    probe {model}: {type(e).__name__}, 30s 后重试 ({i + 1}/{tries})", flush=True)
            time.sleep(30)
    raise last


def calibrate_one(url, api_key, tag, model, prof, out_dir, corpus_dir):
    """tag = 模型代号(DS/GLM/KIMI)，用于文件命名与 calibration.json 的 key 字段；
    三模型共用同一个 API key，绝不能用 key 做文件名（会互相覆盖），
    make_gen_matrix 也是按 (tag, io) 查 calibration、按 <tag>_<IO>.txt 找文件。"""
    pid, target = prof["id"], prof["in"]
    n_lines = LINES_SHORT if target <= 8192 else LINES_LONG
    rec = {"key": tag, "model": model, "io": pid, "target_server_tokens": target,
           "lines": n_lines, "rounds": []}
    # round0 按名义长度建文件; 之后每轮"固定文本 + 字符级缩放"（比例稳定, 两轮收敛）。
    # 早期"换目标重建"会因语料抽样构成变化让 server/tiktoken 比例每轮漂移 ±10%。
    fp = prompt_synth.build_prompts_file(tag, pid, target, n_lines, out_dir,
                                         corpus_dir=corpus_dir, force=True)
    for rnd in range(5):
        with open(fp, encoding="utf-8") as f:
            line0 = next(l for l in f if l.strip())
        p = probe(url, api_key, model, line0.strip(), timeout=300)
        err = abs(p - target) / target
        rec["rounds"].append({"round": rnd, "server_tokens": p,
                              "scale_applied": rec.get("_last_scale", 1.0)})
        print(f"  [{model}/{pid}] round{rnd}: server={p} target={target} err={err:.1%}", flush=True)
        if err <= 0.03:
            break
        scale = target / p
        rec["_last_scale"] = scale
        # 必须用 rescale_uniform: 行间等长均匀性是"探 1 行代表全部"的前提。
        # 旧 rescale 扩展路径按行号取材，每行补不同语料块 → 行间发散（实测 avg 1729 vs 1010）
        prompt_synth.rescale_uniform(fp, scale, corpus_dir=corpus_dir)
    rec["prompt_file"] = fp
    rec["final_server_tokens"] = rec["rounds"][-1]["server_tokens"]
    rec["scale_applied_total"] = round(rec.pop("_last_scale", 1.0), 4)
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gateway", default=DEFAULT_GW)
    ap.add_argument("--out", default="/root/perftest/all_v2/bundle_gen/prompts")
    ap.add_argument("--corpus-dir", default="")
    ap.add_argument("--models", default="DS,GLM,KIMI")
    ap.add_argument("--only", default="", help="只做这些 IO 档，逗号分隔")
    args = ap.parse_args()

    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy"):
        os.environ.pop(k, None)
    os.environ["NO_PROXY"] = "*"

    profs = [p for p in IO.IO_PROFILES if (not args.only or p["id"] in args.only.split(","))]
    # 分批跑（如 DS 通道恢复后单独补跑）不能覆盖已有别家记录 —— 按 (模型, IO档) 合并后落盘。
    # 2026-11-06: 单模型跑 DS 时曾把 GLM/KIMI 的 16 条校准记录整体覆盖掉。
    calib_fp = os.path.join(args.out, "calibration.json")
    records = {}
    if os.path.exists(calib_fp):
        try:
            for r in json.load(open(calib_fp, encoding="utf-8")):
                records[(r.get("key"), r.get("io"))] = r
        except Exception as e:
            print(f"!! 旧 calibration.json 读取失败(将重建): {type(e).__name__} {e}", flush=True)

    def dump():
        json.dump(list(records.values()), open(calib_fp, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)

    failed_models = []
    for key in [k.strip() for k in args.models.split(",") if k.strip()]:
        model = MODELS[key]
        try:
            for prof in profs:
                rec = calibrate_one(args.gateway, KEYS[key], key, model, prof,
                                    args.out, args.corpus_dir or None)
                records[(rec["key"], rec["io"])] = rec
                dump()
        except Exception as e:
            # 单模型渠道不可用只标记跳过, 不拖垮其它模型的校准
            failed_models.append(key)
            print(f"!! {key}({model}) 校准失败, 跳过: {type(e).__name__} {str(e)[:120]}", flush=True)
    if failed_models:
        print("FAILED_MODELS:", ",".join(failed_models), flush=True)
    print(f"全部校准完成 → {calib_fp}（共 {len(records)} 条记录）", flush=True)


if __name__ == "__main__":
    main()
