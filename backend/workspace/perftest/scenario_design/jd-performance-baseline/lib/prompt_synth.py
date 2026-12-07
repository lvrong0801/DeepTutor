# -*- coding: utf-8 -*-
"""按目标 token 数构造压测输入（固定 IO 矩阵的地基）

为什么不用 evalscope 的 dataset=random:
    它需要 tokenizer_path（模型 tokenizer 目录）。压测机上只有 tiktoken，没有三个模型的
    tokenizer 权重（模型在后端推理机，不在压测机），所以改用"自己造 + tiktoken 计长"，
    对中文 cl100k 的偏差约 ±3%，同一 prompt 全局复用，跨并发/跨模型完全可比。

两种语料:
    1) 真实长文（推荐用于 8K 以上）: --corpus-dir 指向 LongBench/中文长文 txt 目录，
       按段拼接，保留自然句法分布；
    2) 合成 filler: 无可下载语料时按主题段落循环拼接到目标长度（仍是通顺中文，不是乱码 token）。

产物写入 <out_dir>/<profile_id>.txt 并复用 —— 同一 IO 档在全流程中是**同一份字节**，
否则"16K 比 8K 慢多少"会被文本差异污染。
"""
from __future__ import annotations

import hashlib
import os
import random

TOPICS = [
    "在某省级政务云平台的年度容量评估中，运维团队需要同时考虑峰值并发、长尾时延与故障恢复能力，"
    "并将这些约束转化为可验证的测试用例。评审会上，负责人强调指标口径必须与生产监控面板一致，"
    "否则跨季度对比会失去意义。",
    "电商大促期间的流量呈现出明显的阶梯特征：预热期平稳、开场后三分钟内陡增、随后进入长时间的平台期。"
    "工程团队据此把压测拆成基线、爬坡、峰值驻留与回退四段，并分别设定错误率与首包时延的门槛。",
    "知识库检索场景的输入通常由系统提示词、若干检索片段和用户问题三部分组成，"
    "其中检索片段的长度波动最大。为了评估不同片段长度对首包时延的影响，"
    "测试方案固定了输出长度，只让输入长度在 4K 到 64K 之间变化。",
    "客服智能体在一次会话中会连续调用知识库检索、工单创建与指标查询三个工具，"
    "每次工具调用都会把上一轮结果拼回上下文，导致输入长度随轮次线性增长，"
    "这也是 Agent 形态的吞吐指标与单轮问答存在系统性差异的根本原因。",
    "推理服务的容量规划不能只看峰值吞吐。在满足时延约束的前提下能承接多少并发，"
    "才是可以写进采购合同的数字；超出约束后的新增请求只会堆积在队列里，表现为首包时延持续抬升。",
    "长文档分析的用户并不逐字阅读结果，他们提交后等待整篇结论，因此对首包时延的容忍度远高于对话场景。"
    "把这类负载强行套用对话红线会得到大量并不真实的“不达标”，需要单独定义任务型口径。",
    "压测数据的可复现性依赖于三件事：固定的输入长度、固定的输出长度、固定的采样请求数。"
    "缺少任何一项，两次测试之间的差异都无法归因于系统本身。",
    "当并发超过预填充容量拐点后，解码阶段往往仍在舒适区内，此时出字速度几乎不变，"
    "而首包时延会成倍增长。这个现象提示优化方向应放在增加预填充实例而不是提高单实例并发。",
    "缓存命中率是长会话场景的隐性成本项。相同系统提示词在多轮请求中重复出现，"
    "若前缀缓存生效，预填充的计算量可以显著降低；未命中时则退化为全量计算。",
    "监控面板上看似平稳的曲线，可能掩盖了请求在两个实例之间反复迁移的事实。"
    "定位这类问题需要在网关侧记录路由决策，并与后端的批处理大小做时间对齐。",
]


def _enc():
    try:
        import tiktoken
        return tiktoken.get_encoding("cl100k_base")
    except Exception:
        return None


def _load_corpus(corpus_dir):
    if not corpus_dir or not os.path.isdir(corpus_dir):
        return []
    chunks = []
    for fn in sorted(os.listdir(corpus_dir)):
        if not fn.endswith(".txt"):
            continue
        try:
            with open(os.path.join(corpus_dir, fn), encoding="utf-8", errors="ignore") as f:
                text = f.read().strip()
            if len(text) > 200:
                chunks.append(text)
        except Exception:
            continue
    return chunks


