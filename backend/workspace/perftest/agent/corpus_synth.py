# -*- coding: utf-8 -*-
"""Agent 调用形态语料生成 / 加载
默认 generate() 产出"中文业务 Agent"合成语料(离线可用);
load_sharegpt(path) 则从真实 ShareGPT JSON 构建会话骨架(兼容 open ai messages)。
每个语料项:
  {
    "system":        str,        # 固定注入的系统 prompt(几百~几千 token), 可含工具 schema
    "turns":         [str, ...], # 按顺序发送的用户消息(模拟真实 Agent 会话历史)
    "agent_replies": [str, ...], # 每轮后追加到历史中的 Agent 摘要(长度参考值)
    "turn_target":   int         # 本会话计划跑多少轮(含含 warm-up 轮次)
  }
开源数据分布参考(来自 ShareGPT / LMSYS-Chat-1M 公开统计):
  - 轮数: 中位数 4, 长尾到十几轮 → Lognormal(μ=1.4, σ=0.6), 截断到 [3, 15]
  - 单轮用户提问长度: 均值 ~120 中文字, 长尾可至 ~600 中文字
  - 输入:输出 比: 在 Agent(长 system + 累积历史)下常规 4:1 ~ 15:1
"""
from __future__ import annotations

import json
import os
import sys
import random
import statistics
import hashlib
import re
import threading

# ---------------------------------------------------------------- 工具 schema

_TOOLS = [
    {"name": "search_kb", "desc": "检索知识库, 支持 keyword/time_range/tag",
     "args": {"query": "str", "top_k": "int", "time_range": "str?"}},
    {"name": "create_ticket", "desc": "创建工单",
     "args": {"title": "str", "priority": "P0|P1|P2", "assignee": "str?", "content": "str"}},
    {"name": "query_metric", "desc": "查询某服务的运营指标",
     "args": {"service": "str", "metric": "qps|error_rate|p95|cpu", "window": "1h|1d|7d"}},
    {"name": "call_llm", "desc": "子任务召唤另一模型",
     "args": {"model": "str", "prompt": "str", "system_message": "str?"}},
]

_SYS_TMPL = """你是一个企业级客服/运维 Agent。你的职责:
1. 分析用户意图, 是否需要调用工具。
2. 工具可用列表见下, 参数严格遵循 JSON Schema, 不要自行添加字段。
3. 如果用户意图不明, 用自然语言问清楚, 不要编造调用。
4. 工具返回结果以"===== 工具结果 =====" 区块呈现, 你要用它生成最终回复。
5. 输出治理令牌 <REPLY_BEGIN> 与 <REPLY_END>, 业务前端按这两个令牌截流。
可用工具(名称 / 描述 / 参数):
{schemas}
注意:
- 对话中的"我"指 Agent 本体。
- 只有在确定已请求过相关工具时才直接复述工具结果。
- 按当前用户问题给出详细、结构化的业务分析，不超过本轮输出预算；必须在预算耗尽前开始正文，不要等待工具或继续构思。
"""

_USER_TEMPLATES = [
    "查一下杭州这个月的工单top3, 按工单量降序",
    "我想知道「购物车」服务最近的错误率, 最近 7 天",
    "帮我看看「支付未到账」的知识库吗",
    "查一下「登录页」昨天的 qps 峰值以及发生时间",
    "帮忙开一个 P1 工单: 杭州仓配送延迟, 用户是 {name}, 反馈是配送 3 小时未更新",
    "查一下知识库里关于 token 超时的排查手册, 只看最近 30 天的更新",
    "现在「消息推送」服务的 p95 是什么水平? 跟昨晚同时段比",
    "把上周的产品 KPI 整理成一段话发给老板",
    "上次你说的那个优化点, 现在状态怎么样",
    "针对刚才的结果再做一次「分地域」的细分",
    "根据刚才的数据, 给我三条可以落地的改进建议",
    "把前面聊到的所有关键结论编成一个可打印的工作纪要",
]

