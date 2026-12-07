#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""真实长文语料拉取（在阿里云压测机上执行；本机无外网，HF 主站被墙，走 hf-mirror）

下载 LongBench（zai-org/LongBench, 114MB data.zip），抽取中文子集的真实文档，
切成 300–1500 token 的段落块存成 corpus_long/*.txt，供 prompt_synth.py 拼接到目标长度。
比纯合成 filler 更接近客户业务的真实文本分布（句长、术语密度、结构）。

用法（远端）:
    python3 fetch_long_corpus.py --out /root/perftest/corpus_long
验证: --check 只打印统计不下载
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import zipfile

MIRROR = "https://hf-mirror.com/datasets/zai-org/LongBench/resolve/main/data.zip"
# 中文子集（输入为真实中文长文档）；英文子集只留 gov_report/多文档类备用
ZH_SUBSETS = [
    "multifieldqa_zh", "dureader_zh", "vcsum", "gov_report_zh", "lsht",
    "longdialogue_qa_eng", "gov_report", "qmsum", "multi_news",
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="/root/perftest/corpus_long")
    ap.add_argument("--work", default="/root/perftest/_longbench")
    ap.add_argument("--zip", default=os.path.join("/root/perftest/_longbench", "data.zip"))
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()

    if args.check:
        d = args.out
        if not os.path.isdir(d):
            print("NO_CORPUS", d)
            return
        fs = [f for f in os.listdir(d) if f.endswith(".txt")]
        sizes = [os.path.getsize(os.path.join(d, f)) for f in fs]
        print(f"corpus_dir={d} files={len(fs)} total_chars={sum(sizes)}")
        return

    os.makedirs(args.work, exist_ok=True)
    if not os.path.exists(args.zip):
        print("下载", MIRROR)
        subprocess.run(["curl", "-L", "--fail", "-o", args.zip, MIRROR], check=True)
    print("大小:", os.path.getsize(args.zip))

    zdir = os.path.join(args.work, "data")
    if not os.path.isdir(zdir):
        with zipfile.ZipFile(args.zip) as z:
            z.extractall(args.work)
    # zip 内可能是 data/ 二层
    cand = [p for p in (zdir, args.work) if os.path.isdir(p) and os.listdir(p)]
    src = None
    for p in cand:
        if any(f.endswith(".jsonl") for f in os.listdir(p)):
            src = p
            break
    if src is None:
        # 再探一层
        for root, _, files in os.walk(args.work):
            if any(f.endswith(".jsonl") for f in files):
                src = root
                break
    if not src:
        print("!! 未找到 jsonl，请人工检查", args.work)
        sys.exit(2)
    print("解包目录:", src)

    try:
        import tiktoken
        enc = tiktoken.get_encoding("cl100k_base")
        ntok = lambda s: len(enc.encode(s))
    except Exception:
        ntok = lambda s: int(len(s) / 1.1)

    os.makedirs(args.out, exist_ok=True)
    n_files = n_paras = 0
    for fn in sorted(os.listdir(src)):
        if not fn.endswith(".jsonl"):
            continue
        subset = fn[:-6]
        if subset not in ZH_SUBSETS:
            continue
        paras = []
        with open(os.path.join(src, fn), encoding="utf-8") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                text = row.get("input") or row.get("context") or ""
                # 按自然段落切，过滤过短的
                for p in text.replace("\r\n", "\n").split("\n"):
                    p = p.strip()
                    if len(p) >= 120:
                        paras.append(p)
        # 合并成 300–1500 token 的块
        chunk, n = [], 0
        idx = 0
        for p in paras:
            chunk.append(p)
            n += ntok(p)
            if n >= 600:
                out_fp = os.path.join(args.out, f"{subset}_{idx:04d}.txt")
                with open(out_fp, "w", encoding="utf-8") as fo:
                    fo.write("\n".join(chunk))
                n_files += 1
                n_paras += len(chunk)
                chunk, n, idx = [], 0, idx + 1
    print(f"完成: {n_files} 个语料块 → {args.out}")


if __name__ == "__main__":
    main()