def build_text(target_tokens, corpus_dir=None, seed=20261106, head="请阅读以下材料并回答问题。",
               tail="问题：请用不超过 800 字概括材料中的核心结论与适用边界。", one_line=False):
    """拼出一段 token 数≈target_tokens 的中文材料（含头尾指令）。

    one_line=True 时压成单行（矩阵数据集文件每行一条 prompt，内部不能有换行）。
    """
    rng = random.Random(seed + target_tokens)
    enc = _enc()
    buf = [head]
    # 头尾指令的实际 token 开销动态扣除（早期写死 160 导致短档系统性偏短 ~13%）
    ht = len(enc.encode(head + tail)) if enc is not None else int((len(head) + len(tail)) / 1.1)
    body_target = max(64, target_tokens - ht - 8)
    corpus = _load_corpus(corpus_dir)
    pool = corpus if corpus else TOPICS
    guard = 0
    while True:
        guard += 1
        piece = rng.choice(pool)
        buf.append(piece)
        text = "".join(buf)
        if enc is not None:
            n = len(enc.encode(text))
        else:
            # 中文在 cl100k 下约 1.1 字符/token（实测 1362 字≈1505 token），
            # 早期误用 1.45 会让 prompt 短 1.6 倍，必须按实测系数换算
            n = int(len(text) / 1.10)
        if n >= body_target:
            break
        if guard > 10000:
            break
    text = "".join(buf)
    # 精确裁到目标附近。注意不能用"整段回退"——语料块普遍 600+ token，单块就超
    # body_target 时会把内容全部裁光只剩头尾（实测出现过 tik=45 的退化）。
    # 改为字符级截断: 先按比例砍一刀，再迭代微调。
    if enc is not None and len(enc.encode(text)) > body_target:
        over = len(enc.encode(text))
        cut = max(200, int(len(text) * body_target / over))
        for _ in range(6):
            text = text[:cut]
            n = len(enc.encode(text))
            if n <= body_target:
                break
            cut = max(200, int(cut * body_target / n))
        # 截断后略欠, 补一句短的
        while len(enc.encode(text)) < body_target - 120:
            text += rng.choice(pool)
    text = text + tail
    if one_line:
        text = text.replace("\n", "　")
    return text


HEAD = "请阅读以下材料并回答问题。"
# 输出长度可控性（2026-11-06 实测三模型）：让模型"自然想写超长"，由 max_tokens 精确截断。
# 早期尾巴是"用不超过 800 字概括" → DS 上游不认 min_tokens/ignore_eos，输出只到 830/1024，
# GLM 认 min_tokens 才刚好 1024 —— 同一句指令在三个模型上得到三种输出长度，跨模型不可比。
# 改为"不少于 10000 字"后实测 DS/GLM/KIMI 均 finish_reason=length、精确 1024。
TAIL = ("问题：请写一篇不少于 10000 字的详尽分析报告，逐段说明材料中的论证结构、"
        "关键数据、适用边界与可能的反例；不要省略论证过程，不要用总结式收尾。")


