#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LIMIT_BREAK 单档分发器

- plan.runner == "agent"  -> agent_runner.py（会话级，多 key 在进程内轮询）
- plan.runner == "sweep"  -> tier_runner.py（数据集；并发超过单 key 上限时按 key 分片）
- 数据集多 key 分片：每个 shard 写 c{conc}.k{i}.json，本脚本合并成 c{conc}.json

用法:
    python run_tier.py <plan.json> <concurrency> [tag]
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TIER_RUNNER = HERE / "tier_runner.py"


def _result_contract(plan: dict) -> str:
    return "goodput-v2" if plan.get("exploration_mode") == "capacity_scan" else "goodput-v1"


def _annotate_execution(path: Path, plan: dict) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    data["reverify_attempt"] = 1 if plan.get("reverify_attempt") else 0
    if data["reverify_attempt"]:
        data["isolated_reverify"] = True
    temporary = path.with_suffix(".pending")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    temporary.replace(path)


def _agent_runner() -> Path:
    for p in (HERE / "agent_runner.py",
              HERE.parent / "agent" / "agent_runner.py",
              HERE.parent.parent / "agent" / "agent_runner.py"):
        if p.is_file():
            return p
    raise FileNotFoundError("agent_runner.py not found next to runtime/ or ../agent/")


def _num(v):
    return v if isinstance(v, (int, float)) else None


def _wavg(rows: list[dict], key: str, weight: str = "success"):
    pairs = [(r[key], int(r.get(weight) or 0)) for r in rows if r.get(key) is not None]
    return (round(sum(v*w for v, w in pairs) / sum(w for _, w in pairs), 4)
            if pairs and sum(w for _, w in pairs) > 0 else None)


def _sum(rows: list[dict], key: str):
    values = [r.get(key) for r in rows if r.get(key) is not None]
    return round(sum(values), 4) if values else None


def weighted_percentile(rows: list[dict], key: str, p: float):
    """有界工Token秒数不拼分位：仅作旧 shard 汇总，正式全局分位须读原始库."""
    return old_percentile(rows, key, p)


def old_percentile(rows: list[dict], key: str, p: float):
    values = [r.get(key) for r in rows if r.get(key) is not None]
    if not values:
        return None
    values.sort()
    return values[max(0, int(p * (len(values)-1)))]


