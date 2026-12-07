# -*- coding: utf-8 -*-
"""LIMIT_BREAK 产能判定器 — 双形态 C* + 五上界

输入:
  results_limit_break/<SID>/{c<conc>.json | agent_c<conc>.json}
  （数据集档用 c*.json；Agent 档用 agent_c*.json；多 key 合并档仍读 c*.json）

输出:
  每档判 SLO / 五上界，给出：
    C*_model（并发请求）或 C*_agent（并发会话）
    goodput_at_C_star / C_max_safe / knee / operating_water
    五上界（吞吐平台 / SLO / 资源 / 网关 / 稳定性）及证据

口径:
  - 场景 SLO 只从 slo_profiles.py 取，不在本文件写死。
  - SLO 要求 p99 时必须实采 p99；不得退回均值伪装通过。
  - 缺 Grafana 资源指标时不臆造資源墙，只记 unknown。
  - Agent 缺任务成功率时 C*_agent 记 unknown，不用请求级成功率冒充任务成功率。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from slo_profiles import get_slo  # noqa: E402


def _pick(d: dict, *keys):
    for k in keys:
        v = d.get(k)
        if v is not None:
            return v
    return None


def _num(v):
    return v if isinstance(v, (int, float)) else None


def _conc_from_path(path: Path) -> int | None:
    stem = path.stem
    if stem.startswith("agent_c"):
        stem = stem[len("agent_c"):]
    elif stem.startswith("c"):
        stem = stem[1:]
    else:
        return None
    if "." in stem:                      # c128.k0.json 分片文件
        stem = stem.split(".")[0]
    try:
        return int(stem)
    except ValueError:
        return None


def load_tiers(results_dir: Path, kind: str, measure_s: int = 1800,
               min_success: int = 3000) -> list[dict]:
    patterns = ["agent_c*.json"] if kind == "WATER_AGENT" else ["c*.json"]
    files: dict[int, Path] = {}
    for pat in patterns:
        for fp in results_dir.glob(pat):
            if ".k" in fp.stem:          # 多 key 分片中间件，不是合并档
                continue
            conc = _conc_from_path(fp)
            if conc is not None:
                files[conc] = fp
    rows = []
    for conc in sorted(files):
        js = json.loads(files[conc].read_text(encoding="utf-8"))
        flat = js.get("flat") or {}
        steady = js.get("steady") or {}
        use = steady
        if (not isinstance(use, dict) or use.get("insufficient_window")
                or not (use.get("requests") or use.get("sessions_completed"))):
            warnings = ["完整有效窗，不得回落全窗代替稳态"]
        else:
            warnings = []

        def m(*keys):
            # 同一个指标只能来自同一个窗口；steady 缺字段时不得悄悄借用全窗数据。
            return _pick(use, *keys)

        grafana_data = (flat.get("grafana") or js.get("grafana") or {})
        grafana = grafana_data.get("summary") or {}
        out_tok_s = _num(m("out_tok_per_s", "tok_s"))
        total_tok_s = _num(m("total_tok_s", "total_tok_per_s"))
        cached = _num(m("cached_tok_total"))
        in_tok = _num(m("in_tok_total"))
        cache_pct = _num(m("kv_cache_hit_pct", "cache_hit_pct"))
        if cache_pct is None and cached is not None and in_tok:
            cache_pct = round(cached * 100.0 / in_tok, 2)
        sessions_done = _num(m("sessions_completed"))
        sessions_ok = _num(m("sessions_success"))
        window_s = _num(m("window_s", "elapsed_s"))
        err_rate = _num(m("error_rate"))
        task_success = _num(m("task_success_pct"))
        if task_success is None and sessions_done:
            task_success = round((sessions_ok or 0) * 100.0 / sessions_done, 2)
        if task_success is None and kind != "WATER_AGENT" and err_rate is not None:
            task_success = round(100.0 - err_rate, 2)
        goodput_output_tok_s = _num(m("goodput_output_tok_s"))
        goodput_tasks = _num(m("goodput_tasks"))
        goodput_tasks_per_min = (round(goodput_tasks * 60.0 / window_s, 2)
                                 if goodput_tasks is not None and window_s else None)
        metric_window = "steady" if use is steady else "flat"
        valid_window = bool(
            (steady.get("window_s") or 0) >= measure_s - 5
            and not steady.get("insufficient_window")
            and (steady.get("success") or 0) >= min_success)
        sample_note = (
            flat.get("sample_flag") if valid_window else "; ".join(warnings + [
                f"必须有 ≥{measure_s}s 有效窗及 ≥{min_success} 个窗口内成功请求才能作正式选点"]))
        tool_evidence = m("tool_slo_evidence") if kind == "WATER_AGENT" else None
        simulated_tool = bool(m("simulated_tool_context")) if kind == "WATER_AGENT" else False

        rows.append({
            "concurrency": conc,
            "error_rate": err_rate,
            "rps": _num(m("rps")),
            "out_tok_per_s": out_tok_s,
            "total_tok_per_s": total_tok_s,
            "goodput": (goodput_tasks_per_min if kind == "WATER_AGENT"
                        else goodput_output_tok_s),
            "goodput_metric": ("slo_successful_tasks_per_min" if kind == "WATER_AGENT"
                               else "slo_goodput_output_tok_per_s"),
            "raw_output_tok_per_s": out_tok_s,
            "window_s": window_s, "success_requests": _num(m("success")),
            "valid_window": valid_window, "metric_valid": valid_window,
            "ttft_p99_ms": _num(m("ttft_p99_ms")),
            "ttft_p95_ms": _num(m("ttft_p95_ms")),
            "tpot_p99_ms": _num(m("tpot_p99_ms")),
            "tpot_avg_ms": _num(m("tpot_avg_ms")),
            "e2e_p95_ms": _num(m("task_e2e_p95_ms", "e2e_p95_ms", "p95_ms", "lat_p95_ms")),
            "e2e_p99_ms": _num(m("e2e_p99_ms", "p99_ms", "lat_p99_ms")),
            "task_success_pct": task_success,
            "tool_p95_ms": _num(m("tool_p95_ms")),
            "cache_hit_pct": cache_pct,
            "cached_tok_total": cached,
            "in_tok_total": in_tok,
            "sessions_completed": sessions_done,
            "sessions_success": sessions_ok,
            "sessions_partial": _num(m("sessions_partial")),
            "turns_per_session": _num(m("turns_per_session_avg")),
            "model_calls_per_session": _num(m("model_calls_per_session_avg")),
            "grafana": {
                "cache_hit": _num(grafana.get("cache_hit")),
                "kv_usage": _num(grafana.get("kv_usage")),
                "kv_pool": _num(grafana.get("kv_pool")),
                "queue_reqs": _num(grafana.get("queue_reqs")),
                "run_reqs": _num(grafana.get("run_reqs")),
                "gpu": grafana_data.get("gpu") or {},
                "query_errors": grafana_data.get("query_errors") or [],
            },
            "cache_usage_observed": m("cache_usage_observed"),
            "simulated_tool_context": simulated_tool, "tool_slo_evidence": tool_evidence,
            "errors_by_type": m("errors_by_type") or {}, "sample_flag": sample_note,
            "metric_window": metric_window,
            "multi_key": js.get("multi_key"),
            "source": str(files[conc]),
        })
    return rows


def _slo_state(row: dict, slo: dict) -> tuple[str, list[str], list[str]]:
    """正式 ok / fail / unknown；缺指标或前置条件不得按通过处理。"""
    reasons, warnings = [], []
    if not row.get("valid_window"):
        warnings.append(row.get("sample_flag") or "有效窗或样本量不足")
    for metric, slo_key in (("error_rate", "error_rate_pct"),
                            ("ttft_p99_ms", "ttft_p99_ms"),
                            ("tpot_p99_ms", "tpot_p99_ms"),
                            ("e2e_p95_ms", "e2e_p95_ms")):
        value, limit = row.get(metric), slo.get(slo_key)
        if limit is None:
            continue
        if value is None:
            warnings.append(f"{metric} missing")
        elif value > limit:
            reasons.append(f"{metric} {value} > {limit}")
    if row["goodput"] is None:
        warnings.append("请求/任务级 SLO goodput missing")
    if slo.get("form") == "agent":
        if row["task_success_pct"] is None:
            warnings.append("task_success missing")
        elif row["task_success_pct"] < slo["task_success_pct"]:
            reasons.append(f"task_success {row['task_success_pct']}% < {slo['task_success_pct']}%")
        tool_limit = slo.get("tool_p95_ms")
        if tool_limit is not None and row["tool_p95_ms"] is not None:
            if row["tool_p95_ms"] > tool_limit:
                reasons.append(f"tool_p95 {row['tool_p95_ms']}ms > {tool_limit}ms")
        if row.get("simulated_tool_context"):
            warnings.append("真实工具执行时延/失败/超时未测；只给模型侧观测，完整 Agent SLO 不可判定")
    cache_target = slo.get("cache_hit_min_pct")
    if cache_target is not None:
        if row.get("cache_hit_pct") is None or not row.get("cache_usage_observed"):
            warnings.append("usage/cache 证据不完整，无法验收 warm 缓存前提")
        elif row["cache_hit_pct"] < cache_target:
            warnings.append(f"cache_hit {row['cache_hit_pct']}% < 前提 {cache_target}%")
    # SLO 超限是明确失败；但缺数据、缺工具证据绝不能伪装成 ok。
    if reasons:
        return "fail", reasons, warnings
    if warnings:
        return "unknown", reasons, warnings
    return "ok", reasons, warnings


def _first(rows, pred):
    for r in rows:
        if pred(r):
            return r["concurrency"]
    return None


def judge(rows: list[dict], slo: dict, total_cap=None, per_key=None, keys=None,
          cache_state=None) -> dict:
    for r in rows:
        state, reasons, warnings = _slo_state(r, slo)
        r["slo_state"], r["slo_reasons"], r["slo_warnings"] = state, reasons, warnings

    peak = max((r["goodput"] or 0) for r in rows) if rows else 0
    plateau = None
    if peak:
        # 从峰值向两侧扩展，找 goodput >= 0.85*peak 的连续平台
        i_peak = max(range(len(rows)), key=lambda i: rows[i]["goodput"] or 0)
        lo = hi = i_peak
        while lo > 0 and (rows[lo - 1]["goodput"] or 0) >= 0.85 * peak:
            lo -= 1
        while hi + 1 < len(rows) and (rows[hi + 1]["goodput"] or 0) >= 0.85 * peak:
            hi += 1
        plateau = rows[lo]["concurrency"]

    slo_fail = [r for r in rows if r["slo_state"] == "fail"]
    false_wall = []
    for r in slo_fail:
        higher_ok = [h for h in rows
                     if h["concurrency"] > r["concurrency"] and h["slo_state"] == "ok"
                     and (h["goodput"] or 0) >= 0.9 * peak]
        if higher_ok:
            false_wall.append(r["concurrency"])
    real_fail = [r for r in slo_fail if r["concurrency"] not in false_wall]
    slo_wall = min((r["concurrency"] for r in real_fail), default=None)

    resource_wall, resource_evidence = None, None
    resource_observations = []
    for r in rows:
        graf = r.get("grafana") or {}
        gpu = graf.get("gpu") or {}
        summary = gpu.get("summary") or {}
        evidence = {"concurrency": r["concurrency"],
                    "scope": gpu.get("scope", "unknown"),
                    "query_errors": graf.get("query_errors") or []}
        if gpu.get("error"):
            evidence["gpu_error"] = gpu["error"]
        for key in ("gpu_power_w", "gpu_power_limit_w", "gpu_power_brake"):
            evidence[key] = summary.get(key)
        kv = graf.get("kv_usage")
        if kv is not None and 0 <= kv <= 1:
            kv = kv * 100.0
        evidence["kv_usage_pct"] = kv
        evidence["power_brake_max"] = max(
            (v["max"] for v in (summary.get("gpu_power_brake") or [])
             if isinstance(v.get("max"), (int, float))), default=None)
        evidence["power_draw_average_w"] = max(
            (v["avg"] for v in (summary.get("gpu_power_w") or [])
             if isinstance(v.get("avg"), (int, float))), default=None)
        evidence["power_limit_min_w"] = min(
            (v["avg"] for v in (summary.get("gpu_power_limit_w") or [])
             if isinstance(v.get("avg"), (int, float))), default=None)
        avg_power, limit = evidence["power_draw_average_w"], evidence["power_limit_min_w"]
        evidence["power_at_least_95pct"] = bool(
            avg_power is not None and limit and avg_power >= 0.95 * limit)
        power_brake = bool(evidence["power_brake_max"] and evidence["power_brake_max"] > 0)
        evidence["power_brake_observed"] = power_brake
        resource_observations.append(evidence)
        reasons = []
        if kv is not None and kv >= 95.0:
            reasons.append("kv_usage>=95%")
        if evidence["power_at_least_95pct"] and power_brake:
            reasons.append("同机 GPU 平均功耗>=95%额定且 hardware power brake 生效")
        # 单纯 GPU util=100% 或接近额定功耗都不是模型资源极限的凭据。
        if reasons:
            resource_wall = r["concurrency"]
            resource_evidence = {"reasons": reasons, **evidence}
            break

    gateway_wall, gateway_evidence = None, None
    cap = total_cap
    if per_key is not None and keys is not None:
        cap = min(cap, per_key * keys) if cap is not None else per_key * keys
    for r in rows:
        errors = r.get("errors_by_type") or {}
        e429 = (errors.get("http_429") or errors.get("http429") or errors.get("http4xx")
                or errors.get("quota_exceeded") or errors.get("rate_limit"))
        if cap is not None and r["concurrency"] > cap:
            gateway_wall = r["concurrency"]
            gateway_evidence = f"concurrency > cap {cap}"
            break
        if e429:
            gateway_wall = r["concurrency"]
            gateway_evidence = f"http4xx={e429}"
            break

    stability_wall, stability_evidence = None, None
    # 只有连续两档 error 单调恶化且末档超 SLO 时才判；不凭单档抖动判墙
    if len(rows) >= 2:
        a, b = rows[-2], rows[-1]
        if (a["error_rate"] is not None and b["error_rate"] is not None
                and b["error_rate"] > a["error_rate"]
                and b["error_rate"] > slo.get("error_rate_pct", 100)):
            stability_wall = b["concurrency"]
            stability_evidence = f"error {a['error_rate']}%→{b['error_rate']}%"

    walls = [x for x in (slo_wall, resource_wall, gateway_wall, stability_wall) if x is not None]
    upper = min(walls) if walls else None

    ok_rows = [r for r in rows if r["slo_state"] == "ok" and r["goodput"] is not None]
    unknown = [r for r in rows if r["slo_state"] == "unknown"]
    if ok_rows:
        c_star_row = max(ok_rows, key=lambda r: (r["goodput"], r["concurrency"]))
        c_star = c_star_row["concurrency"]
        goodput_at = c_star_row["goodput"]
        goodput_metric = c_star_row.get("goodput_metric") or (
            "slo_successful_tasks_per_min" if slo.get("form") == "agent"
            else "slo_goodput_output_tok_per_s")
        c_max_safe = max(r["concurrency"] for r in ok_rows)
    else:
        c_star = goodput_at = goodput_metric = c_max_safe = None

    baseline = min((r["ttft_p99_ms"] for r in rows if r["ttft_p99_ms"] is not None), default=None)
    knee = _first(rows, lambda r: (slo.get("ttft_p99_ms") is not None
                                   and r["ttft_p99_ms"] is not None
                                   and r["ttft_p99_ms"] > 3 * baseline)) if baseline else None
    if knee is None and slo_wall is not None:
        knee = slo_wall
    operating = round(min(c_star, knee) * 0.75, 1) if c_star and knee else None

    warnings = sorted({w for r in rows for w in r["slo_warnings"]})
    return {
        "form": slo["form"],
        "slo": slo,
        "cache_state": cache_state or slo.get("cache_state"),
        "capacity_unit": slo.get("capacity_unit"),
        "tiers": rows,
        "bounds": {
            "throughput_plateau": {"tier": plateau, "peak_goodput": peak},
            "slo_wall": {"tier": slo_wall,
                         "evidence": [r["slo_reasons"] for r in real_fail]},
            "resource_wall": {"tier": resource_wall, "evidence": resource_evidence,
                              "observations": resource_observations},
            "hardware_observation_scope": "matched_SGLang_hosts_all_GPU_processes; not per-model exclusive allocation",
            "gateway_wall": {"tier": gateway_wall, "evidence": gateway_evidence,
                             "cap": cap},
            "stability_wall": {"tier": stability_wall, "evidence": stability_evidence},
            "capacity_upper": upper,
        },
        "C_star": c_star,
        "C_star_unit": slo.get("capacity_unit"),
        "C_max_safe": c_max_safe,
        "goodput_at_C_star": goodput_at,
        "goodput_metric": goodput_metric,
        "knee": knee,
        "operating_water": operating,
        "false_wall_tiers": false_wall,
        "unknown_tiers": [r["concurrency"] for r in unknown],
        "warnings": warnings,
    }


def _fmt(v, dp=1):
    if v is None:
        return "NA"
    if isinstance(v, float):
        return f"{v:.{dp}f}"
    return str(v)


def print_table(res: dict):
    print(f"\n== {res['form']} / {res['slo']['id']} / cache={res['cache_state']} ==")
    print("conc err%  ttft_p99 tpot(e2e) e2e_p95 task% cache% goodput state")
    for r in res["tiers"]:
        tpot = r["tpot_p99_ms"] if r["tpot_p99_ms"] is not None else r["tpot_avg_ms"]
        print(f"{r['concurrency']:>4} {_fmt(r['error_rate'],2):>5} {_fmt(r['ttft_p99_ms'],0):>8} "
              f"{_fmt(tpot,1):>8} {_fmt(r['e2e_p95_ms'],0):>7} "
              f"{_fmt(r['task_success_pct'],1):>5} {_fmt(r['cache_hit_pct'],1):>6} "
              f"{_fmt(r['goodput'],0):>8} {r['slo_state']}")
    b = res["bounds"]
    print(f"C*={res['C_star']} {res['C_star_unit']}  goodput={res['goodput_at_C_star']} "
          f"({res['goodput_metric']})  C_max_safe={res['C_max_safe']}  knee={res['knee']} "
          f"water={res['operating_water']}")
    print("bounds:", {k: v.get("tier") for k, v in b.items() if isinstance(v, dict)})
    if res["warnings"]:
        print("warnings:", "; ".join(res["warnings"]))
    if res["false_wall_tiers"]:
        print("false walls (higher tier recovered):", res["false_wall_tiers"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--results-dir", required=True, type=Path)
    ap.add_argument("--slo", required=True, help="chat/agent/rag/reasoning/offline")
    ap.add_argument("--kind", choices=["WATER_DS", "WATER_AGENT"], default=None)
    ap.add_argument("--model", default=None)
    ap.add_argument("--total-cap", type=int, default=None)
    ap.add_argument("--per-key", type=int, default=None)
    ap.add_argument("--keys", type=int, default=None)
    ap.add_argument("--cache-state", default=None)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--measure-s", type=int, default=1800)
    ap.add_argument("--min-success-requests", type=int, default=3000)
    args = ap.parse_args()

    sid = args.results_dir.name
    kind = args.kind
    if kind is None:
        kind = "WATER_AGENT" if sid.endswith("WATER_AGENT-LIMIT") else "WATER_DS"
    model = args.model
    if model is None and sid.startswith("S-"):
        model = sid.split("-")[1]
    rows = load_tiers(args.results_dir, kind, args.measure_s, args.min_success_requests)
    if not all(r["valid_window"] for r in rows):
        raise SystemExit("存在短窗/缺样本档，拒绝自动判定 C*；请先补齐证据或明确隔离该档")
    if not rows:
        print(f"[skip] no tier json under {args.results_dir}")
        sys.exit(2)
    res = judge(rows, get_slo(args.slo), args.total_cap, args.per_key, args.keys,
                args.cache_state)
    res.update({"sid": sid, "model": model, "kind": kind,
                "results_dir": str(args.results_dir)})
    print_table(res)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"[write] {args.out}")


if __name__ == "__main__":
    main()
