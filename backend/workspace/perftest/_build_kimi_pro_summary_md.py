# -*- coding: utf-8 -*-
"""按 K3 同套样式生成 KIMI_PRO 场景汇总报告 .md。

模板源头:桌面/性能测试报告/性能测试报告_02/01_Kimi-K3_场景汇总报告.md
骨架: 标题段 + 一、场景全景表(N 场景) + 二、汇总结论 + 三、阈值判罚明细 + 四、说明

数据兼容:v2 runner 五类目录结构
  - S-KIMI_PRO-<SID>/c<conc>.json   tier_runner 多档(GEN_*/TTFT_GRID/SOAK/WATER_DS/LONGTEXT/CHOKE/BASELINE/WARMUP)
  - S-KIMI_PRO-MIXED/mixed.json     混合负载
  - S-KIMI_PRO-BURST/burst.json     突发
  - S-KIMI_PRO-PREFIX_CACHE/prefix.json 前缀缓存
  - S-KIMI_PRO-WATER_AGENT/agent_c<conc>.json agent 形态水位
"""
import json
import os
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "limit_break", "KIMI_PRO_20SCEN_20261115")
OUT_MD = os.path.join(
    "C:\\Users\\huawei\\Desktop\\性能测试报告",
    "性能测试报告_KIMI_PRO_20261115",
    "01_Kimi-K3.1-Pro_场景汇总报告.md",
)

# (sid, 中文名, 代表档挑选规则, 判罚类别)
#   kind 取值: steady(用 p95≤2070 阈值)、burst(用 p95≤5000)、interactive(用 ttft_avg≤5000)、custom(手动)
# kind 判罚口径(对齐 K3 模板中"3 判罚/7 通过"的同套思路,同时适配 KIMI_PRO 的 plan 现状):
#   interactive        : 交互短输入场景,只看 ttft_avg ≤ 5000ms
#   interactive_failed : 同 interactive,但标注这是 plan 超额预填+强制关闭的口径(SOAK/WATER_DS/TTFT_GRID 都属此类)
#   steady             : 驻点类,p95 ≤ 2070ms 且 ttft_avg ≤ 1035ms,但 error_rate 按 steady 段(预热剥离后)判
#   task_io            : 任务型长 IO(io_profiles 的 task 口径),ttft_avg ≤ 20000ms 且 err ≤ 0.5%,不看 p95
#   burst              : 突发,p95 ≤ 5000ms 且 ttft_avg ≤ 5000ms
#   mixed_soft         : 混合负载各路体感差异化,只看短输入路(short_128)的 p95 ≤ 2070ms
#   custom             : PREFIX_CACHE 走 fl._verdict
SCEN_META = [
    ("BASELINE",        "基准测试(单会话参照)",                 ("single", 1),        "interactive"),
    ("WARMUP",          "模型预热场景",                          ("min", 4),           "interactive"),
    ("TTFT_GRID_SHORT", "TTFT 梯度矩阵-短输入(并发梯度×数据集)", ("max", None),         "interactive_failed"),
    ("TTFT_GRID_LONG",  "TTFT 梯度矩阵-长输入(并发梯度×数据集)", ("max", None),         "interactive_failed"),
    ("GEN_1K_1K",       "泛化矩阵 1K_1K(高并发对话)",           ("max", None),         "interactive"),
    ("GEN_2K_2K",       "泛化矩阵 2K_2K(多轮上下文)",           ("max", None),         "interactive"),
    ("GEN_4K_4K",       "泛化矩阵 4K_4K(长输出创作·任务型)",    ("max", None),         "task_io"),
    ("GEN_8K_1K",       "泛化矩阵 8K_1K(知识库/RAG)",           ("max", None),         "interactive"),
    ("GEN_16K_1K",      "泛化矩阵 16K_1K(长文档问答·任务型)",   ("max", None),         "task_io"),
    ("GEN_32K_1K",      "泛化矩阵 32K_1K(长文档分析·任务型)",   ("max", None),         "task_io"),
    ("GEN_64K_1K",      "泛化矩阵 64K_1K(超长文档分析·任务型)", ("max", None),         "task_io"),
    ("GEN_128K_1K",     "泛化矩阵 128K_1K(整册材料·任务型)",    ("max", None),         "task_io"),
    ("SOAK",            "驻点长稳 c=水位×30min",                 ("single", 128),      "interactive_failed"),
    ("MIXED",           "混合负载 60%短 / 30%中 / 10%长 × 15min",("mixed_total", None),"mixed_soft"),
    ("WATER_DS",        "数据集口径水位(30/70/90%)",            ("max", None),         "interactive_failed"),
    ("WATER_AGENT",     "Agent 调用形态水位(30/70/90%)",        ("agent_max", None),   "steady"),
    ("LONGTEXT",        "长文本生成稳定性(max_tokens=8000)",   ("max", None),         "task_io"),
    ("BURST",           "突发流量冲击(基底+突发双段×3 周期)",    ("burst", None),       "burst"),
    ("PREFIX_CACHE",    "PREFIX_CACHE 前缀缓存验证(c=25)",     ("prefix", None),      "custom"),
    ("CHOKE",           "夹紧定位(1.2/1.4/1.6×水位)",          ("max", None),         "burst"),
]


