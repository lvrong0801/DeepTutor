# -*- coding: utf-8 -*-
"""客户报告口径内核: 输入/输出矩阵 · 业务场景 SLO · 余量与响应分级

为什么单独立一个模块（2026-11-06）:
    参考业界公开的推理性能报告后确认，客户报告的专业度不在"跑了多少个场景"，
    而在于**同一份数据被业务场景复用、按 SLO 算余量、再给承载能力**。
    边界: 只借鉴"场景组织方式 + 余量判定思路"，不引用任何第三方测试数据、结论或机型对比。
    以前阈值散落在 make_*/orchestrator 各处（1087ms 一条绝对线），换客户换模型就没法解释。
    这里把"IO 档位 / 场景定义 / 判定数学"收敛成唯一来源。

术语口径:
    TTFT  首 token 时延(ms)
    TPOT  每输出 token 时延(ms), = (端到端时延 - TTFT) / (输出tok - 1)，等价 ITL 均值
    出字速度 = 1000 / TPOT (tok/s)，给非技术读者看体感
    综合余量 = min(TTFT余量, TPOT余量)；余量为负即"该并发超出单实例承载"
"""
from __future__ import annotations

# ── 1. 输入/输出矩阵 ───────────────────────────────────────────
# 输入长度是 TTFT 的唯一主驱动量。固定 IO 才能跨模型、跨并发横比。
# req_policy: 每档并发发多少请求（请求数驱动，不用时长为界——长文点用时长会永远等不到完成）。
IO_PROFILES = [
    # id          in_tok  out_tok  说明
    {"id": "1K_1K",   "in": 1024,  "out": 1024, "note": "对话短输入短输出"},
    {"id": "2K_2K",   "in": 2048,  "out": 2048, "note": "多轮对话累积上下文"},
    {"id": "4K_4K",   "in": 4096,  "out": 4096, "note": "长输出创作"},
    {"id": "8K_1K",   "in": 8192,  "out": 1024, "note": "知识库/RAG 检索段+回答"},
    {"id": "16K_1K",  "in": 16384, "out": 1024, "note": "长文档问答"},
    {"id": "32K_1K",  "in": 32768, "out": 1024, "note": "长文档分析"},
    {"id": "64K_1K",  "in": 65536, "out": 1024, "note": "超长文档/合同审阅"},
    {"id": "128K_1K", "in": 131072, "out": 1024, "note": "整册材料（受显存限制，可选）"},
]

_IO = {p["id"]: p for p in IO_PROFILES}


def io_profile(pid):
    return _IO[pid]


# ── 2. 业务场景 SLO ────────────────────────────────────────────
# 阈值取自业界公开区间的中位，可按客户业务重订：
#   高并发对话 TTFT 1–2s / TPOT 50–100ms；低延迟对话 TTFT 450ms–1s / TPOT ≤40ms
#   长输出创作 TTFT 2–3s；RAG TTFT 300ms–1.5s；长文档 2–3s；超长 5–10s / TPOT 100–175ms
SCENARIOS = [
    {"id": "chat_high",  "name": "高并发对话",     "io": ["1K_1K", "2K_2K"],           "ttft": 2000, "tpot": 50,  "kind": "interactive"},
    {"id": "chat_low",   "name": "低延迟对话",     "io": ["1K_1K", "2K_2K"],           "ttft": 1000, "tpot": 40,  "kind": "interactive"},
    {"id": "creation",   "name": "长输出创作",     "io": ["4K_4K"],                     "ttft": 3000, "tpot": 50,  "kind": "interactive"},
    {"id": "rag",        "name": "知识库 / RAG",   "io": ["8K_1K"],                     "ttft": 1500, "tpot": 50,  "kind": "interactive"},
    {"id": "doc_qa",     "name": "长文档问答",     "io": ["16K_1K", "32K_1K"],          "ttft": 3000, "tpot": 50,  "kind": "interactive"},
    {"id": "doc_qa_task", "name": "长文档问答(任务型)", "io": ["16K_1K", "32K_1K"],     "ttft": 20000, "tpot": 60, "kind": "task"},
    {"id": "xdoc",       "name": "超长文档分析",   "io": ["64K_1K"],                    "ttft": 6000, "tpot": 100, "kind": "interactive"},
    {"id": "xdoc_task",  "name": "超长文档分析(任务型)", "io": ["64K_1K", "128K_1K"],   "ttft": 20000, "tpot": 60, "kind": "task"},
]

# 响应分级：余量 ≥30% 可直接按此并发规划容量；0–30% 是容量上限而非常态工作点；
# <0 表示该并发超出单实例承载（容量规划问题，不是功能缺陷）。
LEVEL_GREAT, LEVEL_OK, LEVEL_OVER = "体验很好", "正常", "饱和扩容区"
GREAT_MARGIN = 0.30


def scenario_by_id(sid):
    for s in SCENARIOS:
        if s["id"] == sid:
            return s
    return None