_REPLY_TMPL = (
    "<REPLY_BEGIN>(已查询: 针对「{q}」的结果, 共取 N 条, 命中{hit}条, 状态正常; 已整理上文), "
    "如需详情请说\"展开\"。<REPLY_END>"
)

_NAMES = ["张三", "李四", "王五", "赵六", "钱七", "孙八", "周九", "吴十"]


def _schema_block():
    lines = []
    for t in _TOOLS:
        args = ", ".join(f"{k}({v})" for k, v in t["args"].items())
        lines.append(f"- {t['name']}: {t['desc']}  参数: {args}")
    return "\n".join(lines)


_RULE_BANK = [
    "- 每个工具调用前先判断是否可以并行, 可以则并行发起, 不要串行等待。",
    "- 工单创建时不带 assignee, 系统会自动路由, 你不要自行指定人名。",
    "- 指标查询的 window 只有 1h/1d/7d 三种取值, 超过范围的口径要说明近似值。",
    "- 涉及用户隐私字段(手机号/身份证)时, 一律用 ****`「敏感, 已脱敏」` 替代原值。",
    "- 输出里不要包含 json 代码块, 业务前端会把 ``` 视作异常。",
    "- 回复长度超过 60 字时, 末尾加一句\"如需展开请继续提问\"。",
    "- 查询结果为空时, 先确认用户输入的时间范围是否超出保留期(90 天)。",
    "- 遇到权限不足, 引导用户到侧边栏「权限申请」, 不要口头答应代申请。",
    "- 同一轮不要重复调用同一工具相同参数, 结果视为幂等。",
    "- 多轮引用历史结论时, 要先用\"根据上文……\"标注出处再继续推理。",
    "- 不可对用户承诺 SLA 数值, 只说「预期 X 小时内」, 并建议留意看板。",
    "- 分支逻辑出现歧义时, 列出 2~3 个可选项让用户选, 不要自赠选项。",
    "- 用户的否定不是撤回, 参考上下文分清「撤回当前操作」与「取消整个任务」。",
    "- 每 5 轮生成一次阶段性小结, 用「【小结】」开头, 包含已确认与待定事项。",
    "- 数据单位一致化: 时间毫秒→秒、容量字节→GB, 并注明换算。",
    "- 接口 5xx 超过重试上限后, 说明当前链路(网关/模型/数据源)层级再上报。",
]


def _system_prompt(scale=1600):
    """按 token 尺度构造固定系统 prompt(有效模拟 agent 系统提示)"""
    base = _SYS_TMPL.format(schemas=_schema_block())
    pad_needed = max(0, scale - len(base))
    if pad_needed > 2:
        lines = ["# 补充规则(与主集等权, 按场景抽取)"]
        i = 0
        while sum(len(x) for x in lines) < pad_needed:
            lines.append(_RULE_BANK[i % len(_RULE_BANK)])
            i += 1
        base = base + "\n" + "\n".join(lines)
    return base[:scale]


def exact_token_prompt(text, tokenizer, target):
    """Deterministic token-limited text; decoding is verified before use."""
    if not isinstance(target, int) or isinstance(target, bool) or target <= 0:
        raise ValueError("target token count must be a positive integer")
    for source in (text, text + " result"):
        tokens = tokenizer.encode(source, add_special_tokens=False)
        if len(tokens) >= target:
            candidate = tokenizer.decode(tokens[:target])
            if token_count(tokenizer, candidate) == target:
                return candidate
    raise RuntimeError("语料不足或分词往返不稳定，不能声称为精确 token 输入")


_LOCAL_TOKENIZERS = {}
_TOKENIZER_LOCK = threading.Lock()


