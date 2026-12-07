# -*- coding: utf-8 -*-
"""Kimi-K3.1-Pro：移动性能测试要求的唯一场景定义。不含地址或凭据。"""
from __future__ import annotations

SUITE = "移动性能测试要求"
MODEL_KEY = "KIMI_PRO"
MODEL_ID = "Kimi-K3.1-Pro"
# 需求表的名义序列到256；之后只要成功率>=90%就继续翻倍，不设伪称模型上限的2048天花板。
DEFAULT_CAP = 256
# 128仅是可选的客户端分片阈值，不是经过探测确认的模型或网关单Key上限。
DEFAULT_KEY_LIMIT = 128
# 0=不人为指定扩展档上限；实际增量仍受Key分摊阈值约束，资源不足须单独收尾。
DEFAULT_MAX_CONCURRENCY = 0
LADDER = (1, 2, 4, 8, 16, 32, 64, 128, 256)
REQUESTS_PER_CONCURRENCY = 4
MIN_SUCCESS_PCT = 90.0
TPOT_LIMIT_MS = 50.0
CACHE_TARGET_PCT = 90.0
CACHE_VARIANTS = 4
CACHE_WARMUPS = 4


def scenario(number, name, input_tokens, output_tokens, level,
             ttft_limit_ms=None, cache=False, compare_to=None):
    return {
        "id": f"S{number}",
        "number": number,
        "model_key": MODEL_KEY,
        "model": MODEL_ID,
        "name": f"{SUITE}-场景{number}-{name}",
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "level": level,
        "ttft_limit_ms": ttft_limit_ms,
        "tpot_limit_ms": TPOT_LIMIT_MS,
        "success_min_pct": MIN_SUCCESS_PCT,
        "prefix_cache_target_pct": CACHE_TARGET_PCT if cache else None,
        "compare_to": compare_to,
        "read_timeout_s": 1800 if input_tokens >= 100000 else 900,
    }


SCENARIOS = [
    scenario(1, "内容创作", 512, 8192, "L0", 5000),
    scenario(2, "对话", 4096, 1024, "L0", 3000),
    scenario(3, "知识库", 7168, 2048, "L0", 7500),
    scenario(4, "Agent-编码", 40960, 200, "L0", 25000),
    scenario(5, "超长文本", 100000, 1024, "L1"),
    scenario(6, "Agent-编码-前缀缓存命中90%", 40960, 200, "L0", 15000,
             cache=True, compare_to="S4"),
    scenario(7, "超长文本-前缀缓存命中90%", 100000, 1024, "L0",
             cache=True, compare_to="S5"),
]

TOPICS = (
    "移动终端的内容创作需要兼顾首屏响应与完整生成的连续性，测试必须固定输入输出长度与并发模型。",
    "智能客服需要理解凭据摘要、会话历史和问题约束，再给出包含依据与行动建议的答复。",
    "企业知识库响应来自产品手册、检索片段、版本控制说明和用户问题，要求引用范围清晰。",
    "编程代理需要读取代码结构、测试失败日志、接口约束及修改计划，再以简洁补丁完成任务。",
    "长文档评审关注跨章节证据、条件边界和冲突条款，不能只截取开头部分作笼统总结。",
    "容量评估同时记录成功率、首包时延、逐token间隔与缓存命中，原始样本必须可以复核。",
    "高峰期间应当观察排队、网络异常和服务端错误，不能因为吞吐提高就掩盖失败请求。",
    "测试执行需要固定随机种子、记录输入指纹并将不同并发的结果隔离保存以便重跑。",
)
TAIL = ("请基于材料完成详尽分析，写出不少于10000字的分段报告，"
        "逐项说明论证、数据依据、限制条件、风险与实施建议；不要提前收尾。")