def scenarios_of_io(pid, kind=None):
    """该 IO 档参与哪些场景（1K/1K 会同时进高并发对话与低延迟对话）。"""
    out = [s for s in SCENARIOS if pid in s["io"]]
    if kind:
        out = [s for s in out if s["kind"] == kind]
    return out


# ── 3. 并发梯度 ────────────────────────────────────────────────
# 按模型可压到的天花板(cap)生成，不生成压不动的档位（429 会污染错误率，见 2026-11-06 守卫）。
BASE_LADDER = [1, 4, 8, 16, 32, 64]


def conc_ladder(cap, extra=(128, 192, 256, 384, 512)):
    lad = list(BASE_LADDER) + [c for c in extra if c <= cap]
    return sorted({c for c in lad if 1 <= c <= cap})


# ── 4. 请求数策略 ──────────────────────────────────────────────
# 单请求耗时标定（2026-11-06 生产冒烟 c=4 实测 + 历史水位饱和吞吐）:
#   DS : TTFT 241ms/4016tok → 预填充 16.6k tok/s；TPOT 3.05ms → 出字 328 tok/s
#   GLM: TTFT 312ms/1022tok → 预填充 3.3k  tok/s；TPOT 8.28ms → 出字 121 tok/s
#   KIMI: 无冒烟实测，按历史水位档反推（保守值，误差可能 ±40%）
# d_sat = 该模型历史实测的最高输出吞吐（饱和后并发再加也不涨），用于高并发档的时长下限。
MODEL_SPEED = {
    # 2026-11-06 用生产监控（Grafana / Prometheus，10.99.134.3）7 天实测重标。
    # 此前 KIMI 三项全是拍的估值，与实际差 3~6 倍，用户要求按实测改。
    #
    # p_single（预填充 tok/s）:
    #   监控口径 = 平均输入 tokens ÷ (平均 TTFT − 平均 queue_time)，扣掉排队只留纯预填充。
    #   KIMI 8837（输入 7427tok 有统计意义）；GLM/DS 生产输入仅 233/1033 tok，被固定开销
    #   淹没无法反推，沿用冒烟实测 3276 / 16600。
    # d_single（单流解码 tok/s）:
    #   取 7 天平均 TPOT 的**一半**——平均 TPOT 含排队与批内争抢，低载单流约快一倍。
    #   实测均值 TPOT: DS 10.87ms / GLM 23.74ms / KIMI 31.35ms；
    #   与冒烟 c=4 结果交叉校验（DS 3.05ms=328、GLM 8.28ms=121），本表偏保守 1.5~2 倍。
    # d_sat（饱和输出 tok/s）:
    #   取 max(7 天 gen_throughput 峰值, 历史饱和实测)。**不能只取 7 天峰值**——它是下限不是
    #   上限，GLM 生产流量极小（均输入 233tok），7 天峰值 2792 远未压满，直接用会把
    #   高并发档时长高估 2 倍。故与历史饱和 5610 取大。
    "DS":   {"p_single": 16600, "d_single": 184, "d_sat": 19554},
    "GLM":  {"p_single": 3276,  "d_single": 84,  "d_sat": 5610},
    "KIMI": {"p_single": 8837,  "d_single": 64,  "d_sat": 4627},
}

# 单点时长预算（秒）。低并发档按它裁剪样本，避免"20 个样本串行 × 单请求 70s = 25 分钟"。
# 64K/128K 给更宽的预算: 这两个档每模型只有 3 个点、单请求几十秒，多给 2.5 分钟换 2~4 个样本
# 比省那点时间划算（超长文档是客户最关心的场景，4 个样本连粗 p95 都勉强）。
POINT_BUDGET_S = 150
POINT_BUDGET_LONG_S = 300
LONG_INPUT_TOK = 65536
LOW_CONC = 16          # 该并发及以下才做预算裁剪（再高并发时样本随并发自然放大，不缺）


def est_single_s(model, in_tok, out_tok):
    """单请求端到端耗时估计（秒，低载无争抢口径）。未知模型返回 None 表示不裁剪。"""
    s = MODEL_SPEED.get(model)
    if not s:
        return None
    return in_tok / s["p_single"] + out_tok / s["d_single"]