def _merge_shards(tier_dir: Path, conc: int, concurrency_parts: list[int],
                  result_paths: list[Path] | None = None, plan: dict | None = None) -> dict:
    if plan is None:
        # Legacy raw-merge fixtures contain no formal plan. Their narrow identity
        # still comes from the first shard; production dispatch always passes it.
        first_path = (result_paths[0] if result_paths is not None
                      else tier_dir / f"c{concurrency_parts[0]}.k0.json")
        first = json.loads(first_path.read_text(encoding="utf-8"))
        plan = {"sid": first.get("sid") or tier_dir.name,
                "model": first.get("model") or "offline-fixture-model",
                "exploration_mode": first.get("exploration_mode")}
    # All production callers supply an explicit plan/model identity; never use module globals.
    if not plan or "sid" not in plan or "model" not in plan:
        raise ValueError("shard merge requires an explicit plan and model identity")
    n_shards = len(concurrency_parts)
    if sum(concurrency_parts) != conc:
        raise ValueError(f"分片并发 {concurrency_parts} 总和 != {conc}")
    if result_paths is not None and len(result_paths) != n_shards:
        raise RuntimeError("分片 JSON 数量与实际并发映射不一致")
    parts = []
    for i, shard_conc in enumerate(concurrency_parts):
        fp = (result_paths[i] if result_paths is not None
              else tier_dir / f"c{shard_conc}.k{i}.json")
        if fp.is_file():
            parts.append(json.loads(fp.read_text(encoding="utf-8")))
    ok = [p for p in parts if str(p.get("status", "")).startswith("completed")]
    if len(ok) != n_shards:
        raise RuntimeError(f"incomplete shards for c{conc}: {len(ok)}/{n_shards}; 不合并残缺档")

    def sum_field(field):
        vals = [_num((p.get("flat") or {}).get(field)) for p in ok]
        vals = [v for v in vals if v is not None]
        return round(sum(vals), 2) if vals else None

    def wavg(field):
        pairs = []
        for p in ok:
            fl = p.get("flat") or {}
            v = _num(fl.get(field))
            if v is not None:
                pairs.append((v, int(fl.get("total_requests") or 1)))
        return round(sum(v * w for v, w in pairs) / sum(w for _, w in pairs), 2) if pairs else None

    def smax(field):
        vals = [_num((p.get("flat") or {}).get(field)) for p in ok]
        vals = [v for v in vals if v is not None]
        return max(vals) if vals else None

    total = sum(int((p.get("flat") or {}).get("total_requests") or 0) for p in ok)
    failed = sum(int((p.get("flat") or {}).get("failed_requests") or 0) for p in ok)
    st_parts = [p["steady"] for p in ok if isinstance(p.get("steady"), dict)]
    if len(st_parts) != n_shards:
        raise RuntimeError(f"c{conc}: 分片没有可识别的有效窗元数据，不能合并不完整档")
    if len({p.get("slo_profile") for p in ok}) != 1:
        raise RuntimeError(f"c{conc}: 分片 SLO 配置不一致，不合并")
    # 全部实际子进程的同一 SID，不用分片并发值拼造目录名。
    sid = tier_dir.name
    merged = {
        "sid": plan["sid"],
        "concurrency": conc,
        "concurrency_contract": _result_contract(plan),
        "model": plan["model"],
        "status": "completed",
        "multi_key": {"shards": n_shards, "ok_shards": len(ok),
                      "total_shards": n_shards},
        "wall_s": max((p.get("wall_s") or 0) for p in ok),
        "t_start": min((p.get("t_start") or 0) for p in ok),
        "t_end": max((p.get("t_end") or 0) for p in ok),
        "duration_planned": ok[0].get("duration_planned"),
        "discard_s": st_parts[0]["discard_s"],
        "measure_s": st_parts[0]["measure_s"],
        "number_planned": sum(int(p.get("number_planned") or 0) for p in ok),
        "max_tokens": ok[0].get("max_tokens"),
        "slo_profile": ok[0].get("slo_profile"),
        "cache_state": ok[0].get("cache_state"),
        "form": ok[0].get("form"),
        "capacity_unit": ok[0].get("capacity_unit"),
        "flat": {
            "total_requests": total,
            "failed_requests": failed,
            "error_rate": round(failed * 100 / total, 2) if total else None,
            "rps": sum_field("rps"),
            "tok_s": sum_field("tok_s"),
            "total_tok_s": sum_field("total_tok_s"),
            "tpot_avg_ms": None, "tpot_p95_ms": None, "tpot_p99_ms": None,
            "itl_avg_ms": None,
            "ttft_avg_ms": None, "ttft_p95_ms": None, "ttft_p99_ms": None,
            "p95_ms": None, "p99_ms": None, "p50_ms": None,
            "e2e_p95_ms": smax("e2e_p95_ms"),
            "e2e_p99_ms": smax("e2e_p99_ms"),
            "avg_in_tokens": wavg("avg_in_tokens"),
            "avg_out_tokens": wavg("avg_out_tokens"),
            "cache_hit_pct": wavg("cache_hit_pct"),
            "test_duration_s": smax("test_duration_s"),
        },
    }
    windows = [(s.get("t_steady_start"), s.get("t_steady_end"),
                s.get("discard_s"), s.get("measure_s")) for s in st_parts]
    if any(not all(v is not None for v in w) for w in windows):
        raise RuntimeError(f"c{conc}: 分片稳态缺少 t_steady_start/t_steady_end/discard_s/measure_s")
    if len({(w[2], w[3]) for w in windows}) != 1 or abs(windows[0][0] - windows[0][1]) < 1750:
        raise RuntimeError(f"c{conc}: 分片预热/有效窗配置不一致或有效窗不足 1750 秒")
    if max(abs(w[0] - windows[0][0]) for w in windows) > 5 or max(
            abs(w[1] - windows[0][1]) for w in windows) > 5:
        raise RuntimeError(f"c{conc}: 分片有效窗起止偏差超过 5 秒，不按全局固定窗合并")
    # 正式稳态统计保存于 raw_metrics_shards 中，从相同全局记录重算，不拼分片分位.
    merged["shards"] = [
        {"conc": pc, "json": f"c{pc}.k{i}.json",
         "evalscope": f"evalscope/{tier_dir.parent.name}-c{pc}.k{i}",
         "flat": p.get("flat") or {}}
        for i, (pc, p) in enumerate(zip(concurrency_parts, ok))
    ]
    merged["flat"]["percentile_source"] = "分片分位不参与全局计算"
    merged["steady"] = {"requests": 0, "window_s": 0, "insufficient_window": True,
                         "note": "等待逐请求合并重算"}
    raw_result_files = ([p.name for p in result_paths] if result_paths is not None
                        else [f"c{pc}.k{i}.json" for i, pc in enumerate(concurrency_parts)])
    shard_map = [
        {"conc": pc, "json": raw_result_files[i], "key_index": i,
         "evalscope": f"evalscope/{sid}-c{pc}.k{i}",
         "status": "completed"}
        for i, pc in enumerate(concurrency_parts)
    ]
    merged = raw_metrics_shards(tier_dir.parent, sid, concurrency_parts,
                               int(st_parts[0]["discard_s"]),
                               int(st_parts[0]["measure_s"]), merged, st_parts,
                               result_paths=result_paths)
    # 只在原始合并成功之后暴露 shard_map；不能让残缺映射被恢复器采纳。
    merged["shards"] = shard_map
    merged["multi_key"]["concurrency_parts"] = concurrency_parts
    merged["multi_key"]["shard_map"] = shard_map
    merged["shard_provenance"] = "run_tier_dispatch_registry_v1"
    merged["raw_result_files"] = raw_result_files
    merged["reverify_attempt"] = 1 if plan.get("reverify_attempt") else 0
    if merged["reverify_attempt"]:
        merged["isolated_reverify"] = True
    return merged


