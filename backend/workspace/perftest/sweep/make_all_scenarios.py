#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全场景复测 V2 计划生成器(三模型, 生产网关)

产出 bundle_v2/:
  plans/<KEY>/S-<KEY>-<SCENARIO>.json     —— 每个场景一个计划
  corpus.json                            —— Agent 调用语料(由 ../agent/corpus_synth.py 生成)
  run_queue_all_v2.py                    —— 串行总队列(健康探针 + base + 断点续跑 + 未完结场景再跑 2 轮)
  run_queue_all_v2.sh                    —— 远程 nohup 启动包装

用法:
  python make_all_scenarios.py --env prod --out bundle_v2
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from creds import CONC_LIMITS, GW_CHAT, KEY_LIST, MODEL_IDS, R_RESULTS  # noqa: E402

# 生产网关的模型名大小写敏感(2026-11-03 复盘): Kimi 必须写 Kimi-K3
# water = 人工核定生产水位(2026-11-03 21:26 用户裁定): DS=160, GLM=288, KIMI=128
# 说明: 这些数值是生产侧的排产水位, 报告只按"人工核定值"对外, 不展开推导依据。
MODELS = {
    "DS":   {"model": MODEL_IDS["DS"], "water": 160, "spike": 320, "max_tokens_long": 4096},
    "GLM":  {"model": "GLM-5.3",             "water": 288, "spike": 500, "max_tokens_long": 4096},
    "KIMI": {"model": "Kimi-K3",             "water": 128, "spike": 256, "max_tokens_long": 8000},
}

ENVS = {
    "prod": {"url": GW_CHAT,
             "api_key": KEY_LIST[0],
             "api_keys": KEY_LIST,
             "outputs_dir": R_RESULTS},
}

# ── 档位合法性守卫（2026-11-06 用户核定）─────────────────────────
# 压测档位必须同时满足: ≤ 模型总并发上限, 且 ≤ key 池能承载的分片总量(n_keys × 单key上限)。
# 现场教训: GOODPUT 的 w*1.1、CHOKE 的 1.6×w 曾算出超过 KIMI 总上限 128 的档位(140 / 205),
# 打上去只会拿到 429, 把"水位不达标"的错误率污染成假结论。
N_KEYS = len(KEY_LIST)


def cap_of(key):
    """该模型在现有 key 池下真实可压到的并发天花板。"""
    per_key, total = CONC_LIMITS[key]
    return min(total, per_key * N_KEYS)


def guard_tiers(key, sid, tiers):
    """clamp 到天花板 + 去重 + 升序。被削/被去重的档位打到 stdout 留痕。"""
    cap = cap_of(key)
    seen, out, notes = set(), [], []
    for t in tiers:
        t = int(t)
        t2 = max(1, min(t, cap))
        if t2 in seen:
            notes.append(f"{t}:dup")
            continue
        if t != t2:
            notes.append(f"{t}->{t2}:clamp(cap={cap})")
        seen.add(t2)
        out.append(t2)
    out.sort()
    if notes:
        print(f"  [guard] {sid}: {', '.join(notes)} | 最终 {out}", flush=True)
    return out


# ── 稳态测量窗口口径（2026-11-06）──────────────────────────────
# 实测依据（30min 水位档按 5min 切窗重算）:
#   首个 5min 冷 KV cache: GLM c259 p95 1068ms → 稳态 638ms（高 67%），必须弃用;
#   5min 之后各档 TTFTavg/p95 极差 ≤6.6%，"跑 10min" 与 "跑满 30min" 结论差 ≤1%。
# 故水位档 = discard 180s + 有效窗 600s（13min），长稳检测只留 SOAK 一档。
DISCARD_S = 180
MEASURE_S = 600
MIN_SAMPLES = 3000      # 成功请求数下限（保证 p99 有 ≥100 个样本）


def water_fields():
    return {"duration": MEASURE_S + DISCARD_S, "measure_s": MEASURE_S,
            "discard_s": DISCARD_S, "min_success_requests": MIN_SAMPLES}

# 本地结果镜像根目录(远端跑完后 rsync 回来的那份), 用于读历史基线
LOCAL_RESULTS = os.path.join(HERE, "results_prod_v2")