def requests_for(in_tok, conc, out_tok=None, model=None):
    """每个数据点发多少请求 —— 分位数可信度定下限，单点时长预算定上限。

    业界口径（2026-11-06 复核后重写）:
      * p50 要有意义 ≥ 20 个样本；p95 要稳 ≥ 100 个样本；p99 要稳 ≥ 1000 个样本。
        旧规则短档 c=1 只发 5 个、长档只发 4 个，等于该档的 p95 是 4 个数里的最大值，
        在报告里没有解释力（用户明确指出"这种 p95 站不住"）。
      * 但压测不是抽样调查: 高并发档本身就在同时压数百个请求，样本会随并发自然放大，
        所以真正需要补的是**低并发档**——那里请求少、耗时长，最容易欠采样。
      * 低并发档的样本下限与"单点时长"直接冲突: c=1 时请求只能串行发，
        一条 4K/4K 请求在 GLM 上要约 35s、在 KIMI 上约 76s，凑 20 个就是 12~25 分钟。
        因此 c ≤ 16 的档位按 POINT_BUDGET_S 反裁样本（单请求就超预算 1/4 时才裁），
        裁到 4（c≤4）/ 8（c≤16）为止 —— 这 4~8 个点只作为**单流基线**，
        报告里不参与 p95/p99 横比，分位数判定一律用 c ≥ 32 的档。

    分层结果（未触发预算裁剪时，Kimi 128 并发为例）:
        1K/2K/4K : 20 / 20 / 24 / 48 / 96 / 192 / 288 / 384
        8K/16K   : 20 / 20 / 20 / 32 / 64 / 96 / 96 / 96
        32K/64K  : 12 / 12 / 12 / 24 / 64 / 64 / 64 / 64
        128K     : 12 / 12 / 12
    """
    if in_tok <= 4096:
        base = max(20, min(conc * 3, 400))
    elif in_tok <= 16384:
        base = max(20, min(conc * 2, 96))
    elif in_tok <= 65536:
        base = max(12, min(conc * 2, 64))
    else:
        base = max(12, min(conc * 2, 24))

    if out_tok and model and conc <= LOW_CONC:
        L = est_single_s(model, in_tok, out_tok)
        if L:
            budget = POINT_BUDGET_LONG_S if in_tok >= LONG_INPUT_TOK else POINT_BUDGET_S
            floor = 4 if conc <= 4 else 8
            base = max(floor, min(base, int(budget / L)))
    return base


# ── 5. 判定数学 ────────────────────────────────────────────────
def judge_point(ttft_ms, tpot_ms, slo):
    """返回余量、分级、出字速度。ttft/tpot 任一缺失则不可判。"""
    if ttft_ms is None or tpot_ms is None:
        return {"margin": None, "level": None, "reason": "指标缺失"}
    ttft_m = (slo["ttft"] - ttft_ms) / slo["ttft"]
    tpot_m = (slo["tpot"] - tpot_ms) / slo["tpot"]
    m = min(ttft_m, tpot_m)
    return {
        "ttft_margin": round(ttft_m, 4),
        "tpot_margin": round(tpot_m, 4),
        "margin": round(m, 4),
        "level": level_of(m),
        "bottleneck": "TTFT" if ttft_m <= tpot_m else "TPOT",
        "char_speed": round(1000.0 / tpot_ms, 1) if tpot_ms else None,
    }


def level_of(margin):
    if margin is None:
        return None
    if margin >= GREAT_MARGIN:
        return LEVEL_GREAT
    if margin >= 0:
        return LEVEL_OK
    return LEVEL_OVER


def capacity_of(rows, slo):
    """一个场景（一个 IO 档）下的承载能力: 体验很好并发 / 正常上限并发 / 上限点指标。

    rows: [{"concurrency","ttft_avg_ms","tpot_avg_ms","rps","tok_s","total_tok_s","error_rate"}]
    """
    judged = []
    for r in rows:
        j = judge_point(r.get("ttft_avg_ms"), r.get("tpot_avg_ms"), slo)
        if j["margin"] is None:
            continue
        judged.append({**r, **j})
    judged.sort(key=lambda x: x["concurrency"])
    great = [j for j in judged if j["level"] == LEVEL_GREAT]
    ok = [j for j in judged if j["level"] in (LEVEL_GREAT, LEVEL_OK)]
    return {
        "great_conc": max([j["concurrency"] for j in great], default=None),
        "ok_conc": max([j["concurrency"] for j in ok], default=None),
        "cap_point": ok[-1] if ok else None,
        "rows": judged,
    }


def tok_per_card(total_tok_s, cards):
    if not total_tok_s or not cards:
        return None
    return round(total_tok_s / cards, 1)


if __name__ == "__main__":
    # 算法自检: 用一组业界公开的 1K/1K 参考数据，验证"余量—分级"判定公式与业界口径一致。
    # 边界（2026-11-06 用户指示）: 只借鉴场景设计与判定思路；这些参考数字仅用于内部校验公式，
    # 不写进任何报告或交付物，也不与我们的实测做机型对比。
    _peer_1k = [(1, 326.71, 19.03), (2, 638.22, 19.19), (4, 478.80, 20.45), (8, 549.01, 20.66),
                (16, 610.97, 20.78), (32, 814.37, 22.96), (48, 989.64, 24.36), (64, 1439.74, 25.67)]
    slo_high = scenario_by_id("chat_high")
    slo_low = scenario_by_id("chat_low")
    print("并发  高并发对话余量/等级        低延迟对话余量/等级")
    for c, ttft, tpot in _peer_1k:
        a = judge_point(ttft, tpot, slo_high)
        b = judge_point(ttft, tpot, slo_low)
        print(f"{c:>3}  {a['margin']:+.1%} {a['level']:<6}  {b['margin']:+.1%} {b['level']}  ({a['bottleneck']})")
    print("\n阶梯 KIMI(128):", conc_ladder(128))
    print("阶梯 GLM(512):", conc_ladder(512))
    print("请求数: 8K/c64 =", requests_for(8192, 64), " 64K/c64 =", requests_for(65536, 64))