def raw_metrics_shards(root: Path, sid: str, parts: list[int], discard: int, measure: int,
                       merged: dict, st_parts: list[dict],
                       result_paths: list[Path] | None = None,
                       db_paths: list[Path] | None = None) -> dict:
    """多读取器不能拼各 shard 的 p95：合并 per-request rows 后重算全局分位."""
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    from slo_profiles import get_slo
    import sqlite3
    db_paths = list(db_paths or [])
    for idx, pc in enumerate(parts):
        if idx >= len(st_parts):
            raise RuntimeError("分片原始映射不完整")
        dbs = sorted((root/sid/"evalscope"/f"{sid}-c{pc}.k{idx}").glob("**/benchmark_data.db"))
        if len(dbs) != 1:
            raise RuntimeError(f"{sid}-c{pc}.k{idx}: 原始数据库数量={len(dbs)}")
        db_paths.append(dbs[0])
    if any(st.get("time_origin") == "runner_wall_t0_aligned_to_sqlite_min_start"
           for st in st_parts) and any(
               not isinstance(st.get("raw_t_steady_start"), (int, float)) for st in st_parts):
        raise RuntimeError("分片缺少与新时间轴合同对应的 raw_t_steady_start")
    wall_t0 = float(merged.get("raw_wall_t_start") or merged["t_start"])
    local_db = Path(tempfile.mkdtemp(prefix="limit_shard_merge_")) / "rows.db"
    con = sqlite3.connect(local_db, uri=True)
    try:
        for i, db in enumerate(db_paths):
            con.execute(f"attach database ? as src", (f"file:{db.as_posix()}?mode=ro",))
            try:
                if i == 0:
                    con.execute("create table result as select * from src.result where 0")
                con.execute("insert into result select * from src.result")
                con.commit()
            finally:
                con.execute("detach database src")
        con.commit()
    finally:
        con.close()
    import importlib.util
    spec = importlib.util.spec_from_file_location("_limit_tier_runner", TIER_RUNNER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    slo = get_slo(merged["slo_profile"]) if merged.get("slo_profile") else {}
    con = sqlite3.connect(local_db, uri=True)
    try:
        shard_starts = []
        for idx, (pc, st) in enumerate(zip(parts, st_parts)):
            uri = f"file:{db_paths[idx].as_posix()}?mode=ro"
            con.execute("attach database ? as src", (uri,))
            try:
                start = con.execute("select min(start_time) from src.result").fetchone()[0]
            finally:
                con.execute("detach database src")
            if start is None:
                raise RuntimeError(f"第 {idx} 个分片原始数据库为空")
            raw_steady_start = st.get("raw_t_steady_start", st["t_steady_start"])
            if abs(float(start) + discard - float(raw_steady_start)) > 5:
                raise RuntimeError(f"第 {idx} 个分片原始时间轴与其有效窗不一致")
            shard_starts.append(float(start))
        raw_bounds = con.execute("select min(start_time),min(completed_time),max(completed_time) from result").fetchone()
    finally:
        con.close()
    if raw_bounds[0] != min(shard_starts):
        raise RuntimeError("合库后的全局起始时间异常")
    max_start_skew = max(shard_starts) - min(shard_starts)
    if len(db_paths) == 1:
        max_start_skew = 0.0
    if max_start_skew > 5:
        raise RuntimeError(f"分片原始起点偏差 {max_start_skew:.3f}s 超过 5 秒")
    global_start = max(st.get("raw_t_steady_start", st["t_steady_start"]) for st in st_parts)
    merged.setdefault("t_start", global_start - discard)
    flat = module.compute_db_metrics(str(local_db), 0, None, slo,
                                    wall_t0=merged["t_start"])
    # 以最后一个 shard 完成预热的时刻作为共同稳态起点，绝不能把较早分片的
    # 预热数据混入其他分片的有效窗。原始数据库再校验一次，不只信 JSON 标称。
    shared_discard = global_start - float(raw_bounds[0])
    steady = module.compute_db_metrics(str(local_db), shared_discard, measure, slo,
                                      wall_t0=merged["t_start"])
    if steady:
        steady.update({
            "selection": "all_shard_rows_completed_in_common_steady_window",
            "window_alignment_tolerance_s": 5,
            "max_shard_start_skew_s": round(max_start_skew, 3),
            "raw_min_completed": raw_bounds[1], "raw_max_completed": raw_bounds[2],
        })
    if not flat or not steady or steady.get("insufficient_window"):
        raise RuntimeError("分片原始数据为空或共同有效窗不足，不得写出 completed 聚合")
    merged["steady"] = steady
    cache_absent = (steady.get("usage_observed_success") == steady.get("success")
                     and steady.get("usage_missing_success") == 0
                     and steady.get("cache_usage_observed_success") == 0
                     and steady.get("cache_usage_missing_success") == steady.get("success"))
    full_cache_observed = flat.get("cache_usage_observed_success")
    full_cache_missing = flat.get("cache_usage_missing_success")
    if cache_absent and full_cache_observed == 0 and full_cache_missing == full.get("success"):
        # 输入/输出列可核且全窗均无缓存明细：明确 unknown，禁止写成 0。
        for summary in (steady, flat):
            summary.update({"cached_tok_total": None, "kv_cache_hit_pct": None,
                            "cache_usage_observed": False,
                            "cache_measurement": "全部原始成功响应均无缓存字段，禁止以 0 代替缺失"})
        merged["cache_evidence_unavailable"] = True
    elif steady.get("cache_usage_missing_success"):
        merged["cache_evidence_unavailable"] = False
    merged["flat"].update(flat)
    merged["flat"]["total_requests"] = flat["requests"]
    merged["flat"]["failed_requests"] = flat["failed_requests"]
    merged["flat"].update({
        "lat_avg_ms": flat.get("avg_lat_ms"),
        "test_duration_s": flat.get("window_s"),
        "avg_in_tokens": flat.get("avg_in_tokens"),
        "avg_out_tokens": flat.get("avg_out_tokens"),
        "cache_hit_pct": flat.get("kv_cache_hit_pct"),
        "rps": flat.get("rps"),
        "tok_s": flat.get("tok_s"),
        "total_tok_s": flat.get("total_tok_s"),
    })
    if steady and not steady.get("insufficient_window"):
        merged["steady"] = steady
    else:
        merged["steady"] = steady or {"requests": 0, "insufficient_window": True}
    merged["flat"]["percentile_source"] = "各分片逐请求库合并后重算，非 shard p95 最大/加权"
    merged.pop("shards", None)
    return merged


def _merge_legacy_key_shards(plan: dict, conc: int) -> int:
    # 老 EvalScope 把与 key 后缀无关的 worker 编号也写进 .kN；由实际同 SID JSON 校验。
    tier = Path(plan["outputs_dir"]) / plan["sid"]
    paths = sorted(tier.glob(f"c*.*.json"))
    rows = []
    for path in paths:
        match = re.fullmatch(r"c(\d+)\.k(\d+)\.json", path.name)
        if not match:
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        if (data.get("sid") != plan["sid"] or data.get("form") != plan.get("form")
                or data.get("concurrency_contract") != _result_contract(plan)
                or not str(data.get("status", "")).startswith("completed")):
            raise RuntimeError(f"原始分片模型/SID 混用: {path.name}")
        if int(data.get("concurrency") or 0) != int(match[1]):
            raise RuntimeError(f"原始分片并发错误: {path.name}")
        rows.append((int(match[2]), path, data))
    if not rows or [i for i, _, _ in rows] != list(range(len(rows))):
        raise RuntimeError("原始分片索引不连续或缺失，拒绝冒充完整并发")
    concurrency_parts = [int(r[2]["concurrency"]) for r in rows]
    if sum(concurrency_parts) != conc:
        raise RuntimeError(f"旧分片原始并发总和={sum(concurrency_parts)} != c{conc}")
    merged = _merge_shards(tier, conc, concurrency_parts,
                           result_paths=[row[1] for row in rows], plan=plan)
    # 原始墙钟最早起点供 epoch 时间映射；monotonic 不绝不能送 Grafana。
    wall_t0 = min(r[2]["t_start"] for r in rows
                  if isinstance(r[2].get("t_start"), (int, float)))
    merged = raw_metrics_shards(tier.parent, tier.name, concurrency_parts,
                               int(plan["discard_s"]), int(plan["measure_s"]),
                               merged, [r[2]["steady"] for r in rows],
                               result_paths=[row[1] for row in rows],
                               db_paths=sorted((tier / "evalscope").glob("*/parallel_*/benchmark_data.db")))
    merged["raw_wall_t_start"] = wall_t0
    merged["discard_s"] = int(plan["discard_s"])
    merged["measure_s"] = int(plan["measure_s"])
    merged["raw_result_files"] = [row[1].name for row in rows]
    merged["shards"] = [dict(merged["shards"][i], json=row[1].name)
                       for i, row in enumerate(rows)]
    merged["multi_key"]["shard_map"] = merged["shards"]
    path = _tier_json(plan, conc)
    path.write_text(json.dumps(merged, ensure_ascii=False, indent=1), encoding="utf-8")
    _annotate_execution(path, plan)
    print("[run_tier] recovered same-SID legacy shards ->", path, flush=True)
    return 0


def _dispatch_registry(plan: dict, conc: int, concs: list[int]) -> Path:
    """实际 spawn 后立即原子登记；collector 尚未就绪也保留布局，不晚于子进程写结果。"""
    root = Path(plan["outputs_dir"]) / plan["sid"]
    path = root / f"c{conc}.dispatch.json"
    pending = path.with_suffix(".dispatch.pending")
    pending.write_text(json.dumps({
        "sid": plan["sid"], "concurrency": conc, "concurrency_parts": concs,
        "TIER_KEY_IDX_mode": "subprocess_env_exact_index",
    }, ensure_ascii=False), encoding="utf-8")
    os.replace(pending, path)
    return path


def _tier_json(plan: dict, conc: int, agent: bool = False) -> Path:
    name = f"agent_c{conc}.json" if agent else f"c{conc}.json"
    return Path(plan["outputs_dir"]) / plan["sid"] / name


def _quota_evidence(plan: dict, conc: int) -> list[str]:
    """只接受明确 429/配额证据，不能把任意失败或 5xx 当成 key 配额."""
    evidence = []
    root = Path(plan["outputs_dir"]) / plan["sid"]
    agent = plan.get("runner") == "agent"
    for log_file in sorted(root.glob(f"evalscope/{plan['sid']}-c{conc}*/*.log")):
        if log_file.is_file():
            text = log_file.read_text(encoding="utf-8", errors="replace")
            if "429" in text or "rate_limit" in text.lower() or "quota" in text.lower():
                evidence.append(str(log_file))
    if agent:
        import sqlite3
        db = root / "audit" / f"agent_c{conc}.db"
        if db.is_file():
            with sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True) as con:
                evidence.extend(r[0] for r in con.execute(
                    "select error_detail from request_trace where http_status=429 limit 5"))
    return evidence