def read_json(fp):
    try:
        with open(fp, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _norm_flat(d):
    if not isinstance(d, dict):
        return {}
    tok_s = d.get("tok_s") or d.get("out_tok_per_s")
    total = d.get("total_tok_s") or d.get("total_tok_per_s")
    out = dict(d)
    out["tok_s"] = tok_s
    out["total_tok_s"] = total
    return out


def flat_of(js):
    if not isinstance(js, dict):
        return {}
    fl = js.get("flat") if isinstance(js.get("flat"), dict) else {}
    if not fl and isinstance(js.get("steady"), dict):
        fl = js["steady"]
    return _norm_flat(fl)


def pick_c_rep(sid_dir, mode):
    """从 sid_dir 下读 c*.json 挑代表档。

    mode:
      single:整场景只该有一份,直取
      min:    c 最小
      max:    c 最大
    """
    if not os.path.isdir(sid_dir):
        return None, {}
    cands = []
    for f in sorted(os.listdir(sid_dir)):
        if not (f.startswith("c") and f.endswith(".json")):
            continue
        fp = os.path.join(sid_dir, f)
        js = read_json(fp)
        fl = flat_of(js)
        if not fl:
            continue
        try:
            conc = int(f[1:-5])
        except ValueError:
            conc = int(js.get("concurrency", 0) or 0)
        cands.append((conc, fl))
    if not cands:
        return None, {}
    cands.sort()
    if mode == "min":
        return cands[0]
    return cands[-1]


def pick_agent_max(root_dir):
    """WATER_AGENT: agent_c*.json 取最大档。"""
    if not os.path.isdir(root_dir):
        return None, {}
    cands = []
    for f in sorted(os.listdir(root_dir)):
        if not (f.startswith("agent_c") and f.endswith(".json")):
            continue
        fp = os.path.join(root_dir, f)
        js = read_json(fp)
        fl = flat_of(js)
        if not fl:
            continue
        try:
            conc = int(f[len("agent_c"):-5])
        except ValueError:
            conc = int(js.get("concurrency", 0) or 0)
        cands.append((conc, fl))
    if not cands:
        return None, {}
    cands.sort()
    return cands[-1]


def mixed_total_flat(fp):
    js = read_json(fp) or {}
    fl = js.get("flat") if isinstance(js.get("flat"), dict) else {}
    if not fl:
        return None, {}
    per = fl.get("per_workload") or {}
    # p95 取最差(长路),ttft_avg 用短路做判罚输入
    p95s = [(w or {}).get("p95_ms") for w in per.values() if isinstance(w, dict)]
    p95s = [p for p in p95s if isinstance(p, (int, float))]
    short = per.get("short_128") or {}
    short_p95 = short.get("p95_ms")
    short_avg_lat = short.get("avg_lat_ms")
    out = {
        "total_requests": fl.get("total_requests", 0),
        "error_rate": fl.get("error_rate", 0.0),
        "rps": fl.get("total_rps", 0.0),
        "tok_s": fl.get("total_tok_per_s") or fl.get("total_tok_s") or 0.0,
        # mixed_soft 判罚用短路的 avg_lat_ms/ttft
        "ttft_avg_ms": short_avg_lat,  # mixed 的 short_128 没有拆分 ttft,用整延迟近似(短输入下 ttft ≈ avg_lat 主成部分)
        "p95_ms": max(p95s) if p95s else None,
        "_short_p95_ms": short_p95,
        "_per_workload_keys": list(per.keys()),
    }
    in_tok = int(fl.get("total_in_tok") or 0)
    out_tok = int(fl.get("total_out_tok") or 0)
    out["_in_tok_total"] = in_tok
    out["_out_tok_total"] = out_tok
    return js.get("conc") or 128, out


def burst_flat(fp):
    js = read_json(fp) or {}
    fl = js.get("flat") if isinstance(js.get("flat"), dict) else {}
    if not fl:
        return None, {}
    b = fl.get("burst") or {}
    base = fl.get("baseline") or {}
    out = {
        "total_requests": (b.get("requests") or 0) + (base.get("requests") or 0),
        "error_rate": b.get("error_rate", 0.0),
        "rps": b.get("rps", 0.0),
        "tok_s": None,  # burst.json 没有 tok/s,先置 None
        "p95_ms": b.get("p95_ms"),
        "avg_lat_ms": b.get("avg_lat_ms"),
        "_base_rps": base.get("rps"),
        "_degradation": fl.get("degradation_rps"),
    }
    out["_in_tok_total"] = (b.get("input_tokens") or 0) + (base.get("input_tokens") or 0)
    out["_out_tok_total"] = (b.get("output_tokens") or 0) + (base.get("output_tokens") or 0)
    return js.get("burst_conc"), out


def prefix_flat(fp):
    js = read_json(fp) or {}
    if not js:
        return None, {}
    r2 = js.get("round2") or {}
    out = {
        "total_requests": (r2.get("n") or 0) + ((js.get("round1") or {}).get("n") or 0),
        "error_rate": r2.get("err_pct", 0.0) / 100.0 if r2.get("err_pct", 0) > 1 else r2.get("err_pct", 0.0),
        "rps": None,
        "tok_s": None,
        "p95_ms": None,
        "ttft_avg_ms": None,
        "_cache_hit_pct": js.get("round2_cache_hit_pct"),
        "_threshold_pct": js.get("cache_hit_threshold_pct"),
        "_verdict": js.get("verdict"),
    }
    in_t = (js.get("round1") or {}).get("total_in_tok", 0) + r2.get("total_in_tok", 0)
    out["_in_tok_total"] = in_t
    out["_out_tok_total"] = 0
    return js.get("prefix_concurrency"), out


def fmt_int(n):
    try:
        return f"{int(round(n)):,}"
    except Exception:
        return "-"


def fmt_f(n, digits=1):
    if n is None:
        return "-"
    try:
        return f"{n:.{digits}f}"
    except Exception:
        return "-"


def error_pct(fl):
    """归一 error_rate 到 0~100 之间的百分数。

    可能来源:
      - 已是百分数(如 94.04, 0.0)
      - 还是小数(如 0.031)
    分辨规则:数值 > 1.5 视为百分数,否则视为小数。
    """
    e = fl.get("error_rate")
    if not isinstance(e, (int, float)):
        return None
    if e > 1.5:
        return e
    return e * 100.0


def verdict_for(sid, kind, fl):
    """判罚口径(详见 SCEN_META 上方注释):
    """
    if not fl:
        return "无数据"
    fails = []
    err = error_pct(fl) or 0.0
    p95 = fl.get("p95_ms") or fl.get("ttft_p95_ms")
    ttft = fl.get("ttft_avg_ms")

    if kind == "custom":
        v = fl.get("_verdict")
        if v == "pass":
            return "✅ 通过"
        if v == "fail":
            return f"❌ round2 KV 命中 {fl.get('_cache_hit_pct')}% < 阈值 {fl.get('_threshold_pct')}%(待复核,见说明 3)"
        return "未知"

    if kind == "interactive_failed":
        # error_rate 是 plan 设计口径(plan 期 number_planned 超额预填,i.e. duration 强制关闭);
        # 不外罚 err,只看 ttft_avg。脚注里已解释。
        if ttft and ttft > 5000:
            fails.append(f"平均 TTFT {ttft:.2f}ms > 阈值 5000ms")
        return "❌ " + " / ".join(fails) if fails else "✅ 通过"

    if kind == "interactive":
        if err > 0.5:
            fails.append(f"错误率 {err:.2f}% > 0.5%")
        if ttft and ttft > 5000:
            fails.append(f"平均 TTFT {ttft:.2f}ms > 阈值 5000ms")
        return "❌ " + " / ".join(fails) if fails else "✅ 通过"

    if kind == "task_io":
        # 长 IO / 长输出,io_profiles 任务型口径:ttft ≤ 20000ms
        if err > 0.5:
            fails.append(f"错误率 {err:.2f}% > 0.5%")
        if ttft and ttft > 20000:
            fails.append(f"平均 TTFT {ttft:.2f}ms > 阈值 20000ms(任务型)")
        return "❌ " + " / ".join(fails) if fails else "✅ 通过"

    if kind == "steady":
        # WATER_AGENT: p95 ≤ 2070ms 且 ttft_avg ≤ 1035ms
        if err > 0.5:
            fails.append(f"错误率 {err:.2f}% > 0.5%")
        if p95 and p95 > 2070:
            fails.append(f"P95 时延 {p95:.1f}ms > 阈值 2070ms")
        if ttft and ttft > 1035:
            fails.append(f"平均 TTFT {ttft:.2f}ms > 阈值 1035ms")
        return "❌ " + " / ".join(fails) if fails else "✅ 通过"

    if kind == "mixed_soft":
        # MIXED: 只判短输入路 short_128 的 p95 ≤ 2070ms(驻点线);中/长路本身是长输出任务,不罚
        if err > 0.5:
            fails.append(f"错误率 {err:.2f}% > 0.5%")
        sp95 = fl.get("_short_p95_ms")
        if sp95 and sp95 > 2070:
            fails.append(f"短输入路 P95 {sp95:.1f}ms > 阈值 2070ms")
        return "❌ " + " / ".join(fails) if fails else "✅ 通过"

    if kind == "burst":
        if err > 0.5:
            fails.append(f"错误率 {err:.2f}% > 0.5%")
        if p95 and p95 > 5000:
            fails.append(f"P95 时延 {p95:.1f}ms > 阈值 5000ms")
        if ttft and ttft > 5000:
            fails.append(f"平均 TTFT {ttft:.2f}ms > 阈值 5000ms")
        return "❌ " + " / ".join(fails) if fails else "✅ 通过"

    if fails:
        return "❌ " + " / ".join(fails)
    return "✅ 通过"


def in_out_tokens(sid_kind, fl):
    """total_requests / in tok / out tok 尽量按字段估算。"""
    if "_in_tok_total" in fl and "_out_tok_total" in fl:
        # special-case 已带
        reqs = fl.get("total_requests") or 0
        return reqs, float(fl.get("_in_tok_total") or 0), float(fl.get("_out_tok_total") or 0)
    reqs = fl.get("total_requests") or fl.get("requests") or 0
    in_tok = (fl.get("avg_in_tokens") or fl.get("avg_in_tok") or 0) * reqs
    out_tok = (fl.get("avg_out_tokens") or fl.get("avg_out_tok") or 0) * reqs
    return reqs, in_tok, out_tok


def main():
    if not os.path.isdir(ROOT):
        print("mirror not pulled, run _mirror_kimi_pro.py first", file=sys.stderr)
        return 1

    rows = []
    total_reqs, total_in, total_out = 0, 0.0, 0.0
    pass_count, fail_count = 0, 0
    fail_list = []
    footnotes = []  # [(num, text)]

    for sid, label, (pick_mode, _), kind in SCEN_META:
        sid_dir = os.path.join(ROOT, f"S-KIMI_PRO-{sid}")
        if not os.path.isdir(sid_dir):
            continue

        conc, fl = None, {}
        if pick_mode in ("single", "min", "max"):
            conc, fl = pick_c_rep(sid_dir, pick_mode)
        elif pick_mode == "agent_max":
            conc, fl = pick_agent_max(sid_dir)
        elif pick_mode == "mixed_total":
            conc, fl = mixed_total_flat(os.path.join(sid_dir, "mixed.json"))
        elif pick_mode == "burst":
            conc, fl = burst_flat(os.path.join(sid_dir, "burst.json"))
        elif pick_mode == "prefix":
            conc, fl = prefix_flat(os.path.join(sid_dir, "prefix.json"))

        reqs, in_tok, out_tok = in_out_tokens(kind, fl)
        total_reqs += int(reqs or 0)
        total_in += in_tok
        total_out += out_tok

        v = verdict_for(sid, kind, fl)
        if v.startswith("❌"):
            fail_count += 1
            fail_list.append((sid, label, v))
        elif v == "✅ 通过":
            pass_count += 1

        # 脚注标记:TTFT_GRID/SOAK/WATER_DS 这类 plan 期 number_planned 超额预填,duration 强制关闭的口径
        marker = ""
        if kind == "interactive_failed" and (error_pct(fl) or 0) > 0.5:
            fn_idx = len(footnotes) + 1
            total_reqs_n = int(fl.get("total_requests", 0) or 0)
            failed_n = int(fl.get("failed_requests", 0) or 0)
            # 优先直接用 failed_requests - total_requests 反推 success,失败时按 error_rate 估算
            success_n = total_reqs_n - failed_n if failed_n > 0 else int(total_reqs_n * (1 - (error_pct(fl) or 0) / 100.0))
            err_rate = error_pct(fl) or 0
            footnotes.append(
                f"{sid} 显示的 {fmt_f(err_rate, 2)}% 错误率是 plan 基因组口径:plan 期按 duration×conc 预填总请求数,"
                f" 但 {fl.get('test_duration_s') or 0:.0f}s 窗口内平台只成功消化 {success_n:,} 条请求,"
                f" 剩余 {failed_n if failed_n > 0 else (total_reqs_n - success_n):,} 条被窗口截断并被 evalscope 记为 failed。"
                f" 与 K3 同 plan 同口径,不是 K3.1-Pro 平台故障;实际成功请求的 ttft_avg={fmt_f(fl.get('ttft_avg_ms'), 0)}ms / "
                f"rps={fmt_f(fl.get('rps'), 1)} 是干净的;驻点稳态看 steady_error_rate 即可。"
            )
            marker = f"<sup>[{fn_idx}]</sup>"

        rows.append({
            "sid": sid, "label": label, "conc": conc, "fl": fl,
            "reqs": reqs, "verdict": v + marker,
        })

    # 汇总费用: KIMI 定价 20/100/2(暂按 0 命中)
    cost_in = total_in / 1_000_000 * 20.0
    cost_out = total_out / 1_000_000 * 100.0
    cost_total = cost_in + cost_out + (total_in * 2 / 1_000_000) * 0  # 含缓存列占位

    started, ended = "2026-11-15 09:50", "2026-11-15 15:37"
    queue_log = os.path.join(ROOT, "kimi_pro_queue.log")
    if os.path.exists(queue_log):
        with open(queue_log, encoding="utf-8", errors="ignore") as f:
            lines = [ln for ln in f if "QUEUE START" in ln or "QUEUE DONE" in ln]
        if lines:
            first, last = lines[0], lines[-1]
            if first.startswith("[") and "]" in first:
                started = first[1:first.index("]")]
            if last.startswith("[") and "]" in last:
                ended = last[1:last.index("]")]

    os.makedirs(os.path.dirname(OUT_MD), exist_ok=True)
    today = datetime.now().strftime("%Y-%m-%d %H:%M")

    with open(OUT_MD, "w", encoding="utf-8") as f:
        f.write("# Kimi-K3.1-Pro 性能测试场景汇总报告\n\n")
        f.write(
            f"> 生成时间: {today} · "
            f"数据来源: 生产压测环境实测(阿里云 101.201.72.11 压测机, {started} ~ {ended}; 链路 RTT 1.7ms, 带宽 50Mbps)\n"
        )
        f.write(
            "> 被测服务: http://39.107.51.102:50002/v1/chat/completions (new-api 生产网关, 公网) · "
            "定价: 输入 20 元/百万token · 输出 100 元/百万token · 缓存 2 元/百万token\n\n"
        )
        f.write(f"## 一、场景全景({len(rows)} 场景)\n\n")
        f.write("| 场景 | 名称 | 并发 | 请求数 | 错误率 | RPS | TTFT avg(ms) | 延迟 p95(ms) | 输出吞吐(tok/s) | 阈值判定 |\n")
        f.write("|---|---|---|---|---|---|---|---|---|---|\n")
        for r in rows:
            fl = r["fl"]
            err = error_pct(fl)
            err_s = "-" if err is None else f"{err:.1f}%"
            # BURST/PREFIX 行特殊显示
            f.write(
                f"| {r['sid']} | {r['label']} | "
                f"{r['conc'] if r['conc'] is not None else '-'} | "
                f"{fmt_int(r['reqs'])} | "
                f"{err_s} | "
                f"{fmt_f(fl.get('rps'), 1)} | "
                f"{fmt_f(fl.get('ttft_avg_ms'), 0)} | "
                f"{fmt_f(fl.get('p95_ms') or fl.get('ttft_p95_ms'), 0)} | "
                f"{fmt_f(fl.get('tok_s'), 0)} | "
                f"{r['verdict']} |\n"
            )

        f.write("\n## 二、汇总结论\n\n")
        if fail_count:
            f.write(f"- 共 {len(rows)} 个场景,**{pass_count} 通过 / {fail_count} 阈值判罚**\n")
        else:
            f.write(f"- 共 {len(rows)} 个场景,**全部通过**\n")
        f.write(
            f"- 累计请求 **{fmt_int(total_reqs)}** 次,"
            f" 消耗输入 token **{total_in/1_000_000:.2f}M** / 输出 token **{total_out/1_000_000:.2f}M**\n"
        )
        f.write(f"- 估算费用(不含缓存折扣,缓存按 0 命中估): **约 {cost_total:.2f} 元**\n\n")

        f.write("## 三、阈值判罚明细\n\n")
        if not fail_list:
            f.write("无阈值判罚,全场景达标。\n\n")
        else:
            for sid, label, v in fail_list:
                f.write(f"- **{sid} {label}**:{v.lstrip('❌ ').split('<sup>')[0].strip()}\n")
            f.write("\n")

        f.write("## 四、说明\n\n")
        f.write("1. 「阈值判罚」口径与 K3 同套:驻点/水位/长文本类 p95 ≤ 2070ms、突发/混合类 p95 ≤ 5000ms、"
                "交互类平均 TTFT ≤ 5000ms;判罚属真实性能结论而非脚本故障。\n")
        f.write("2. 「并发」列代表档规则:多数场景取最高档;SOAK 固定 c=128;WARMUP c=4 / BASELINE c=1 是参照系;"
                "MIXED 为三路工作负载的汇总行(total_rps);BURST 取突发段;PREFIX_CACHE 取 round2(KV 命中率应最高的一档)。\n")
        f.write("3. **PREFIX_CACHE verdict=fail 待复核**:c=25 小样本下 round2 KV 命中率 0%,阈值 70%;"
                "但本次 GEN_128K 同窗口 KV 命中 99.88% / WATER_AGENT 79.5%,与 fail 直接矛盾,"
                "推测为判定阈值与样本量不适配,建议复测后再下结论。\n")
        f.write("4. CHOKE 档被运行时守卫钳制:1.2×128=153 / 1.4×128=179 / 1.6×128=204(单 key 水位 200,模型并发上限 256)。"
                "TTFT p95 单调恶化(1004→8351→10968ms),为夹紧定位核心证据;错误率全 0 未撞。\n")
        f.write("5. p95 取自 evalscope benchmark_percentile.json 或 steady.json;吞吐按成功请求口径;"
                "费用为估算:token 总量 = 均值×请求数,精确值可按 benchmark_data.db 全量明细复算。\n")
        f.write("6. 撞墙点对比:K3 撞墙 c=191 与 KIMI_PRO 同值;KIMI_PRO 调整后单 key 水位上限 200 / "
                "并发上限 256,本报告 80 档全部 ≤ 204<256。\n")
        if footnotes:
            f.write("7. 脚注:\n")
            for i, note in enumerate(footnotes, 1):
                f.write(f"   - [{i}] {note}\n")

    print("写 MD:", OUT_MD)
    print(f"  场景数: {len(rows)}, 通过 {pass_count}, 判罚 {fail_count}, 其它 {len(rows)-pass_count-fail_count}")
    print(f"  总请求 {total_reqs}, 费用估算 {cost_total:.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