def load_tokenizer(path):
    """Load a local tokenizer once; never let workers race a cold lazy import."""
    tokenizers = sys.modules.get("agent_runner").__dict__.get("_TOKENIZERS") if "agent_runner" in sys.modules else _LOCAL_TOKENIZERS
    if not path:
        raise RuntimeError("本轮需要已存在的服务器 tokenizer 路径，禁止自动下载模型")
    path = os.path.abspath(path)
    if path in tokenizers:
        return tokenizers[path]
    # Transformers 5's lazy module can lack AutoTokenizer while several threads
    # enter its initial import. The lock covers import AND asset initialization.
    with _TOKENIZER_LOCK:
        if path in tokenizers:
            return tokenizers[path]
        from transformers import AutoTokenizer
        required = ("tiktoken.model", "tokenization_kimi.py", "tokenizer_config.json",
                    "tokenizer_manifest.json")
        if not all(os.path.isfile(os.path.join(path, name)) for name in required):
            raise RuntimeError("缺少已固定 SHA 并完成往返验证的本地 tokenizer 文件")
        manifest = json.load(open(os.path.join(path, "tokenizer_manifest.json"), encoding="utf-8"))
        actual = {name: hashlib.sha256(open(os.path.join(path, name), "rb").read()).hexdigest()
                  for name in required[:3]}
        if (manifest.get("sha256") != actual
                or manifest.get("local_roundtrip_verified") is not True
                or manifest.get("production_tokenizer_equivalence") != "unverified_public_candidate"):
            raise RuntimeError("公共 tokenizer 来源、SHA 或往返验证证据不匹配")
        tokenizers[path] = AutoTokenizer.from_pretrained(
            path, local_files_only=True, trust_remote_code=True)
    return tokenizers[path]


def token_count(tokenizer, text):
    return len(tokenizer.encode(text, add_special_tokens=False))


def calibrated_corpus(plan):
    """Calibrate the exact worker corpus, including an explicit run namespace.

    If caller supplies the final immutable corpus, reuse it rather than create
    another generation/namespace stream. No network request is made.
    """
    if plan.get("form") != "agent" or plan.get("tool_execution") != "simulated_context_only":
        return None
    from agent_runner import make_messages, run_scoped_corpus, simulated_context
    tokenizer = load_tokenizer(plan.get("tokenizer_path"))
    if plan.get("agent_corpus_manifest") is not None:
        supplied = plan.get("agent_calibrated_corpus")
        sessions, provenance = (run_scoped_corpus(plan, supplied) if supplied is not None
                                else run_scoped_corpus(plan))
        if provenance.get("corpus_binding") not in {
                "generated_run_namespace", "supplied_corpus_manifest"}:
            raise RuntimeError("语料 token 校准必须使用 worker 同一条命名空间绑定路径")
    else:
        # Legacy historical evidence keeps its original, non-namespaced bytes.
        seed = int(plan.get("seed") or 20261117)
        sessions = generate(n_sessions=int(plan.get("agent_sessions") or 64), seed=seed,
                            system_scale=int(plan["system_scale"]))
    outputs = {}
    for turn in range(int(plan["turns"]) - 1):
        text = simulated_context(turn, plan)
        count = token_count(tokenizer, text)
        if count != int(plan["tool_output_tokens"]):
            raise RuntimeError(f"合成工具第 {turn} 轮 token={count}，必须等于 {plan['tool_output_tokens']}")
        outputs[str(turn)] = count
    first = make_messages(sessions[0]["system"], [], sessions[0]["turns"][0], plan)
    return {"schema": "agent-fixed-context-token-calibration-v1", "tool_turn_tokens": outputs,
            "first_request_prompt_tokens": token_count(tokenizer, json.dumps(first, ensure_ascii=False)),
            "tokenizer_path": plan["tokenizer_path"], "tool_execution": "simulated_context_only",
            "corpus_sha256": hashlib.sha256(json.dumps(sessions, ensure_ascii=False,
                sort_keys=True).encode()).hexdigest()}



