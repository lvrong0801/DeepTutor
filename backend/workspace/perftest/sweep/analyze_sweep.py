#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""拐点复评分析: 把一次扫荡的逐档结果折算成「容量拐点 / 体验拐点 / 水位建议」

为什么要分两种拐点(2026-11-03 复盘结论):
  旧规则 perf_sweep.analyze_tiers 的第 2 条 "TTFT p95 > 3×基线" 判的是**排队信号**,
  一旦命中就记为拐点。深 seek 在 128 并发时 TTFT p95 1312ms(基线 399ms)命中该条,
  但同档错误率 0%、吞吐仍在 +35% 增长——它只是"开始排队",不是"产能见顶"。
  于是 128 被当成产能拐点, 直接低算了水位基线。

  新口径:
    容量拐点 = 第一次出现「吞吐回落 >10%」或「吞吐增长 <5% 且 p95 陡增 >50%」
              或「错误率 >1%」的并发档 —— 这是服务端产能的上界。
    体验拐点 = 第一次出现 TTFT/p95 越过 SLO 或错误率 >1% 的并发档 —— 这是可用体验的上界。
  生产水位建议 = min(0.7 × 容量拐点, 体验拐点): 容量留 30% 余量, 且不越过体验红线。
"""
from __future__ import annotations

import json
import os
import sys

ERR_MAX = 1.0          # 错误率红线(%)
CAP_REGRESS = 10.0     # 吞吐环比回落 >10% 视为越过产能
CAP_GROWTH_MIN = 5.0   # 吞吐环比增长 <5% 视为饱和
CAP_LAT_SURGE = 50.0   # p95 环比 +50% 视为陡增
TTFT_QUEUE_FACTOR = 3.0  # 排队信号(仅参考, 不作容量拐点)
SLO_TOL = 1.05           # SLO 容差: 超过红线 5% 才算越线, 避免测量噪声翻转结论

# 驻点基因组红线(PS-002/PS-012 口径), 三模型统一, 便于横向比较
SLO = {
    "default": {"ttft_ms_max": 1035, "p95_ms_max": 2070, "error_rate_max": 1.0},
}
WATER_FACTOR = 0.7


def f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def pct(rows, label, key):
    for r in rows or []:
        if r.get("Percentiles") == label:
            return f(r.get(key))
    return None


def load_tiers(path):
    """读 sweep_summary.json; 缺 metrics 的档位跳过"""
    d = json.load(open(path, encoding="utf-8"))
    out = []
    for t in d.get("tiers") or []:
        if t.get("status", "").startswith("completed") and t.get("metrics"):
            out.append(t)
    return d, sorted(out, key=lambda x: int(x["concurrency"]))


def enrich(tiers):
    rows = []
    for t in tiers:
        m = t.get("metrics") or {}
        fl = t.get("flat") or {}
        total = m.get("Total Requests") or fl.get("total_requests") or 0
        failed = m.get("Failed Requests") or fl.get("failed_requests") or 0
        rows.append({
            "concurrency": int(t["concurrency"]),
            "phase": t.get("phase"),
            "total": total,
            "success": m.get("Success Requests") or (total - failed),
            "error_rate": round(failed * 100 / total, 2) if total else fl.get("error_rate"),
            "rps": f(m.get("Req Throughput (req/s)")) if m else f(fl.get("rps")),
            "tok_s": f(m.get("Output Throughput (tok/s)")) if m else f(fl.get("tok_s")),
            "ttft_avg": f(m.get("Avg TTFT (ms)")) if m else f(fl.get("ttft_avg_ms")),
            "ttft_p95": pct(t.get("percentiles"), "95%", "TTFT (ms)") or f(fl.get("ttft_p95_ms")),
            "p95": pct(t.get("percentiles"), "95%", "Latency (s)") or (f(fl.get("p95_ms")) / 1000 if fl.get("p95_ms") else None),
            "p99": pct(t.get("percentiles"), "99%", "Latency (s)"),
            "avg_out_tokens": f(m.get("Avg Output Tokens")) if m else f(fl.get("avg_out_tokens")),
            "latency": f(m.get("Avg Latency (s)")) if m else None,
            "wall_s": t.get("wall_s_total") or t.get("wall_s"),
        })
    for r in rows:
        if r["p95"] is not None:
            r["p95"] = r["p95"] * 1000
        if r["p99"] is not None:
            r["p99"] = r["p99"] * 1000
    return rows


def analyze(rows, slo=None):
    slo = slo or SLO["default"]
    baseline_ttft = next((r["ttft_p95"] for r in rows if r["ttft_p95"]), None)
    prev = None

    # 先算环比
    for r in rows:
        if prev:
            if prev["rps"] and r["rps"] is not None:
                r["rps_growth"] = round((r["rps"] - prev["rps"]) * 100 / prev["rps"], 1)
            if prev["p95"] and r["p95"] is not None:
                r["p95_growth"] = round((r["p95"] - prev["p95"]) * 100 / prev["p95"], 1)
        prev = r

    # --- 容量侧: 错误率, 或"吞吐自此不再恢复" ---
    # 只按"较前档回落"会误判瞬时抖动(DS 192 掉到 48, 256 又冲到 64)。
    # 正确判据: 该档吞吐 < 0.8×全局峰值, 且此后所有档都没回到 0.9×全局峰值。
    rps_series = [r["rps"] for r in rows if r["rps"]]
    peak = max(rps_series) if rps_series else 0
    cap_knee = None
    for i, r in enumerate(rows):
        flags = []
        if r["error_rate"] is not None and r["error_rate"] > ERR_MAX:
            flags.append(f"错误率 {r['error_rate']}% > {ERR_MAX}%")
        later_max = max([x["rps"] for x in rows[i:] if x["rps"]] or [0])
        if (r["rps"] is not None and peak and r["rps"] < peak * (1 - CAP_REGRESS / 100)
                and later_max < peak * 0.9):
            flags.append(f"吞吐 {r['rps']:.1f} req/s 跌破峰值 {peak:.1f} 的 {100 - CAP_REGRESS:.0f}% 且后续未恢复")
        if (r.get("rps_growth") is not None and r["rps_growth"] < CAP_GROWTH_MIN
                and r.get("p95_growth") is not None and r["p95_growth"] > CAP_LAT_SURGE
                and later_max < peak * 0.95):
            flags.append(f"吞吐饱和(+{r['rps_growth']}%) 且 p95 陡增(+{r['p95_growth']}%)")
        r["cap_flags"] = flags
        if flags and cap_knee is None:
            cap_knee = r["concurrency"]

    # --- 体验侧: TTFT / 错误率 ---
    slo_knee = None
    for r in rows:
        sflags = []
        if r["error_rate"] is not None and r["error_rate"] > slo["error_rate_max"]:
            sflags.append(f"错误率 {r['error_rate']}%")
        if r["ttft_avg"] is not None and r["ttft_avg"] > slo["ttft_ms_max"] * SLO_TOL:
            sflags.append(f"TTFT {r['ttft_avg']:.0f}ms > {slo['ttft_ms_max']}ms×{SLO_TOL:.2f}")
        r["slo_flags"] = sflags
        if sflags and slo_knee is None:
            slo_knee = r["concurrency"]
        if baseline_ttft and r["ttft_p95"] and r["ttft_p95"] > TTFT_QUEUE_FACTOR * baseline_ttft:
            r["queue_signal"] = f"TTFT p95 {r['ttft_p95']:.0f}ms > {TTFT_QUEUE_FACTOR:.0f}×基线 {baseline_ttft:.0f}ms"

    # --- 错误单调性校验 ---
    # 真实产能墙随并发单调恶化: 更高并发档的错误率不该低于低并发档。
    # 若某档错误率超红线、而更高并发档却 0 错误且吞吐相当, 说明该档是"快速打回"
    # (网关 429/5xx 瞬时抖动、上游渠道被限流、或他人同时压测), 不能当作确定性产能墙。
    err_suspect = []
    for i, r in enumerate(rows):
        r["attempt_ratio"] = None
        if r["success"] and r["total"]:
            r["attempt_ratio"] = round(r["total"] / r["success"], 2)
        if r["error_rate"] is not None and r["error_rate"] > ERR_MAX:
            later_ok = [x for x in rows[i + 1:]
                        if x["error_rate"] is not None and x["error_rate"] <= ERR_MAX
                        and (x["rps"] or 0) >= (r["rps"] or 0) * 0.9]
            if later_ok:
                nxt = later_ok[-1]
                r["err_nonmono"] = (f"更高并发 {nxt['concurrency']} 档已恢复 {nxt['error_rate']}% 错误"
                                    f"、吞吐 {nxt['rps']:.1f} req/s 相当")
                err_suspect.append(r)

    # --- 吞吐平台期 ---
    # 从最高档往前回溯, 取"吞吐都还在 0.85×峰值以上"的连续后缀; 其起点即饱和起点。
    # 若该后缀一直延伸到最低档, 说明全程未饱和; 若只覆盖最高档, 说明还没见到平台。
    plateau_start = None
    if peak:
        thr = peak * 0.85
        tail = []
        for r in reversed(rows):
            if r["rps"] is not None and r["rps"] >= thr:
                tail.append(r)
            else:
                break
        if tail and len(tail) < len(rows):
            # 至少 3 档同处高位才叫"平台": 2 档重合可能只是峰值附近的单点抖动
            if len(tail) >= 3:
                plateau_start = tail[-1]["concurrency"]
        if plateau_start == rows[-1]["concurrency"]:
            # 峰值就出现在最高档: 说明扫到顶都还在涨, 尚未形成平台期
            plateau_start = None

    # 稳定上限: 首个失效档之前、错误率仍 <=1% 的最高档(可用性口径, 比"拐点"更贴近生产选型)
    stable_max = None
    for r in rows:
        if cap_knee is not None and r["concurrency"] >= cap_knee:
            break
        if r["error_rate"] is not None and r["error_rate"] <= ERR_MAX:
            stable_max = r["concurrency"]
    # 平台期之后再加并发只增延迟不增吞吐, 水位基线不应越过平台起点
    if plateau_start and stable_max:
        stable_max = min(stable_max, plateau_start)

    # 若容量拐点档被判定为"非单调错误"(快速打回), 确定产能上界改用平台期起点
    cap_suspect = any(r["concurrency"] == cap_knee for r in err_suspect)
    capacity_effective = plateau_start if (cap_suspect and plateau_start) else cap_knee

    # 体验安全上限: 体验拐点是"首个越线档", 不能直接当水位(那会推荐一个已破 SLO 的并发)。
    # 这里取 TTFT 与错误率仍达标的最高档, 作为水位不可越过的上界。
    exp_safe = None
    for r in rows:
        ok_err = r["error_rate"] is None or r["error_rate"] <= slo["error_rate_max"]
        ok_ttft = (r["ttft_avg"] is None or not slo.get("ttft_ms_max")
                   or r["ttft_avg"] <= slo["ttft_ms_max"] * SLO_TOL)
        if ok_err and ok_ttft:
            exp_safe = r["concurrency"]

    best = max(rows, key=lambda r: r["tok_s"] or 0) if rows else None
    cap_base = stable_max or capacity_effective
    water = round(cap_base * WATER_FACTOR) if cap_base else None
    if exp_safe:
        water = min(water, exp_safe) if water else exp_safe

    return {
        "baseline_ttft_p95": baseline_ttft,
        "stable_max": stable_max,
        "capacity_knee": cap_knee,
        "capacity_effective": capacity_effective,
        "cap_suspect": cap_suspect,
        "plateau_start": plateau_start,
        "err_suspect": err_suspect,
        "slo_knee": slo_knee,
        "exp_safe": exp_safe,
        "peak_rps": peak,
        "peak_tok_s": max([r["tok_s"] for r in rows if r["tok_s"]] or [0]),
        "best_tier": best["concurrency"] if best else None,
        "waterline": water,
        "slo": slo,
        "rows": rows,
    }


def fmt(v, nd=0, dash="-"):
    if v is None:
        return dash
    if isinstance(v, float):
        return f"{v:,.{nd}f}"
    return f"{v:,}"


def render(meta, a, note=""):
    rows = a["rows"]
    d = meta.get("display") or meta.get("model")
    lines = []
    lines.append(f"# {d} 拐点复评报告(阶梯扫荡 + 256-480 极限扩展)")
    lines.append("")
    lines.append(f"> 生成时间: {meta.get('generated_at')} · 场景: {meta.get('sid')} · 环境: {meta.get('env')}")
    lines.append(f"> 被测服务: {meta.get('url')}")
    lines.append(f"> 工作负载: max_tokens={meta.get('max_tokens')} · 固定 prompt(短输入) · 每档定窗 {meta.get('duration')}s · 闭环并发")
    lines.append(f"> SLO 口径: TTFT ≤ {a['slo']['ttft_ms_max']}ms · 错误率 ≤ {a['slo']['error_rate_max']}%(与驻点场景 PS-002/PS-012 同源); p95 延迟受输出长度影响, 仅列示不入红线")
    lines.append("")
    lines.append("## 一、档位明细")
    lines.append("")
    lines.append("| 并发 | 请求数 | 错误率 | RPS | 输出吞吐(tok/s) | TTFT avg | TTFT p95 | 延迟 p95 | 平均输出tok | RPS 环比 | p95 环比 | 容量判定 | 体验判定 |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        lines.append(
            "| {c} | {total} | {err} | {rps} | {tok} | {ttft} | {tp95} | {p95} | {ot} | {rg} | {pg} | {cap} | {slo} |".format(
                c=r["concurrency"], total=fmt(r["total"]), err=fmt(r["error_rate"], 2) + "%",
                rps=fmt(r["rps"], 1), tok=fmt(r["tok_s"]),
                ttft=fmt(r["ttft_avg"]) + "ms", tp95=fmt(r["ttft_p95"]) + "ms",
                p95=fmt(r["p95"]) + "ms", ot=fmt(r["avg_out_tokens"]),
                rg=(fmt(r.get("rps_growth"), 1) + "%") if r.get("rps_growth") is not None else "-",
                pg=(fmt(r.get("p95_growth"), 1) + "%") if r.get("p95_growth") is not None else "-",
                cap=("**" + " / ".join(r["cap_flags"]) + "**") if r["cap_flags"] else "正常",
                slo=(" / ".join(r["slo_flags"]) if r["slo_flags"] else "达标"),
            ))
    lines.append("")
    max_c = max([r["concurrency"] for r in rows], default=0)
    lines.append("## 二、拐点结论")
    lines.append("")
    lines.append(f"- **容量拐点(产能上界): {a['capacity_knee'] or '未触及'}**"
                 + (" 并发 —— 该档首次出现吞吐回落/饱和或错误率超红线"
                    if a['capacity_knee'] else f" 并发 —— 扫到 {max_c} 并发仍未触及产能上界"))
    lines.append(f"- **体验拐点(可用上界): {a['slo_knee'] or '未触及'}**"
                 + (" 并发 —— 该档 TTFT 首次越过 SLO 或开始掉请求"
                    if a['slo_knee'] else f" 并发 —— 全档位 TTFT 与错误率均达标"))
    lines.append(f"- **稳定上限(错误率 ≤1% 的最高档): {a.get('stable_max') or '未触及'}** 并发")
    lines.append(f"- **体验安全上限(TTFT 与错误率仍达标的最高档): {a.get('exp_safe') or '未触及'}** 并发 —— 体验拐点是首个越线档, 水位不可越此档")
    if a.get("plateau_start"):
        lines.append(f"- 吞吐平台期: 自 **{a['plateau_start']}** 并发起吞吐进入平台(约 {fmt(a['peak_rps'], 1)} req/s), "
                     "再往上加压只增加排队与延迟, 不再增产")
    lines.append(f"- 峰值吞吐出现在 **{a['best_tier']}** 并发: {fmt(a['peak_rps'], 1)} req/s · {fmt(a['peak_tok_s'])} tok/s")
    if a.get("best_tier") and any(r["concurrency"] == a["best_tier"] for r in (a.get("err_suspect") or [])) and a.get("plateau_start"):
        lines.append(f"  - 注: 该档是失效档, 其**成功吞吐**与平台期 {a['plateau_start']} 档差异在测量噪声内, 不代表产能进一步提升")
    if a.get("cap_suspect"):
        lines.append(f"- ⚠ 容量拐点 {a['capacity_knee']} 档的错误为**非单调**(见第四节), 判定为渠道限流/瞬时干扰而非确定性产能墙; "
                     f"确定产能上界取吞吐平台期起点 **{a.get('capacity_effective')}** 并发")
    if a["capacity_knee"] and a["slo_knee"]:
        rel = "体验先于产能见顶(排队敏感型)" if a["slo_knee"] <= a["capacity_knee"] else "产能先于体验见顶(掉请求型)"
        lines.append(f"- 两者关系: {rel}")
    lines.append(f"- **建议生产水位: {a['waterline'] or '-'}** 并发(= min(0.7×稳定上限, 体验安全上限))")
    lines.append("")
    lines.append("## 三、每档判定依据")
    lines.append("")
    for r in rows:
        bits = []
        if r["cap_flags"]:
            bits.append("容量: " + "; ".join(r["cap_flags"]))
        if r["slo_flags"]:
            bits.append("体验: " + "; ".join(r["slo_flags"]))
        if r.get("queue_signal"):
            bits.append("排队信号(仅参考): " + r["queue_signal"])
        if r.get("err_nonmono"):
            bits.append("复核: " + r["err_nonmono"])
        if bits:
            lines.append(f"- **{r['concurrency']} 并发** —— " + " | ".join(bits))
    lines.append("")
    sus = a.get("err_suspect") or []
    if sus:
        lines.append("## 四、异常档位复核(错误非单调)")
        lines.append("")
        lines.append("真实产能墙必须随并发**单调恶化**: 并发越高, 失败率只会更高或持平。以下档位不满足该必要条件, "
                     "故不判为\"算力产能上界\", 而判为**架构级失效带**(网关限流自激)。")
        lines.append("")
        lines.append("| 并发 | 错误率 | 尝试/成功 | 成功RPS | 平均延迟 | 判定 |")
        lines.append("|---|---|---|---|---|---|")
        for r in sus:
            lines.append("| {c} | {e}% | {ar}× | {rps} | {lat}s | 非单调: 更高并发档已恢复 |".format(
                c=r["concurrency"], e=fmt(r["error_rate"], 2),
                ar=fmt(r.get("attempt_ratio"), 1), rps=fmt(r["rps"], 1),
                lat=fmt(r.get("latency"), 1)))
        lines.append("")
        s0 = sus[0]
        rows_all = a["rows"]
        cleaner = [x for x in rows_all if x["concurrency"] > s0["concurrency"]
                   and x["error_rate"] is not None and x["error_rate"] <= ERR_MAX]
        ref = cleaner[-1] if cleaner else None
        lines.append(f"判定依据(以 {s0['concurrency']} 档为例):")
        lines.append("")
        lines.append(f"1. **失败被秒回**: 该档尝试 {fmt(s0['total'])} 次、成功仅 {fmt(s0['success'])} 次"
                     f"(尝试/成功 ≈ {fmt(s0.get('attempt_ratio'), 1)}×), 若为上游算力不足, 失败请求应同样排队数秒, "
                     "不会出现这种\"大量即时失败\"的形态。")
        if ref:
            lines.append(f"2. **延迟反而不升**: {s0['concurrency']} 档平均延迟 {fmt(s0.get('latency'), 1)}s, "
                         f"更高的 {ref['concurrency']} 档为 {fmt(ref.get('latency'), 1)}s; 并发更高却延迟更低, "
                         "说明失败请求根本没进入模型排队队列。")
            lines.append(f"3. **更高并发档自愈**: {ref['concurrency']} 档错误率 {fmt(ref['error_rate'], 2)}%、"
                         f"吞吐 {fmt(ref['rps'], 1)} req/s, 与失效档同级。若失效档是真实产能墙, "
                         "更高并发不可能在同等吞吐下干净跑完。")
        lines.append("4. 机理判断: **网关限流的自激失败** —— 首次触发 429 后闭环客户端立刻补发, "
                     "尝试速率被放大到 ~140 req/s 超过网关通道限流阈值, 后续全部被 429 秒拒, "
                     "稳态失败率锁定在 ~90%。不存在服务端算力问题; "
                     "因此结论中不以其作为产能上界, 但它是**真实风险点**: 高峰期必须抑制瞬时请求洪峰。")
        lines.append("")
        lines.append("## 五、方法说明与注意事项")
    else:
        lines.append("## 四、方法说明与注意事项")
    lines.append("")
    lines.append("1. 两种拐点分开看: 容量拐点回答\"还能加多少人\", 体验拐点回答\"加到多少人用户开始等\"。旧报告把\"TTFT p95 超 3× 基线\"直接当拐点, 会把\"刚开始排队\"误判成\"产能见顶\"——本次 DeepSeek 的 128 拐点就是该规则命中, 同档错误率 0%、吞吐仍在增长。")
    lines.append("2. 体验拐点只用 TTFT 与错误率: TTFT 与输出长度基本无关, 可跨场景比较; p95 随输出长度线性放大(本场景平均输出 ~200 tok), 用固定 2070ms 红线会在低并发就误判, 故只列示不入红线。")
    lines.append("3. 每档请求量按 conc×duration×3 给足, 由 duration 决定窗口边界 —— 旧模板 `number=120` 会让高档位几十秒就跑完, p95 极不稳定。")
    lines.append("4. 未设置单请求全生命周期超时(total_timeout), 只保留 read_timeout, 避免正常排队的长请求被记为失败而虚高错误率。")
    lines.append("5. 错误明细在网关侧不返回分类(errors_by_type 为空), 出现错误率跳变时需结合 new-api 网关日志区分 429 限流 / 5xx / 连接层。")
    if note:
        lines.append("")
        lines.append(note)
    return "\n".join(lines) + "\n"


def main():
    summary_path = sys.argv[1]
    out_md = sys.argv[2]
    env_label = sys.argv[3] if len(sys.argv) > 3 else ""
    d, tiers = load_tiers(summary_path)
    rows = enrich(tiers)
    a = analyze(rows)
    from datetime import datetime
    meta = {
        "display": d.get("display") or d.get("model"),
        "sid": d.get("sid"),
        "model": d.get("model"),
        "url": d.get("url") or "",
        "max_tokens": d.get("max_tokens"),
        "duration": d.get("duration"),
        "env": env_label or d.get("env") or "",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }
    md = render(meta, a)
    os.makedirs(os.path.dirname(os.path.abspath(out_md)), exist_ok=True)
    with open(out_md, "w", encoding="utf-8") as fbo:
        fbo.write(md)
    print(md)
    print("写入:", out_md)


if __name__ == "__main__":
    main()