def find_ttft_p95_baseline(sid):
    """读历史同场景 sweep_summary.json 的 ttft_p95_ms 中位数, 作为漂移判定基线.
    找不到足够历史数据时返回 None(orchestrator 跳过 drift 判).
    """
    pat = os.path.join(LOCAL_RESULTS, f"{sid}", "**", "sweep_summary.json")
    vals = []
    for fp in glob.glob(pat, recursive=True):
        try:
            s = json.load(open(fp, encoding="utf-8"))
            tiers = [t for t in (s.get("tiers") or []) if t.get("status") == "completed"]
            for t in tiers:
                v = (t.get("flat") or {}).get("ttft_p95_ms")
                if isinstance(v, (int, float)) and v and v > 0:
                    vals.append(v)
        except Exception:
            continue
    if len(vals) < 2:
        return None
    vals.sort()
    return round(vals[len(vals) // 2], 1)


PROMPT = "用三句话解释什么是性能测试"
PROMPT_LONG = "请基于以下背景写一篇不少于400字的分析: 某电商平台在大促期间需要压测一个客服 Agent 的后端," \
    "该 Agent 会调用知识库检索、工单创建、指标查询三个工具, 面向内部运营同学。" \
    "请写出测试目标、流量形态、断言口径、数据源与水位选择依据。"

# 场景执行顺序: 短的在前, 长驻在后; 水位验证压底(数据集口径 → Agent 口径)
# 每项: (scenario_key, title, runner, plan_fields)
def build_plans(key, env, out_root):
    m = MODELS[key]
    w = m["water"]
    tiers_w = [max(1, round(w * 0.3)), max(1, round(w * 0.7)), max(1, round(w * 0.9))]
    # 2026-11-04 多 key 支持: 计划注入 api_keys + per_key_limit(并发硬限制, 见 creds.CONC_LIMITS)
    base = {"url": env["url"], "api_key": env["api_key"], "api_keys": env["api_keys"],
            "per_key_limit": CONC_LIMITS[key][0], "model": m["model"],
            "outputs_dir": env["outputs_dir"], "read_timeout": 600, "cooldown": 20}
    plans = []

    def add(sc, title, runner, **fields):
        p = dict(base)
        p.update(fields)
        p["sid"] = f"S-{key}-{sc}"
        p["scenario"] = sc
        p["title"] = title
        p["runner"] = runner
        # 所有带并发档位的场景统一过守卫（sweep/agent/prefix_cache 用 tiers 字段）
        if runner in ("sweep", "agent", "prefix_cache") and p.get("tiers"):
            p["tiers"] = guard_tiers(key, p["sid"], p["tiers"])
        plans.append(p)

    # 1 模型预热 (loc= 4, 3min)
    add("WARMUP", "模型预热场景", "sweep",
        tiers=[4], duration=180, max_tokens=128, prompt=PROMPT)
    # 2 基准测试 单会话参照
    add("BASELINE", "基准测试(单会话参照系)", "sweep",
        tiers=[1], duration=120, max_tokens=128, prompt=PROMPT)
    # 4 TTFT 梯度矩阵: 短/长输入 × 3 档
    add("TTFT_GRID_SHORT", "TTFT梯度矩阵-分组A(短输入)", "sweep",
        tiers=[16, 64, 128], duration=90, max_tokens=512, prompt=PROMPT)
    add("TTFT_GRID_LONG", "TTFT梯度矩阵-分组B(长输入~1k字)", "sweep",
        tiers=[16, 64, 128], duration=90, max_tokens=512, prompt=PROMPT_LONG)
    # 6 突发流量冲击 (spike 封顶到总并发上限, 2026-11-04 硬限制)
    # 2026-11-05 评审后支持 ramp 模式：plan 里加 use_ramp=True 走 ramp_runner.py，
    # burst ratio 从 start_ratio 起按 step_ratio 阶梯升档，直至首次出现错误率>err_stop 阈值
    total_lim = CONC_LIMITS[key][1]
    add("BURST", "突发流量冲击-峰值段", "burst",
        base_conc=max(2, round(w * 0.15)), base_s=120,
        burst_conc=min(m["spike"], total_lim), burst_s=60,
        recovery_s=120, cycles=3, max_tokens=128, prompt=PROMPT,
        think_time=[0.1, 0.6],
        # ramp 模式参数（plan 里 use_ramp=True 时生效）
        use_ramp=False,          # 开关，默认关（保持兼容）
        water_conc=w,            # 水位并发（ramp 模式计算 burst ratio 用）
        start_ratio=1.2, step_ratio=0.3, max_ratio=4.0,
        err_stop_threshold=1.0)
    # 5 长文本生成稳定性 (2 档看长输出是否抖)
    # 2026-11-05 TTFT 判据改造: 长输入 prefill 物理开销大(几 KB 输入 TTFT 秒级是常态),
    # 不再用短输入那条绝对线(avg ≤1087ms)硬卡。改为:
    #   只记 P95, 与本地历史基线镜像(results_prod_v2)对比, 漂移超 1.5x 才告警
    lt_sid = f"S-{key}-LONGTEXT"
    add("LONGTEXT", f"长文本生成稳定性(max_tokens={m['max_tokens_long']})", "sweep",
        tiers=[4, 8], duration=600, discard_s=120, max_tokens=m["max_tokens_long"], prompt=PROMPT_LONG,
        read_timeout=900,
        ttft_baseline_ms=find_ttft_p95_baseline(lt_sid),
        ttft_baseline_conc=8,
        ttft_drift_threshold=1.5)
    # 8 并发极限加密扫荡 128-224 (档位封顶到总并发上限, 超上限档直接不生成)
    # 2026-11-05 起本场景（DENSE）已废弃封存（不再生成，如需加密扫荡请改用 EXTEND 场景）：
    #   与 SOAK / WATER_DS / TTFT_GRID 档位重叠，无增量信息。
    # 作废旧计划由历史目录 results_prod_v2/S-*-DENSE 保留追溯, 新 plan 不再 re-generate。
    pass   # DENSE 已废弃，跳过 add
    # 3 驻点测试 30min (驻点 = 生产水位; 全场景里唯一保留 30min 长稳窗的场景)
    add("SOAK", "驻点测试(水位 × 30min)", "sweep",
        tiers=[w], duration=1800, discard_s=DISCARD_S, max_tokens=512, prompt=PROMPT)
    # 7 混合负载 (2026-11-06: 30min → 15min, 混合比与稳定性 5min 内即收敛)
    add("MIXED", "混合负载压力测试-15min驻点", "mixed",
        conc=w, duration=900, discard_s=120, think_time=[0.5, 2.0],
        workloads=[
            {"name": "short_128", "weight": 0.6, "max_tokens": 128, "prompt": PROMPT},
            {"name": "mid_512", "weight": 0.3, "max_tokens": 512, "prompt": PROMPT},
            {"name": "long_4096", "weight": 0.1, "max_tokens": m["max_tokens_long"], "prompt": PROMPT_LONG},
        ])
    # 9 产能水位验证(数据集, 30/70/90%) —— 2026-11-06 起每档 13min(弃用 180s + 有效窗 600s)
    add("WATER_DS", "产能水位验证(数据集口径 30/70/90% × 13min)", "sweep",
        tiers=tiers_w, max_tokens=512, prompt=PROMPT, **water_fields())
    # 10 产能水位验证(Agent 调用形态 30/70/90%)
    # think_time 与 MIXED 对齐为 [0.5,2.0](原 [1.5,4.0] 使 RPS 显著低于数据集形态，2026-11-05 评审后修正)
    # 2026-11-05 TTFT 判据改造: Agent 形态带 system_scale=1600 前缀, prefill 本就比纯数据集重,
    # 不再用 GOODPUT 那条绝对线(avg≤1087), 改为与本地历史镜像对比的 P95 漂移判据 + KV 命中稳定性判。
    wa_sid = f"S-{key}-WATER_AGENT"
    add("WATER_AGENT", "产能水位验证(Agent 调用形态 30/70/90% × 13min)", "agent",
        tiers=tiers_w, max_tokens=320, system_scale=1600,
        think_time=[0.5, 2.0],
        ttft_baseline_ms=find_ttft_p95_baseline(wa_sid),
        ttft_baseline_conc=max(1, round(w * 0.9)),
        ttft_drift_threshold=1.5,
        kv_hit_drop_threshold=0.3,
        **water_fields())

    # ── 2026-11-05 评审后新增场景（默认不生成，plan 里 use_new_scenarios=True 时开启）──
    use_new = os.environ.get("ENABLE_NEW_SCENARIOS", "0") == "1"

    # N1 INTERACTIVE — 智能体交互 SLO 验证（研发优化后回归用，非排产）
    if use_new:
        add("INTERACTIVE", "交互式 SLO 验证(MLPerf Interactive)", "agent",
            tiers=[int(w * 0.5), int(w * 0.9), min(int(w * 1.2), CONC_LIMITS[key][1])],
            duration=600, max_tokens=128, system_scale=800,
            think_time=[0.3, 1.0],
            slo={"ttft_p99_max_ms": 500, "tpot_p99_max_ms": 60},
            warmup_discard_n=10)

    # N2 CAPACITY_GOODPUT — goodput 水位验证
    # 2026-11-06: 判据是 err≤1% 且 TTFTavg≤1087ms, 同属"稳态指标", 30min 无额外信息 → 与水位档同口径 13min
    if use_new:
        add("GOODPUT", "goodput 水位验证(请求级 SLO)", "agent",
            tiers=[int(w * 0.9), w, int(w * 1.1), min(int(w * 1.2), CONC_LIMITS[key][1])],
            max_tokens=320, system_scale=1600,
            think_time=[0.5, 2.0],
            goodput_slo={"err_max_pct": 1.0, "ttft_avg_max_ms": 1087},
            **water_fields())

    # N3 CHOKE_OFF — 夹紧/黑场定位（扫 1.2×/1.4×/1.6× 水位）
    # 2026-11-06 守卫: 只生成真实可压的比例。KIMI 水位 128 = 总并发上限, 不存在"超水位"空间,
    # 1.2× 就已经 153 > 128, 硬跑只会拿 429 → 该模型直接不生成此场景。
    if use_new:
        cap = cap_of(key)
        ratios = [r for r in (1.2, 1.4, 1.6) if max(1, int(round(w * r))) <= cap]
        if ratios:
            add("CHOKE", "夹紧定位(>水位)", "choke",
                choke_ratios=ratios,
                water_conc=w,
                duration=100, max_tokens=512, prompt=PROMPT_LONG,
                per_key_limit=CONC_LIMITS[key][0])
        else:
            print(f"  [guard] S-{key}-CHOKE: 水位 {w} 已达天花板 {cap}, 无超水位空间, 跳过该场景",
                  flush=True)

    # N4 PREFIX_CACHE — KV 前缀缓存命中率验证（共享 512-token 前缀）
    if use_new:
        add("PREFIX_CACHE", "前缀缓存命中率验证", "prefix_cache",
            water_conc=w,
            prefix_concurrency=max(1, int(w * 0.2)),
            wait_between_round_s=30,
            max_tokens=128, prompt=PROMPT)

    return plans, tiers_w


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", default="prod", choices=list(ENVS))
    ap.add_argument("--out", default=os.path.join(HERE, "bundle_v2"))
    args = ap.parse_args()

    out_root = os.path.abspath(args.out)
    if os.path.isdir(out_root):
        shutil.rmtree(out_root)
    os.makedirs(os.path.join(out_root, "plans"), exist_ok=True)

    env = ENVS[args.env]
    for key in MODELS:
        plans, tiers_w = build_plans(key, env, out_root)
        d = os.path.join(out_root, "plans", key)
        os.makedirs(d, exist_ok=True)
        for p in plans:
            p = dict(p)
            p["outputs_dir"] = env["outputs_dir"]
            fp = os.path.join(d, f"{p['sid']}.json")
            json.dump(p, open(fp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

        # 2026-11-05: DENSE 场景废弃封存, 若有残留的旧 plan 则打封存戳防止误读
        dense_fp = os.path.join(d, f"S-{key}-DENSE.json")
        if os.path.exists(dense_fp):
            with open(dense_fp, encoding="utf-8") as fh:
                dp = json.load(fh)
            dp["deprecated"] = True
            dp["deprecated_reason"] = "2026-11-05 评审：与 SOAK/WATER_DS/TTFT_GRID 重叠，被 EXTEND 极限扫荡覆盖"
            json.dump(dp, open(dense_fp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

        print(f"[{key}] {len(plans)} 个场景计划, 水位档位: {tiers_w}")

    # Agent 语料打进去
    import subprocess as _sp
    corpus_dst = os.path.join(out_root, "corpus.json")
    _sp.run([os.sys.executable, os.path.join(HERE, "..", "agent", "corpus_synth.py"),
             "--n", "96", "--out", corpus_dst], check=True)

    # 可执行器拷贝(放 bin/)
    bin_dir = os.path.join(out_root, "bin")
    os.makedirs(bin_dir, exist_ok=True)
    for f in ("tier_runner.py", "sweep_orchestrator.py", "burst_runner.py", "mixed_runner.py",
              "ramp_runner.py", "choke_runner.py", "prefix_cache_runner.py"):
        shutil.copy(os.path.join(HERE, f), os.path.join(bin_dir, f))
    for f in ("agent_runner.py", "corpus_synth.py", "run_tier.py", "slo_calculator.py"):
        shutil.copy(os.path.join(HERE, "..", "agent", f), os.path.join(bin_dir, f))
    # 远程总队列(用 .venv python)
    q_py = os.path.join(bin_dir, "run_queue_all_v2.py")
    # queue runner 由 bundle_v2_queue.py 模板生成(同目录)
    here_queue = os.path.join(HERE, "run_queue_all_v2.py")
    shutil.copy(here_queue, q_py)

    sh = os.path.join(out_root, "run_queue_all_v2.sh")
    with open(sh, "w", encoding="utf-8", newline="\n") as f:
        f.write("#!/usr/bin/env bash\nset -u\ncd \"$(dirname \"$0\")\"\n")
        f.write("unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY all_proxy\nexport NO_PROXY='*' no_proxy='*'\n")
        f.write("PY=${PY:-/root/perftest/server_bundle_scenarios/.venv/bin/python}\n")
        f.write('LOG=queue_all_v2_$(date +%Y%m%d_%H%M%S).out\n')
        f.write('$PY bin/run_queue_all_v2.py 2>&1 | tee -a "$LOG"\n')
    os.chmod(sh, 0o755)
    print("写队列:", sh)
    print("根目录:", out_root)


if __name__ == "__main__":
    main()