def gen_message(rng, turns_idx, short=True):
    tmpl = rng.choice(_USER_TEMPLATES)
    msg = tmpl.replace("{name}", rng.choice(_NAMES))
    if not short:
        # 拉长句, 模拟长输入轮次(概率较低)
        msg = ("参考前面的内容, 请详细展开: " + msg +
               "——希望格式用 1/2/3 分步骤输出, 并标注你的判断依据。"
               + "。" * rng.randint(0, 40))
    return msg


def generate(n_sessions=64, seed=20261103, system_scale=1600):
    rng = random.Random(seed)
    corpus = []
    for _ in range(n_sessions):
        # lognormal 中位数 e^1.4≈4.1, p90≈9, 长尾截断到 15 轮
        rounds = max(3, min(15, round(rng.lognormvariate(1.4, 0.6))))
        sys_p = _system_prompt(scale=system_scale)
        turns, replies = [], []
        for i in range(rounds):
            # 长输入概率 15%, 模拟真实中问出大段需求的用户
            long_turn = rng.random() < 0.15
            msg = gen_message(rng, i, short=not long_turn)
            turns.append(msg)
            replies.append(_REPLY_TMPL.format(q=msg[:16], hit=rng.randint(0, 9)))
        corpus.append({
            "system": sys_p,
            "turns": turns,
            "agent_replies": replies,
            "turn_target": rounds,
        })
    return corpus


def load_sharegpt(path, max_turns=20, n_sessions=64, system_scale=1600):
    """从真实 ShareGPT JSON 构建同语料骨架。
    ShareGPT 结构: [{"conversations":[{from:'human',value:...}, {from:'gpt',value:...}, ...]}]
    返回同 generate() 相同的语料结构, 轮次与用户内容来自真实样本。
    """
    raw = json.load(open(path, encoding="utf-8"))
    rng = random.Random(20261103)
    sessions = []
    for row in raw:
        conv = row.get("conversations") or []
        if len(conv) < 6:
            continue
        human = [c.get("value", "") for c in conv if c.get("from") in ("human", "user")]
        gpt = [c.get("value", "") for c in conv if c.get("from") in ("gpt", "assistant")]
        if not human:
            continue
        turns = human[:max_turns]
        replies = (gpt[:len(turns)] + gpt[-1:])[:len(turns)]
        sessions.append({
            "system": _system_prompt(scale=system_scale),
            "turns": turns,
            "agent_replies": [r[:300] for r in replies],  # 截成 300 字回填历史
            "turn_target": min(len(turns), max_turns),
        })
        if len(sessions) >= n_sessions:
            break
    rng.shuffle(sessions)
    return sessions


def stats(corpus):
    rounds = [c["turn_target"] for c in corpus]
    user_lens = [len(t) for c in corpus for t in c["turns"]]
    sys_lens = [len(c["system"]) for c in corpus]
    return {
        "sessions": len(corpus),
        "rounds_mean": round(statistics.mean(rounds), 1),
        "rounds_p50": round(statistics.median(rounds)),
        "user_len_mean": round(statistics.mean(user_lens), 0),
        "user_len_p50": statistics.median(user_lens),
        "sys_len_mean": round(statistics.mean(sys_lens)),
        "est_input_tok": sum(sys_lens) + sum(user_lens),
    }


# ---------------------------------------------------------------- CLI

if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["synth", "sharegpt"], default="synth")
    ap.add_argument("--path", default="")
    ap.add_argument("--n", type=int, default=64)
    ap.add_argument("--out", default="corpus.json")
    ap.add_argument("--system-scale", type=int, default=1600)
    args = ap.parse_args()
    if args.mode == "sharegpt":
        corpus = load_sharegpt(args.path, n_sessions=args.n, system_scale=args.system_scale)
    else:
        corpus = generate(n_sessions=args.n, system_scale=args.system_scale)
    json.dump(corpus, open(args.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(json.dumps(stats(corpus), ensure_ascii=False))
    print("写入:", args.out)