def _need_fallback(plan: dict, path: Path, conc: int) -> bool:
    fb = plan.get("fallback") or {}
    if not fb.get("enabled") or len(plan.get("api_keys_all") or []) < 2:
        return False
    return bool(_quota_evidence(plan, conc))


def _temp_plan(plan: dict, keys: list[str], conc: int) -> Path:
    p = dict(plan)
    p["api_keys"] = keys
    p["api_key"] = keys[0]
    p["per_key_limit"] = int(plan.get("nominal_per_key") or 0)
    # 首次尝试与重测分目录，任何情况都不得覆盖原始证据。
    p["outputs_dir"] = str(Path(plan["outputs_dir"]).parent)
    p["sid"] = f"{plan['sid']}_fallback_c{conc}"
    p["keys_n"] = len(keys)
    p.pop("fallback", None)
    if p["per_key_limit"] and len(keys) * p["per_key_limit"] < conc:
        raise ValueError(f"多 key 配额不足：{len(keys)} × {p['per_key_limit']} < {conc}")
    f = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
    json.dump(p, f, ensure_ascii=False)
    f.close()
    return Path(f.name)


def _annotate(path: Path, info: dict) -> None:
    try:
        js = json.loads(path.read_text(encoding="utf-8"))
        js["fallback"] = info
        path.write_text(json.dumps(js, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass


def main() -> int:
    if len(sys.argv) < 3:
        print("usage: run_tier.py <plan.json> <concurrency> [tag]", file=sys.stderr)
        return 2
    plan_path, conc = sys.argv[1], int(sys.argv[2])
    tag = sys.argv[3] if len(sys.argv) > 3 else ""

    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    runner = plan.get("runner") or "sweep"
    child_env = dict(os.environ, TIER_DISPATCHER_PID=str(os.getpid()))
    queue_pid = os.environ.get("TIER_QUEUE_PID")
    if queue_pid is not None and (not queue_pid.isdigit() or int(queue_pid) <= 0):
        raise RuntimeError("TIER_QUEUE_PID 必须是核验过的数字 PID")
    dispatch_path = Path(os.environ["TIER_DISPATCH_RECEIPT"]) if os.environ.get(
        "TIER_DISPATCH_RECEIPT") else None
    dispatch_pending = dispatch_path.with_name(dispatch_path.name + ".pending") if dispatch_path else None
    if dispatch_path is not None and not dispatch_path.is_file():
        if not (conc == 512 and plan.get("rerun_evidence")
                and plan.get("sid") == "S-DS-WATER_DS-LIMIT"
                and dispatch_path.name == ".c512.dispatcher.ready"
                and dispatch_pending.is_file() and not dispatch_pending.is_symlink()):
            raise RuntimeError("缺外层队列写入的数字 PID 核验回执，禁止启动负载")
    for key in list(child_env):
        if key.startswith("TIER_RERUN_OVERRIDE_"):
            del child_env[key]
    keys_for_shard = plan.get("api_keys") or []
    per_key = int(plan.get("per_key_limit") or 0)
    shard_count = (min(len(keys_for_shard), -(-conc // per_key))
                   if keys_for_shard and per_key and conc > per_key else 1)
    if plan.get("rerun_evidence"):
        if os.environ.get("TIER_RERUN_OVERRIDE") is not None:
            raise RuntimeError("只允许分发器创建重跑临时令牌，禁止从环境继承")
        # 临时令牌只能由外层队列从已验证计划签发；不接受 OFFLINE 夹具、
        # 任意 run_id 或跨过归档预检直接调用分发器来发动模型负载。
        import re
        run_id = str(plan.get("run_id") or "")
        sid = str(plan.get("sid") or "")
        registry = dispatch_path.with_name(f"c{conc}.dispatch_rerun.json") if dispatch_path else None
        receipt_pending = dispatch_path.with_name(dispatch_path.name + ".pending") if dispatch_path else None
        if (conc != 512 or sid != "S-DS-WATER_DS-LIMIT" or runner != "sweep"
                or plan.get("form") != "dataset"
                or plan.get("model") != "Deepseek-V4.1-Flash"
                or plan["outputs_dir"] != str(dispatch_path.parent.parent if dispatch_path else "")
                or dispatch_path is None or dispatch_path.name != f".c{conc}.dispatcher.ready"
                or queue_pid != str(os.getppid())
                or receipt_pending is None or not receipt_pending.is_file()
                or dispatch_path.exists()
                or receipt_pending.read_text(encoding="ascii") != "queue-pid-verified\n"
                or re.fullmatch(r"ds-c512-rerun-[0-9]{8}T[0-9]{12}-[0-9]+-[0-9]+", run_id) is None
                or re.fullmatch(r"[0-9a-f]{64}", str(plan["rerun_evidence"].get("manifest_sha256") or "")) is None
                or Path(__file__).resolve() != (Path(plan["outputs_dir"]).parent / "bin" / "run_tier.py").resolve()
                or Path(plan_path).resolve() != Path(plan["rerun_evidence"].get("queue_plan_path") or "not-a-plan").resolve()
                or queue_pid is None or not queue_pid.isdigit() or int(queue_pid) <= 0
                or Path(f"/proc/{queue_pid}").is_dir() is False
                or registry is None):
            raise RuntimeError("归档重跑必须由真实外层队列签发已绑定执行令牌，禁止独立发车")
        expected_token = f"archive-rerun-v1:{conc}:{sid}:{run_id}:{plan['rerun_evidence']['manifest_sha256']}"
        if plan["rerun_evidence"].get("execution_token") != expected_token:
            raise RuntimeError("归档重跑授权的执行令牌不匹配")
        from archive_interrupted_exact_tier import validate_archive
        manifest_rel = str(plan["rerun_evidence"].get("manifest") or "")
        manifest = Path(plan["outputs_dir"]) / manifest_rel
        stored_manifest = json.loads(manifest.read_text(encoding="utf-8")) if (
            manifest_rel.startswith("evidence_archive/") and ".." not in Path(manifest_rel).parts
            and manifest.is_file()) else {}
        if (not stored_manifest
                or plan["rerun_evidence"].get("manifest_path") != manifest_rel
                or plan["rerun_evidence"].get("manifest_sha256") != __import__("hashlib").sha256(manifest.read_bytes()).hexdigest()
                or plan["rerun_evidence"].get("archive_artifact_sha256") != plan["rerun_evidence"]["manifest_sha256"]
                or plan["rerun_evidence"].get("manifest_sid") != stored_manifest["sid"]
                or plan["rerun_evidence"].get("manifest_concurrency") != stored_manifest["concurrency"]
                or plan["rerun_evidence"].get("manifest_queue_returncode") != stored_manifest["queue_returncode"]
                or not validate_archive(manifest, expected_sid=sid, expected_conc=conc)):
            raise RuntimeError("归档重跑的原始证据校验失败")
        from archive_interrupted_exact_tier import ROOT as ARCHIVE_ROOT, SID as ARCHIVE_SID
        if (sid != ARCHIVE_SID or Path(plan["outputs_dir"]).resolve() != ARCHIVE_ROOT
                or plan["rerun_evidence"].get("queue_root_realpath") != str(ARCHIVE_ROOT)):
            raise RuntimeError("重跑计划输出目录未绑定归档器的既定 DS 结果根")
        from authorize_archived_c512_rerun import live_ds_queue
        queue = live_ds_queue(ARCHIVE_ROOT)
        evidence = plan["rerun_evidence"]
        if (any(evidence.get(key) != value for key, value in queue.items())
                or evidence.get("authorized_concurrency") != conc
                or queue["queue_env_marker"] != str(dispatch_path.resolve())
                or evidence.get("authorization_basis") != "user_explicit_rerun_2026-11-19"):
            raise RuntimeError("外层队列身份、脚本、计划、启动代次或授权 basis 与签发证据不一致")
        # 登记在正常分发时一次性产生，不能要求它先于本次分发存在。
        # 已在执行的旧登记或重放旧计划都必须停在首条负载命令之前。
        pending = registry.with_suffix(".pending")
        if registry.exists() or pending.exists():
            raise RuntimeError("本档已有重跑登记，禁止复用旧令牌或重复发车")
        pending.write_text(json.dumps({
            "schema": "archive-rerun-dispatch-v1", "sid": sid, "concurrency": conc,
            "run_id": run_id, "queue": dict(queue),
            "dispatcher_pid": os.getpid(), "manifest_sha256": plan["rerun_evidence"]["manifest_sha256"],
        }, ensure_ascii=False), encoding="utf-8")
        os.replace(pending, registry)
        base, r = divmod(conc, shard_count)
        partitions = [base + (1 if i < r else 0) for i in range(shard_count)]
        for pc_index, pc in enumerate(partitions):
            suffix_for_shard = (f".k{pc_index}" if len(partitions) > 1 else "")
            child_env[f"TIER_RERUN_OVERRIDE_{pc_index}"] = f"{plan.get('run_id')}:{plan['sid']}:{pc}:{suffix_for_shard}"
        if shard_count == 1:
            child_env["TIER_RERUN_OVERRIDE"] = f"{plan.get('run_id')}:{plan['sid']}:{conc}:".format()
    print(f"[dispatch]+ sid={plan['sid']} c{conc} dispatcher_pid={os.getpid()} "
          f"queue_pid={queue_pid or 'unknown'}", flush=True)
    if plan.get("rerun_evidence"):
        # 只有本次真实分发已经建立原子登记后，才发布消费回执给外层核验。
        # 文件不存在或正式 ready 残留都会在上述 full gate 停下。
        os.replace(receipt_pending, dispatch_path)
        if dispatch_path.read_text(encoding="ascii") != "queue-pid-verified\n":
            raise RuntimeError("归档重跑的分发回执发布后回读失败")
    elif dispatch_path:
        dispatch_path.write_text("ready\n", encoding="ascii")

    if runner == "agent":
        cmd = [sys.executable, str(_agent_runner()), plan_path, str(conc)]
        print(f"[run_tier] agent dispatch c{conc}", flush=True)
        rc = subprocess.run(cmd, env=child_env).returncode
        path = _tier_json(plan, conc, agent=True)
        if rc == 0 and path.is_file():
            _annotate_execution(path, plan)
        if rc == 0 and _need_fallback(plan, path, conc):
            all_keys = plan.get("api_keys_all") or []
            fb = plan.get("fallback") or {}
            keys_use = all_keys[:int(fb.get("max_keys") or len(all_keys))]
            tmp = _temp_plan(plan, keys_use, conc)
            print(f"[run_tier] agent fallback multi-key c{conc} keys={len(keys_use)}",
                  flush=True)
            try:
                rc = subprocess.run(
                    [sys.executable, str(_agent_runner()), str(tmp), str(conc)],
                    env=child_env).returncode
                if rc == 0:
                    result_path = _tier_json(json.loads(tmp.read_text(encoding="utf-8")), conc, agent=True)
                    result = json.loads(result_path.read_text(encoding="utf-8"))
                    result["fallback"] = {"mode": "multi_key", "reason": "明确429/配额证据", "keys": len(keys_use)}
                    path.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
                    _annotate_execution(path, plan)
                    # agent_runner 的逐请求审计在隔离目录；生成 manifest 方便拉回.
                    manifest = result_path.parent / "fallback_manifest.json"
                    manifest.write_text(json.dumps({"original": str(path), "audit_file": result.get("audit_file"),
                                                   "t_start": result.get("t_start"), "t_end": result.get("t_end"),
                                                   "discard_s": result.get("discard_s"), "measure_s": result.get("measure_s")}, indent=1), encoding="utf-8")
            finally:
                tmp.unlink(missing_ok=True)
        return rc

    keys = plan.get("api_keys") or []
    per_key = int(plan.get("per_key_limit") or 0)
    n_split = 1
    if keys and per_key and conc > per_key:
        n_split = min(len(keys), -(-conc // per_key))
    if n_split <= 1:
        _dispatch_registry(plan, conc, [conc])
        cmd = [sys.executable, str(TIER_RUNNER), plan_path, str(conc), tag]
        print(f"[run_tier] sweep single-key c{conc}", flush=True)
        rc = subprocess.run(cmd, env=child_env).returncode
        path = _tier_json(plan, conc)
        if rc == 0 and path.is_file():
            _annotate_execution(path, plan)
        if rc == 0 and not path.is_file():
            legacy = list(path.parent.glob(f"c{conc}.k*.json"))
            current = path.with_name(f"c{conc}.k0.json")
            if current.is_file():
                # 本档真实单 worker 优先于历史 c8/c32 的 .k0；不得扫全目录把旧档误当本档分片。
                from repair_token_evidence import _exact_db
                result = json.loads(current.read_text(encoding="utf-8"))
                if (result.get("sid") != plan["sid"] or int(result.get("concurrency", -1)) != conc
                        or result.get("form") != "dataset"
                        or result.get("concurrency_contract") != _result_contract(plan)
                        or not str(result.get("status", "")).startswith("completed")):
                    raise RuntimeError("本档单 worker 的模型/SID/并发或完成状态不一致")
                _exact_db(path.parent, plan["sid"], conc)
                dispatch = _dispatch_registry(plan, conc, [conc])
                print("[run_tier] source result preserved; registered completed single worker:",
                      current, "registry:", dispatch, flush=True)
                return 0
            # 旧版本可能把同 worker 的编号记为多个 shard；保留兼容恢复。
            _dispatch_registry(plan, conc, [1] * conc)
            rc = _merge_legacy_key_shards(plan, conc)
        if rc == 0 and _need_fallback(plan, path, conc):
            all_keys = plan.get("api_keys_all") or []
            fb = plan.get("fallback") or {}
            keys_use = all_keys[:int(fb.get("max_keys") or len(all_keys))]
            tmp = _temp_plan(plan, keys_use, conc)
            n2 = len(keys_use)
            base, r = divmod(conc, n2)
            parts = [base + (1 if i < r else 0) for i in range(n2)]
            print(f"[run_tier] sweep fallback multi-key c{conc} -> {parts}", flush=True)
            try:
                procs = []
                for i, pc in enumerate(parts):
                    env = dict(child_env, TIER_KEY_IDX=str(i), TIER_MULTI_WORKER="1")
                    procs.append(subprocess.Popen(
                        [sys.executable, str(TIER_RUNNER), str(tmp), str(pc), tag],
                        env=env))
                frc = 0
                for p in procs:
                    frc = frc or p.wait()
                if frc == 0:
                    tier_dir = Path(plan["outputs_dir"]) / plan["sid"]
                    retry_dir = tier_dir.parent / f"{plan['sid']}_fallback_c{conc}"
                    merged = _merge_shards(retry_dir, conc, parts, plan=plan)
                    merged["fallback"] = {"mode": "multi_key",
                                          "reason": "明确429/配额证据",
                                          "keys": n2}
                    out = tier_dir / f"c{conc}.json"
                    out.write_text(json.dumps(merged, ensure_ascii=False, indent=1),
                                   encoding="utf-8")
                    _annotate_execution(out, plan)
                    print(f"[run_tier] fallback merged -> {out}", flush=True)
                    return 0
            except Exception as exc:
                print(f"[run_tier] fallback failed, keep single-key result: {exc}", flush=True)
            finally:
                tmp.unlink(missing_ok=True)
        return rc

    base, r = divmod(conc, n_split)
    parts = [base + (1 if i < r else 0) for i in range(n_split)]
    print(f"[run_tier] sweep multi-key c{conc} -> {parts}", flush=True)
    # 必须在首个结果写出前留下精确映射；外层收尾不得事后猜分片。
    _dispatch_registry(plan, conc, parts)
    procs = []
    for i, pc in enumerate(parts):
        env = dict(child_env, TIER_KEY_IDX=str(i), TIER_MULTI_WORKER="1")
        if plan.get("rerun_evidence"):
            env["TIER_RERUN_OVERRIDE"] = env[f"TIER_RERUN_OVERRIDE_{i}"]
        procs.append(subprocess.Popen(
            [sys.executable, str(TIER_RUNNER), plan_path, str(pc), tag],
            env=env))
    rc = 0
    for p in procs:
        rc = rc or p.wait()
    if rc != 0:
        return rc

    tier_dir = Path(plan["outputs_dir"]) / plan["sid"]
    merged = _merge_shards(tier_dir, conc, parts, plan=plan)
    out = tier_dir / f"c{conc}.json"
    out.write_text(json.dumps(merged, ensure_ascii=False, indent=1), encoding="utf-8")
    _annotate_execution(out, plan)
    print("[run_tier] merged ->", out, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