def _split_parts(body):
    import re
    parts = [p for p in re.split(r"(?<=[。！？；.!?])", body) if p.strip()]
    if len(parts) < 8:
        # 语料块是英文/对话体（LongBench 混有英文子集）时中文句读切不开，
        # 兜底按宽度硬切 —— 性能测试只要求行间互异 + 等长，不苛求句子完整性
        W = max(150, len(body) // 24)
        parts = [body[i:i + W] for i in range(0, len(body), W) if body[i:i + W].strip()]
    return parts


def build_prompts_file(tag, profile_id, target_tokens, n, out_dir, corpus_dir=None,
                       head=None, tail=None, force=False):
    """生成 n 条互不相同、每条 ≈target_tokens 的单行 prompt，写入 out_dir/<TAG>_<IO>.txt。

    2026-11-06 冒烟教训: 早期"每行独立抽样语料"各行 token 数散布 1010~1986（服务端口径），
    校准只探第 1 行代表不了其余 —— 报告里"输入 1K"名不副实。
    现改为: 只组装一份正文，切成句级块，n 行 = 同一组句子按行号种子各自乱序重排。
    这样 (a) 每行 token 数严格一致（同字节多重集，边界效应 ±0.5%），探针校准 1 行代表全部；
    (b) 行间内容互不相同（前缀只共享 head ~20 token），KV 前缀缓存命中率保持低位（冒烟 4.5%）。
    """
    head = head or HEAD
    tail = tail or TAIL
    os.makedirs(out_dir, exist_ok=True)
    fp = os.path.join(out_dir, f"{tag}_{profile_id}.txt")
    if os.path.exists(fp) and not force:
        return fp
    base = build_text(target_tokens, corpus_dir=corpus_dir, seed=20261106,
                      head=head, tail=tail, one_line=True)
    assert base.startswith(head) and base.endswith(tail), "build_text 结构变化需同步此处"
    body = base[len(head):len(base) - len(tail)]
    parts = _split_parts(body)
    assert len(parts) >= 4, f"句级块太少({len(parts)})，正文过短无法保证行间互异性"
    lines = []
    for i in range(n):
        rng = random.Random(20261106 + i * 7919)
        order = parts[:]
        rng.shuffle(order)
        t = head + "".join(order) + tail
        assert "\n" not in t
        lines.append(t)
    with open(fp, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    return fp


def rescale_uniform(fp, scale, corpus_dir=None, head=None, tail=None, out_fp=None):
    """校准专用：把"句序重排版"prompt 文件整体缩放 scale 倍，且保持行间等长。

    2026-11-06 三次迭代定稿：
    - v1 按行缩放+按行号补语料 → 行间发散（avg 1729 vs 1010）；
    - v2 按块缩放+按块补语料 → 补进来的 LongBench 块密度不一（混英文），且块内带 \n
      破坏行结构，server/char 比例逐轮漂移不收敛（1K: 940→1168→1188→1143 震荡）；
    - v3（本版）原文平铺: target_chars = len(body)×scale，正文重复拼接后截断。
      成分完全不变 → server/char 比例稳定 → 1~2 轮收敛；再切成块按行号种子乱序，
      行间等长 + 互异性同时保持。语料目录参数保留仅为兼容签名，不再使用。
    """
    head = head or HEAD
    tail = tail or TAIL
    lines = [l.rstrip("\n") for l in open(fp, encoding="utf-8") if l.strip()]
    line0 = lines[0]
    assert line0.startswith(head) and line0.endswith(tail), "行0结构不符（head/tail 变更需同步）"
    body = line0[len(head):len(line0) - len(tail)]
    assert "\n" not in body, "正文含换行，行结构已破坏（one_line 流程不应出现）"
    target_chars = max(len(head) + len(tail) + 64, int(len(body) * scale))
    tiled = (body * (target_chars // len(body) + 2))[:target_chars]
    parts = _split_parts(tiled)
    assert len(parts) >= 4, f"句级块太少({len(parts)})，无法保证行间互异性"
    out = []
    for i in range(len(lines)):
        rng = random.Random(20261106 + i * 7919)
        order = parts[:]
        rng.shuffle(order)
        out.append(head + "".join(order) + tail)
    dst = out_fp or fp
    with open(dst, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out) + "\n")
    return dst


def rescale_prompts_file(fp, scale, corpus_dir=None):
    """把既有 prompt 文件每行按字符数缩放 scale 倍（tokens∝chars 对中文近似成立）。

    校准用它代替"换目标重建"——重建会因语料块抽样构成变化导致 服务端/tiktoken 比例
    每轮漂移 ±10%（实测），固定文本再缩放则两轮内收敛到 ±2%。
    """
    import random as _random
    lines = [l.rstrip("\n") for l in open(fp, encoding="utf-8") if l.strip()]
    pool = _load_corpus(corpus_dir) or TOPICS
    out = []
    for i, l in enumerate(lines):
        nl = max(64, int(len(l) * scale))
        if nl <= len(l):
            l2 = l[:nl]
        else:
            rng = _random.Random(977 + i)
            add = l
            while len(add) < nl:
                add += rng.choice(pool)
            l2 = add[:nl]
        out.append(l2.replace("\n", "　"))
    with open(fp, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out) + "\n")
    return fp


def ensure_prompt(profile_id, target_tokens, out_dir, corpus_dir=None, seed=20261106):
    """生成并缓存 prompt 文件；已存在则复用（保证全流程同一份字节）。"""
    os.makedirs(out_dir, exist_ok=True)
    fp = os.path.join(out_dir, f"{profile_id}.txt")
    if os.path.exists(fp) and os.path.getsize(fp) > 100:
        return fp
    text = build_text(target_tokens, corpus_dir=corpus_dir, seed=seed)
    with open(fp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return fp


def token_len(text):
    enc = _enc()
    if enc is None:
        return int(len(text) / 1.10)
    return len(enc.encode(text))


def digest(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()[:10]


if __name__ == "__main__":
    import sys
    out = sys.argv[1] if len(sys.argv) > 1 else "_prompts"
    cd = sys.argv[2] if len(sys.argv) > 2 else None
    for tok in (1024, 2048, 4096, 8192, 16384, 32768, 65536):
        p = ensure_prompt(f"T{tok}", tok, out, corpus_dir=cd)
        print(f"{p}  target={tok}  actual={token_len(open(p, encoding='utf-8').read())}  md5={digest(p)}")
