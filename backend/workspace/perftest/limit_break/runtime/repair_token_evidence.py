# -*- coding: utf-8 -*-
"""已完成档从原始 SQLite 重建 Token 与共同稳态窗；不修改原始 JSON/DB。"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
import sqlite3
import sys
import tempfile
import re
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from slo_profiles import get_slo  # noqa: E402
from tier_runner import compute_db_metrics  # noqa: E402
import validate_tier as validator  # noqa: E402


def allowed_concurrency(plan: dict, conc: int) -> bool:
    seeds = [int(value) for value in (plan.get("tiers") or [])]
    return (int(conc) in seeds or (plan.get("exploration_mode") == "capacity_scan"
            and bool(seeds) and int(conc) > seeds[-1]
            and (int(conc) - seeds[-1]) % int(plan.get("step") or 32) == 0))


PREFIX = "__token_v1_"
SCAN_PREFIX = "__token_v2_"


def prefix_for(plan: dict) -> str:
    return SCAN_PREFIX if validator.result_contract(plan) == validator.SCAN_CONTRACT else PREFIX


def strip_recovery_prefix(name: str) -> tuple[str, str | None]:
    for prefix in (SCAN_PREFIX, PREFIX):
        if name.startswith(prefix):
            return name[len(prefix):], prefix
    return name, None


def execution_identity(plan: dict) -> dict:
    return {"reverify_attempt": 1 if plan.get("reverify_attempt") else 0}


def recovery_provenance(plan: dict, **fields) -> dict:
    return {"version": "token_v2" if prefix_for(plan) == SCAN_PREFIX else "token_v1",
            **execution_identity(plan), **fields}
PROVENANCE = "run_tier_dispatch_registry_v1"
CLOSED_DATASET_SOURCE = "closed_dataset_original_sqlite_replay_v1"
CLOSED_DISPATCH_SOURCE = "original_runner_progress_and_execution_log_v1"
# 唯一 SLO 真源；这里只取 Agent 实际作用于逐请求的三个阈值，不复制全场景说明。
from slo_profiles import get_slo
DEFAULT_AGENT_SLO = {key: int(get_slo("agent")[key]) for key in
                     ("ttft_p99_ms", "tpot_p99_ms", "e2e_p95_ms")}
MODELS = {"DS": "Deepseek-V4.1-Flash", "KIMI": "Kimi-K3", "KIMI_PRO": "Kimi-K3.1-Pro"}


def load_agent_runner():
    """统一路径和默认 SLO 注入；执行、重放和恢复使用同一聚合实现。"""
    import importlib.util
    runner_path = next((path for path in (HERE / "agent_runner.py",
                                         HERE.parent.parent / "agent" / "agent_runner.py")
                        if path.is_file()), None)
    if runner_path is None:
        raise FileNotFoundError("缺 Agent 原库回放器")
    spec = importlib.util.spec_from_file_location("_agent_closed_audit_replay", runner_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if module.DEFAULT_AGENT_SLO != DEFAULT_AGENT_SLO:
        raise RuntimeError("Agent 执行器与 SLO 真源阈值不一致")
    return module


def replay_plan_for_agent(plan: dict, conc: int):
    """只有执行时已保存的原库才是缺省 SLO 的权威恢复来源。"""
    if plan.get("form") == "agent" and plan.get("runner") == "agent":
        module = load_agent_runner()
        return module.recovery_plan_from_audit(
            Path(plan["outputs_dir"]) / plan["sid"] / "audit" / f"agent_c{int(conc)}.db", plan)
    return plan


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_json(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".pending")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def consistent_copy(src_path: Path, dst_path: Path) -> dict:
    src = sqlite3.connect(f"file:{src_path.as_posix()}?mode=ro", uri=True)
    try:
        if src.execute("pragma integrity_check").fetchone()[0] != "ok":
            raise RuntimeError(f"原始数据库损坏: {src_path}")
        dst = sqlite3.connect(dst_path)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    check = sqlite3.connect(f"file:{dst_path.as_posix()}?mode=ro", uri=True)
    try:
        if check.execute("pragma integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("SQLite 一致性快照损坏")
    finally:
        check.close()
    return {"source": src_path.resolve().as_posix(), "source_sha256": sha256(src_path),
            "source_size": src_path.stat().st_size, "snapshot_sha256": sha256(dst_path)}


def readonly_proof(src_path: Path) -> dict:
    """闭合原库的只读完整性、字节与身份证明；不生产一致性副本。"""
    src = sqlite3.connect(f"file:{src_path.as_posix()}?mode=ro", uri=True)
    try:
        if src.execute("pragma integrity_check").fetchone()[0] != "ok":
            raise RuntimeError(f"原始数据库损坏: {src_path}")
    finally:
        src.close()
    before = src_path.stat()
    digest = sha256(src_path)
    after = src_path.stat()
    fields = ("st_ino", "st_dev", "st_nlink", "st_size", "st_mtime_ns")
    if any(getattr(before, field) != getattr(after, field) for field in fields):
        raise RuntimeError("原库在只读取证时身份变化，拒绝得出闭合结论")
    return {"source": src_path.resolve().as_posix(), "source_sha256": digest,
            "source_size": after.st_size, "proof_status": "readonly_unmodified_original",
            "original_identity": {"inode": after.st_ino, "device": after.st_dev,
                                  "nlink": after.st_nlink, "bytes": after.st_size,
                                  "mtime_ns": after.st_mtime_ns}}


def _identity(plan: dict, result: dict) -> None:
    sid = str(plan.get("sid") or "")
    parts = sid.split("-")
    if len(parts) != 4 or parts[0] != "S" or parts[1] not in MODELS:
        raise RuntimeError("本轮模型身份/SID 不合法")
    model_key = parts[1]
    # 本地机房直连是独立的模型 ID 命名空间；只允许经 user 指定的
    # OpenAI 端点和已核实的别名，不让这一例外污染普通生产结果。
    direct_idc = (
        plan.get("route") == "direct_to_local_idc_gateway"
        and plan.get("url") == "http://10.130.10.102:8000/v1/chat/completions"
        and plan.get("model") == {
            "DS": "deepseek-v4.1-flash", "KIMI": "kimi-k3",
            "KIMI_PRO": "kimi-k3.1-pro"}.get(model_key))
    if plan.get("model") != MODELS[model_key] and not direct_idc:
        raise RuntimeError("本轮模型身份/SID 不合法")
    form_token = sid[len(f"S-{model_key}-"):-len("-LIMIT")]
    forms = {"WATER_DS": "dataset", "WATER_AGENT": "agent"}
    expected_form = (forms.get(plan.get("scenario")) if direct_idc else forms.get(form_token))
    if expected_form is None:
        raise RuntimeError("SID 不是本轮限定的 WATER_DS/WATER_AGENT 场景")
    if (result.get("sid") != sid or result.get("form") != expected_form
            or result.get("slo_profile") != plan.get("slo_profile")
            or (plan.get("exploration_mode") == "capacity_scan"
                and result.get("model") != plan.get("model"))
            or plan.get("form") != expected_form
            or int(result.get("discard_s", result.get("steady", {}).get("discard_s", -1))) != int(plan["discard_s"])
            or int(result.get("measure_s", result.get("steady", {}).get("measure_s", -1))) != int(plan["measure_s"])):
        raise RuntimeError("结果模型/SID/形态/SLO/窗口与计划不一致")
    expected_contract = validator.result_contract(plan)
    if result.get("concurrency_contract") != expected_contract:
        raise RuntimeError(f"结果统计合同不是 {expected_contract}")
    if result.get("fallback"):
        raise RuntimeError("回退档须从回退目录单独核验，不混合先前尝试")


def result_name(plan: dict, conc: int) -> str:
    return f"agent_c{conc}.json" if plan.get("runner") == "agent" else f"c{conc}.json"


def original_and_recovery(plan: dict, conc: int) -> tuple[Path, Path]:
    direct = Path(plan["outputs_dir"]) / plan["sid"] / result_name(plan, conc)
    # canonical 永远是 c{n}.json；旧 c{n}.k0.json 只作来源，不复制成第二份原件。
    # 恢复文件与来源文件 SHA 绑定，避免 collector/队列对同一档重复计数。
    return direct, direct.with_name(prefix_for(plan) + direct.name)


def _valid_agent_audit(plan: dict, result: dict, original_path: Path | None = None) -> bool:
    """闭合 Agent 原始审计：逐请求 + 逐任务、完整窗口、SHA，均由同库回放验收。"""
    if plan.get("form") != "agent":
        return True
    if original_path is None or result.get("audit_contract") != "agent-audit-v1":
        return False
    try:
        tier = (Path(plan["outputs_dir"]) / plan["sid"]).resolve()
        conc = int(result["concurrency"])
        file = tier / "audit" / f"agent_c{conc}.db"
        if (original_path.resolve().parent != tier
                or original_path.name != f"agent_c{conc}.json"
                or list((tier / "audit").glob(f"agent_c{conc}*")) != [file]
                or result.get("audit_file") != file.name
                or result.get("audit_sha256") != sha256(file)
                or result.get("audit_bytes") != file.stat().st_size):
            return False
        # 闭合后的库按原请求和任务行重放。发现表缺失、行数变、SLO/Token 合计不符即失败。
        module = load_agent_runner()
        stats, steady = module.replay_audit(file, plan)
        metadata = module._read_audit_metadata(file)
        if abs(float(result["t_start"]) - float(metadata["t_start"])) > 0.001:
            return False
        flat = module.aggregate(stats, float(result["elapsed_s"]), float(result["t_start"]))
        rebuilt_steady = module.aggregate(steady, int(plan["measure_s"]),
                                         float(result["t_start"]), int(plan["measure_s"]),
                                         float(plan["discard_s"]))
        ignore = {"t_end"}
        if (metadata["sid"] != plan["sid"] or metadata["model"] != plan["model"]
                or int(metadata["concurrency"]) != conc
                or abs(float(metadata["duration"]) - float(result["duration_planned"])) > 0.001):
            return False
        for scope, actual, expected in (("flat", result["flat"], flat),
                                        ("steady", result["steady"], rebuilt_steady)):
            for key, value in expected.items():
                if key in ignore or key == "window_s" and abs(actual.get(key, 0) - value) < 1:
                    continue
                if key == "sessions_completed":
                    if (not isinstance(actual.get(key), int)
                            or isinstance(actual.get(key), bool)
                            or actual.get(key) != value):
                        return False
                elif actual.get(key) != value:
                    return False
        return (result.get("audit_request_rows") == stats["n"]
                and result.get("audit_task_rows") == len(stats["tasks"])
                and result.get("audit_steady_request_rows") == steady["n"]
                and result.get("audit_steady_task_rows") == len(steady["tasks"]))
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError, AttributeError, RuntimeError):
        return False


def replay_closed_agent_result(plan: dict, conc: int) -> dict:
    """专用 Agent 恢复：仅以已闭合原库派生结果，不套用数据集 .k0 恢复。

    调用方必须在同模型队列已停发并释放执行锁后调用。原始库重放会
    验证每个请求/任务映射、真实窗口、历史、usage 和缓存观测状态。
    t_end 采用最后一条原任务的闭合时刻，不用事后观看时间补造时长。
    """
    if plan.get("form") != "agent" or plan.get("runner") != "agent":
        raise RuntimeError("只有 Agent 结果可从闭合任务审计派生")
    tier = Path(plan["outputs_dir"]) / plan["sid"]
    file = tier / "audit" / f"agent_c{int(conc)}.db"
    if list((tier / "audit").glob(f"agent_c{int(conc)}*")) != [file]:
        raise RuntimeError("预期唯一的本档 Agent 原始审计库")
    module = load_agent_runner()
    stats, steady = module.replay_audit(file, plan)
    metadata = module._read_audit_metadata(file)
    if int(metadata["concurrency"]) != int(conc):
        raise RuntimeError("Agent 审计并发与计划档不一致")
    t0 = float(metadata["t_start"])
    t_end = module.closed_audit_t_end(file)
    elapsed = t_end - t0
    if elapsed < float(metadata["warmup_s"]) + float(metadata["measure_s"]):
        raise RuntimeError("Agent 原库不足完整预热与固定测量窗")
    flat = module.aggregate(stats, elapsed, t0)
    steady_flat = module.aggregate(steady, int(plan["measure_s"]), t0,
                                  int(plan["measure_s"]), int(plan["discard_s"]))
    steady_flat.update(discard_s=int(plan["discard_s"]), measure_s=int(plan["measure_s"]))
    result = {"sid": plan["sid"], "concurrency": int(conc), "status": "completed",
              "concurrency_contract": validator.result_contract(plan), "schema_version": "capacity-v4",
              "t_start": t0, "t_end": t_end, "t_end_basis": "latest_raw_task_finished_ts",
              "duration_planned": int(metadata["duration"]),
              "warmup_planned": int(plan["discard_s"]), "elapsed_s": elapsed,
              "wall_s": elapsed, "discard_s": int(plan["discard_s"]),
              "measure_s": int(plan["measure_s"]), "slo_profile": plan.get("slo_profile"),
              "cache_state": plan.get("cache_state"), "form": "agent",
              "capacity_unit": plan.get("capacity_unit"), "max_tokens": plan["max_tokens"],
              "session_template": plan.get("session_template"), "flat": flat,
              "steady": steady_flat, "model": plan["model"], "url": plan["url"],
              "errors_by_type": {}, "audit_file": file.name,
              "audit_contract": "agent-audit-v1", "audit_sha256": sha256(file),
              "audit_bytes": file.stat().st_size, "audit_request_rows": stats["n"],
              "audit_task_rows": len(stats["tasks"]),
              "audit_steady_request_rows": steady["n"],
              "audit_steady_task_rows": len(steady["tasks"]),
              "result_provenance": "replayed_from_closed_original_agent_audit"}
    if int(result["duration_planned"]) < 900:
        result["flat"]["sample_flag"] = "短窗冒烟；禁止纳入正式 C*、goodput 或 SLO 结论"
        result["steady"]["sample_flag"] = result["flat"]["sample_flag"]
    mins = int(plan.get("min_success_requests") or 0)
    if mins and steady_flat["success"] < mins:
        result["flat"]["sample_flag"] = f"稳态成功请求 {steady_flat['success']} < {mins}，分位数低置信度"
    direct, _ = original_and_recovery(plan, int(conc))
    if direct.is_file():
        raise RuntimeError("已有 Agent 结果，核验已有派生件，不覆盖其原始身份")
    if not _valid_result_at(plan, result, direct):
        raise RuntimeError("Agent 原库派生摘要的窗口/Token/任务/缓存校验失败")
    return result


def _worker_layout_guard(tier: Path, sid: str, conc: int) -> None:
    """两个执行目录只要有一个还在，就不允许无凭据覆盖同档现场。"""
    canonical = tier / "evalscope" / f"{sid}-c{conc}"
    historical = tier / "evalscope" / f"{sid}-c{conc}.k0"
    if canonical.exists() and historical.exists():
        raise RuntimeError("同档无后缀与历史 .k0 worker 并存，拒绝猜测来源")


def _worker_layout(tier: Path, sid: str, conc: int) -> tuple[Path, bool]:
    """无后缀单 worker 优先；历史 .k0 仅在无后缀目录完全不存在时回退。"""
    canonical = tier / "evalscope" / f"{sid}-c{conc}"
    historical = tier / "evalscope" / f"{sid}-c{conc}.k0"
    if canonical.exists():
        if historical.exists():
            raise RuntimeError("同档无后缀与历史 .k0 worker 并存，拒绝猜测来源")
        return canonical, False
    return historical, True


def _exact_db(tier: Path, sid: str, conc: int, index: int = 0) -> Path:
    name = (f"{sid}-c{conc}.k{index}" if index != 0 else None)
    if name is None:
        worker, _ = _worker_layout(tier, sid, conc)
    else:
        worker = tier / "evalscope" / name
    paths = list(worker.glob("*/benchmark_data.db"))
    if len(paths) != 1:
        raise RuntimeError(f"预期一个原始 SQLite，实得 {len(paths)}，拒绝猜测混库")
    return paths[0]


def _check_raw_window(path: Path, discard: int, measure: int, expected_steady_start: float) -> tuple[float, float]:
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        first, last = con.execute("select min(start_time),max(completed_time) from result").fetchone()
    finally:
        con.close()
    if first is None or last is None or last < first + discard + measure - 5:
        raise RuntimeError("原始 SQLite 没有完整有效窗，不能伪造完整档")
    if abs(float(first) + discard - float(expected_steady_start)) > 5:
        raise RuntimeError("原始库起点与该分片 JSON 有效窗不一致")
    return float(first), float(last)


def _check_raw_dispatch(path: Path, discard: int, measure: int) -> dict:
    """闭合之外，逐分钟证明整个固定测量窗都有实际请求派发。"""
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        first, last, unfinished = con.execute(
            "select min(start_time),max(start_time),"
            "sum(case when completed_time is null then 1 else 0 end) from result"
        ).fetchone()
        if unfinished:
            raise RuntimeError("原始库仍有未闭合请求，必须先自然闭合后恢复")
        if first is None or last is None or last < first + discard + measure - 5:
            raise RuntimeError("请求派发没有覆盖完整预热和固定测量窗")
        lo, hi = float(first) + discard, float(first) + discard + measure
        # start_time 是派发证据，不能用 completed_time 的尾部晚到倒推持续供给。
        # 桶长由固定窗的交集决定，窗口尾段并不强制满 60 秒。
        expected_buckets = (measure + 59) // 60
        rows = con.execute(
            "select start_time from result "
            "where start_time >= ? and start_time < ? order by start_time", (lo, hi))
        counts = [0] * expected_buckets
        for (started_at,) in rows:
            counts[int((float(started_at) - lo) // 60)] += 1
        if not all(counts):
            raise RuntimeError("固定测量窗存在无新请求派发的一分钟，不得以尾部完成冒充持续供给")
        return {"origin": "original_sqlite_start_time",
                "steady_dispatch_start": lo, "steady_dispatch_end": hi,
                "bucket_seconds": 60, "bucket_counts": counts}
    finally:
        con.close()


def _refresh_flat(rebuilt: dict, steady: dict, full: dict | None = None) -> None:
    # flat 是全窗摘要，steady 是有效窗；不要让恢复后的全窗面板错误复用稳态值。
    full = full or rebuilt["metrics_full"]
    flat = rebuilt["flat"] = dict(full)
    flat.update({"total_requests": full["requests"], "failed_requests": full["failed_requests"],
                 "error_rate": full["error_rate"], "rps": full["rps"],
                 "tok_s": full["out_tok_per_s"], "total_tok_s": full["total_tok_per_s"],
                 "avg_in_tokens": full["avg_in_tokens"], "avg_out_tokens": full["avg_out_tokens"],
                 "cache_hit_pct": full["kv_cache_hit_pct"], "test_duration_s": full["window_s"],
                 "steady_discard_s": steady["discard_s"], "steady_window_s": steady["window_s"],
                 "steady_requests": steady["requests"], "steady_error_rate": steady["error_rate"],
                 "steady_rps": steady["rps"], "steady_tok_s": steady["tok_s"],
                 "steady_ttft_avg_ms": steady["ttft_avg_ms"], "steady_ttft_p95_ms": steady["ttft_p95_ms"],
                 "steady_lat_p95_ms": steady["lat_p95_ms"], "steady_total_tok_s": steady["total_tok_s"],
                 "steady_cached_tok_total": steady["cached_tok_total"]})
    rebuilt["metrics_all_window"] = full
    rebuilt["flat"]["token_summary_scope"] = "all_window; see steady for 1800s measurement"


def _cache_observation_absent(steady: dict) -> bool:
    """统计窗的所有成功请求都无缓存字段；不可把部分缺失误作整体缺失。"""
    return bool(steady.get("success")
                and steady.get("usage_observed_success") == steady.get("success")
                and steady.get("usage_missing_success") == 0
                and steady.get("cache_usage_observed_success") == 0
                and steady.get("cache_usage_missing_success") == steady.get("success"))


def _same_source_db(path: Path, proof: dict) -> bool:
    """核当前原库与恢复时的一致性快照是否同一文件（拒绝后续修改）。"""
    try:
        return (path.resolve().as_posix() == proof.get("source")
                and sha256(path) == proof.get("source_sha256")
                and path.stat().st_size == proof.get("source_size"))
    except OSError:
        return False


def _single_observation_complete(result: dict) -> bool:
    """不以缓存未知豁免有效窗与全窗的真实完整输入/输出列和缓存字段。"""
    windows = [result.get("steady") or {}, result.get("metrics_all_window") or {}]
    for steady in windows:
        success = steady.get("success")
        if (not isinstance(success, int) or isinstance(success, bool)
                or isinstance(steady.get("usage_observed_success"), bool)
                or isinstance(steady.get("usage_missing_success"), bool)
                or steady.get("usage_observed_success") != success
                or steady.get("usage_missing_success") != 0
                or steady.get("cache_usage_observed_success")
                + steady.get("cache_usage_missing_success") != success):
            return False
        cache_total = steady.get("cached_tok_total")
        hit_pct = steady.get("kv_cache_hit_pct")
        unknown = cache_total is None and hit_pct is None
        if unknown != bool(result.get("cache_evidence_unavailable")):
            return False
        if not unknown and (not isinstance(cache_total, (int, float))
                            or not isinstance(hit_pct, (int, float))):
            return False
    if windows[0].get("raw_t_steady_start") is None:
        return False
    return True


def _raw_all_success_cache_absent(path: Path, complete: dict | None = None) -> bool:
    """原始行数、usage 和缓存均满足条件后才声明 warm 前提未知。"""
    if complete is None:
        raise ValueError("缓存豁免必须先有全窗原始响应审查，禁止凭独立 Token 列豁免")
    if not _cache_observation_absent(complete.get("metrics_all_window") or {}):
        return False
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        count, invalid, input_total, output_total = con.execute(
            "select count(*),sum(case when prompt_tokens is null or prompt_tokens <= 0 "
            "or completion_tokens is null or completion_tokens <= 0 then 1 else 0 end),"
            "sum(prompt_tokens),sum(completion_tokens) "
            "from result where success != 0").fetchone()
        if not count or invalid:
            return False
        full = complete["metrics_all_window"]
        return (count == full["success"] and input_total == full["in_tok_total"]
                and output_total == full["out_tok_total"])
    finally:
        con.close()


def _mark_cache_unavailable(rebuilt: dict) -> bool:
    """仅在全窗与有效窗都证实全部成功响应缺缓存时标记未知。"""
    steady = rebuilt.get("steady") or {}
    full = rebuilt.get("metrics_all_window")
    if not (_cache_observation_absent(steady)
            and _cache_observation_absent(full or {})):
        return False
    rebuilt["cache_evidence_unavailable"] = True
    steady.update({"cached_tok_total": None, "kv_cache_hit_pct": None,
                   "cache_usage_observed": False,
                   "cache_measurement": "原始数据库未落 real_cached_tokens；缓存不可恢复，warm 前提未验证"})
    for summary in (rebuilt.get("flat"), rebuilt.get("metrics_all_window")):
        if summary is not None:
            summary.pop("steady_cached_tok_total", None)
            summary.update({"cached_tok_total": None, "kv_cache_hit_pct": None,
                            "cache_usage_observed": False, "cache_hit_pct": None,
                            "cache_measurement": "原始缓存观测量未落库，禁止以 0 代替缺失"})
    return True


LOG_TIME_FORMAT = "%Y-%m-%d %H:%M:%S%z"


def _log_epoch(value: str) -> float:
    """只读带偏移的原始时间；保留微秒，绝不借用执行恢复的本地时区。"""
    parsed = datetime.strptime(value, LOG_TIME_FORMAT) if " " in value else datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("原始墙钟必须带明确时区偏移")
    return parsed.timestamp()


def _validate_dispatch_evidence(proof: dict, plan: dict, conc: int,
                                raw_db: Path | None = None) -> dict | None:
    """原日志绑定同一 PID 链和同一 SQLite；缺字段的现场不可事后猜造。"""
    try:
        queue, execution, original_db = (proof[key] for key in
                                        ("queue_progress_log", "execution_log", "original_db"))
        root = (Path(plan["outputs_dir"]) / plan["sid"]).resolve()
        if (plan.get("form") != "dataset" or plan.get("runner") != "sweep"
                or int(os.environ.get("TIER_KEY_IDX", "0")) != 0
                or raw_db is None or raw_db != _exact_db(root, plan["sid"], conc)):
            raise ValueError("仅允许本模型本档单 worker 原库")
        scope = plan["sid"].split("-")[1]
        queue_path = root.parent / f"_takeover_progress_{scope}.log"
        logs = [path for path in (root / "logs").glob(f"c{conc}_*.log")
                if re.search(r"^\[tier-context\] event=start ", path.read_text(
                    encoding="utf-8", errors="strict"), re.MULTILINE)]
        if (proof.get("origin_mode") != CLOSED_DISPATCH_SOURCE
                or proof.get("source") != "original_queue_and_execution_logs"
                or proof.get("source_timezone") != "UTC"
                or type(proof.get("t_start")) not in (int, float)
                or proof["t_start"] <= 100_000_000 or raw_db is None
                or original_db.get("source") != raw_db.resolve().as_posix()
                or not _same_source_db(raw_db, original_db)
                or not queue_path.is_file() or len(logs) != 1
                or queue.get("path") != queue_path.name
                or execution.get("path") != logs[0].name
                or sha256(queue_path) != queue.get("sha256")
                or sha256(logs[0]) != execution.get("sha256")):
            mismatch = {"queue_sha": sha256(queue_path) == queue.get("sha256"),
                        "execution_sha": sha256(logs[0]) == execution.get("sha256"),
                        "queue_path": queue.get("path") == queue_path.name,
                        "execution_path": execution.get("path") == logs[0].name,
                        "db_source": original_db.get("source") == raw_db.resolve().as_posix(),
                        "same_db": _same_source_db(raw_db, original_db)}
            raise ValueError("日志身份或文件 SHA 不一致: " + repr(mismatch))
        text = queue_path.read_text(encoding="utf-8", errors="strict")
        marker = re.escape(plan["sid"])
        starts = re.findall(
            rf"^\[(\d{{4}}-\d\d-\d\d \d\d:\d\d:\d\d)\] run {marker} c{conc} start$",
            text, re.MULTILINE)
        finished = re.findall(
            rf"^\[(\d{{4}}-\d\d-\d\d \d\d:\d\d:\d\d)\] run {marker} c{conc} "
            rf"done rc=(-?\d+) wall=(\d+)s$", text, re.MULTILINE)
        dispatcher = re.findall(
            rf"^\[dispatch\] sid={marker} c{conc} dispatcher_pid=(\d+) queue_pid=(\d+)$",
            text, re.MULTILINE)
        if len(starts) != 1 or len(finished) != 1 or len(dispatcher) != 1:
            raise ValueError(f"队列原日志未提供唯一本档进程链 {len(starts)=} {len(finished)=} {len(dispatcher)=}")
        started = _log_epoch(starts[0] + "+0000")
        finish, returncode, wall = finished[0]
        finished_at = _log_epoch(finish + "+0000")
        dispatcher_pid, queue_pid = map(int, dispatcher[0])
        if (queue.get("started_at") != starts[0] or queue.get("finished_at") != finish
                or int(queue.get("returncode", -1)) != int(returncode)
                or int(queue.get("wall_s", -1)) != int(wall)
                or int(queue.get("pid", -1)) != queue_pid
                or int(queue.get("dispatcher_pid", -1)) != dispatcher_pid
                or abs(started + int(wall) - finished_at) > 2):
            raise ValueError("队列原日志时间与派生证明不一致")
        # This header was emitted by tier_runner before the run; an ordinary
        # [tier] line without wall-clock and ancestry is deliberately insufficient.
        execution_text = logs[0].read_text(encoding="utf-8", errors="strict")
        header = re.search(
            rf"^\[tier-context\] event=start sid={marker} conc={conc} "
            rf"model={re.escape(plan['model'])} worker_pid=(\d+) "
            rf"dispatcher_pid=(\d+) queue_pid=(\d+) "
            rf"t_start_unix=([0-9]+(?:\.[0-9]+)?) t_start_iso=(\S+) "
            rf"t_start_monotonic=([0-9]+(?:\.[0-9]+)?)$", execution_text, re.MULTILINE)
        if header is None:
            raise ValueError("执行原日志缺完整的 tier-context 时间/PID/模型头")
        worker_pid, header_dispatch, header_queue = map(int, header.group(1, 2, 3))
        wall = float(header.group(4))
        if (header_dispatch != dispatcher_pid or header_queue != queue_pid
                or worker_pid != int(execution.get("pid", -1))
                or float(execution.get("t_start_unix", -1)) != wall
                or abs(_log_epoch(header.group(5)) - wall) > 0.001
                or float(execution.get("t_start_monotonic", -1)) != float(header.group(6))
                or abs(wall - float(proof["t_start"])) > 5
                or wall < started - 1 or wall > finished_at + 1
                or execution.get("t_start_iso") != header.group(5)):
            raise ValueError("worker 头部与执行证明不一致")
        recorded_db = re.findall(r"^raw_sqlite=(\S+)$", execution_text, re.MULTILINE)
        expected_glob, _ = _worker_layout(root, plan["sid"], conc)
        if (len(recorded_db) != 1
                # 原执行日志来自 Linux，使用 POSIX 路径比较；Windows 离线夹具
                # 不得改变其路径语义，也不由此放宽本档数据库的唯一性要求。
                or PurePosixPath(recorded_db[0]) != PurePosixPath(
                    expected_glob.as_posix()) / "parallel_*" / "benchmark_data.db"
                or raw_db.parent.parent != expected_glob
                or not raw_db.parent.name.startswith("parallel_")):
            raise ValueError("原日志 raw_sqlite 未唯一映射到本档实际库")
        # OOM recovery is supported only when the kernel names the exact
        # original worker; a queue return code alone is not process evidence.
        kernel = execution.get("kernel_observation") or {}
        kernel_files = list(root.parent.glob(kernel.get("name", "/no-such-file")))
        if (len(kernel_files) != 1
                or sha256(kernel_files[0]) != kernel.get("sha256")
                or int(kernel.get("pid", -1)) != worker_pid
                or execution.get("exit_signal") != "SIGKILL"):
            raise ValueError("缺原 worker 的内核 OOM 与退出信号证明")
        kernel_text = kernel_files[0].read_text(encoding="utf-8", errors="strict")
        if not re.search(rf"Out of memory: Killed process {worker_pid} \([^)]*\)", kernel_text):
            raise ValueError("内核记录没有同一 worker PID")
        queue_started = float(proof["wall_runner_started_unix"])
        queue_finished = float(proof["wall_runner_finished_unix"])
        if (not math.isfinite(queue_started) or not math.isfinite(queue_finished)
                or queue_started < started - 1 or queue_started > wall + 1
                or queue_finished < wall - 1 or queue_finished > finished_at + 1):
            raise ValueError("原队列墙钟与 worker 时间证明不一致")
        return {"queue_pid": queue_pid, "dispatcher_pid": dispatcher_pid,
                "worker_pid": worker_pid, "wall_cleanup_required": True,
                "queue_runner_started_unix": queue_started,
                "queue_runner_finished_unix": queue_finished,
                "clock_source": "original_worker_t_start_iso"}
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, AttributeError) as exc:
        if os.environ.get("TESTLAB_RECOVERY_DEBUG") == "1":
            print(f"dispatch proof rejected: {type(exc).__name__}: {exc}", file=sys.stderr)
        return None


WINDOW_METRICS_IGNORED = {"selection", "time_origin", "sample_flag", "dispatch_supply"}
FLAT_DERIVED_KEYS = {
    "total_requests": "requests", "failed_requests": "failed_requests", "error_rate": "error_rate",
    "rps": "rps", "tok_s": "out_tok_per_s", "total_tok_s": "total_tok_per_s",
    "avg_in_tokens": "avg_in_tokens", "avg_out_tokens": "avg_out_tokens",
    "cache_hit_pct": "kv_cache_hit_pct", "test_duration_s": "window_s",
}


def _same_window(actual: dict, expected: dict) -> bool:
    """派生可增加审计说明，不能改变任何重放得到的窗口标量。"""
    if not isinstance(actual, dict):
        return False
    for key, value in expected.items():
        if key in WINDOW_METRICS_IGNORED:
            continue
        observed = actual.get(key)
        if isinstance(value, float):
            if (not isinstance(observed, (int, float)) or isinstance(observed, bool)
                    or not math.isclose(float(observed), value, rel_tol=1e-12, abs_tol=1e-9)):
                return False
        elif observed != value or (
                value is None and key not in actual):
            return False
    return True


def _same_flat(actual: dict, steady: dict, full: dict) -> bool:
    if not isinstance(actual, dict) or actual.get("token_summary_scope") != (
            "all_window; see steady for 1800s measurement"):
        return False
    expected = dict(full)
    expected.update({alias: full[source]
                     for alias, source in FLAT_DERIVED_KEYS.items()})
    expected.update({
        "steady_discard_s": steady["discard_s"], "steady_window_s": steady["window_s"],
        "steady_requests": steady["requests"], "steady_error_rate": steady["error_rate"],
        "steady_rps": steady["rps"], "steady_tok_s": steady["tok_s"],
        "steady_ttft_avg_ms": steady["ttft_avg_ms"], "steady_ttft_p95_ms": steady["ttft_p95_ms"],
        "steady_lat_p95_ms": steady["lat_p95_ms"], "steady_total_tok_s": steady["total_tok_per_s"],
        "steady_cached_tok_total": steady["cached_tok_total"],
        "token_summary_scope": "all_window; see steady for 1800s measurement",
    })
    return all(key in actual and actual[key] == value for key, value in expected.items())


def _validate_closed_dataset_recovery(plan: dict, tier: Path, result: dict) -> bool:
    """来源 SHA 和独立双窗重算均通过，才接受缺正常 JSON 的闭合库派生件。"""
    result_path = tier / (prefix_for(plan) + result_name(plan, int(result["concurrency"])))
    if not _closed_dataset_proof(plan, result) or not _valid_result(
            plan, result, result_path):
        return False
    proof = result["token_recovery"]
    try:
        conc = int(result["concurrency"])
        if (not allowed_concurrency(plan, conc)
                or result.get("status") != "completed_from_closed_original_sqlite"
                or result.get("result_provenance") != (
                    "replayed_from_closed_original_sqlite_not_original_runner_completion")
                or result.get("raw_result_files") is not None
                or int((result.get("multi_key") or {}).get("total_shards") or 1) != 1):
            return False
        db = _exact_db(tier, plan["sid"], conc)
        if not _same_source_db(db, proof["raw_evidence"]):
            return False
        dispatch = proof["dispatch"]
        dispatch_chain = _validate_dispatch_evidence(dispatch, plan, conc, db)
        if dispatch_chain is None:
            return False
        previous_tmp_root = os.environ.get("LIMIT_METRICS_TMP_ROOT")
        tmp = Path(tempfile.mkdtemp(prefix="closed_dataset_verify_", dir=tier))
        try:
            # Independent observers must stream the same immutable source rather
            # than allocate a second ~10 GB database when disk headroom is low.
            os.environ["LIMIT_METRICS_TMP_ROOT"] = str(tmp)
            raw_evidence = proof["raw_evidence"]
            original_identity = db.stat()
            if (proof.get("original_identity") is not None
                    and (original_identity.st_ino != proof["original_identity"]["inode"]
                         or original_identity.st_dev != proof["original_identity"]["device"]
                         or original_identity.st_nlink != 1
                         or original_identity.st_size != proof["original_identity"]["bytes"]
                         or original_identity.st_mtime_ns != proof["original_identity"]["mtime_ns"])):
                return False
            if not _same_source_db(db, raw_evidence):
                return False
            dispatch_supply = _check_raw_dispatch(
                db, int(plan["discard_s"]), int(plan["measure_s"]))
            if dispatch_supply != result.get("dispatch_supply"):
                return False
            slo = get_slo(plan["slo_profile"])
            wall = float(dispatch["t_start"])
            steady = compute_db_metrics(str(db), int(plan["discard_s"]),
                                        int(plan["measure_s"]), slo, wall_t0=wall)
            full = compute_db_metrics(str(db), 0, None, slo, wall_t0=wall)
            if (not steady or not full or steady.get("insufficient_window")
                    or not _same_window(result.get("steady"), steady)
                    or not _same_window(result.get("metrics_all_window"), full)):
                return False
            if result["steady"].get("time_origin") != (
                    "runner_dispatch_log_aligned_to_sqlite_min_start"):
                return False
            for scope, summary in (("steady", result["steady"]),
                                   ("metrics_all_window", result["metrics_all_window"])):
                if (_cache_observation_absent(summary)
                        and (summary.get("cached_tok_total") is not None
                             or summary.get("kv_cache_hit_pct") is not None)):
                    return False
            if not _single_observation_complete(result):
                return False
            # Recompute independently from this source, then prove that the
            # original bytes and identity still match before accepting output.
            if result.get("cache_evidence_unavailable"):
                if (not _raw_all_success_cache_absent(db, result)
                        or not proof.get("cache_evidence_waiver")):
                    return False
            elif not _same_flat(result.get("flat"), result["steady"],
                                result["metrics_all_window"]):
                return False
            expected_scalars = {
                "raw_t_start": steady["raw_t_start"], "raw_t_end": full["raw_t_end"],
                "t_start": steady["t_start"], "t_end": full["t_end"],
                "elapsed_s": full["raw_t_end"] - steady["raw_t_start"],
                "time_origin": "runner_dispatch_log_aligned_to_sqlite_min_start",
                "dispatch": dispatch,
            }
            if any(result.get(key) != value for key, value in expected_scalars.items()):
                return False
            return (readonly_proof(db) == raw_evidence
                    and _same_flat(result.get("flat"), result["steady"],
                                   result["metrics_all_window"]))
        finally:
            for entry in tmp.iterdir():
                if not entry.is_file():
                    raise RuntimeError("复验临时目录含未预期子目录")
                entry.unlink()
            tmp.rmdir()
            if previous_tmp_root is None:
                os.environ.pop("LIMIT_METRICS_TMP_ROOT", None)
            else:
                os.environ["LIMIT_METRICS_TMP_ROOT"] = previous_tmp_root
    except (OSError, sqlite3.Error, RuntimeError, KeyError, TypeError, ValueError):
        return False


def recover(plan: dict, original: dict, result_path: Path, write: bool = False,
            allow_missing_cache: bool = False) -> dict:
    """单进程旧 JSON 的兼容恢复；真实多 worker 档应走 recover_sources。"""
    if original.get("form") != "dataset":
        raise RuntimeError("旧 Agent 审计不做事后 Token 推测补造；应由新执行器产出")
    _identity(plan, original)
    if not str(original.get("status", "")).startswith("completed"):
        raise RuntimeError("当前执行器未正常完成，不恢复活动 SQLite")
    conc = int(original.get("concurrency", -1))
    if result_path.name not in (f"c{conc}.json", f"c{conc}.k0.json"):
        raise RuntimeError("结果文件名称与并发档位不一致")
    tier = (Path(plan["outputs_dir"]) / plan["sid"]).resolve()
    if result_path.parent.resolve() != tier:
        raise RuntimeError("跨模型目录或结果位置不合法")
    if json.loads(result_path.read_text(encoding="utf-8")) != original:
        raise RuntimeError("原始结果在恢复中发生变化")
    if int((original.get("multi_key") or {}).get("total_shards") or 1) != 1:
        raise RuntimeError("多分片须按原始分片登记恢复，禁止猜测路径")
    source = _exact_db(tier, plan["sid"], conc)
    steady_raw = original["steady"]
    # gdput-v1 已同时保存 epoch 展示时间和 SQLite 单调时钟；两者不可混算。
    if (steady_raw.get("time_origin") == "runner_wall_t0_aligned_to_sqlite_min_start"
            and not isinstance(steady_raw.get("raw_t_steady_start"), (int, float))):
        raise RuntimeError("已声明原始时间轴的 dataset 结果缺 raw_t_steady_start")
    raw_steady_start = steady_raw.get("raw_t_steady_start", steady_raw["t_steady_start"])
    tmp = Path(tempfile.mkdtemp(prefix=prefix_for(plan).strip("_") + "_", dir=tier))
    copy_db = tmp / "consistency.db"
    try:
        proof = consistent_copy(source, copy_db)
        _check_raw_window(copy_db, int(plan["discard_s"]), int(plan["measure_s"]),
                          raw_steady_start)
        _check_raw_dispatch(copy_db, int(plan["discard_s"]), int(plan["measure_s"]))
        steady = compute_db_metrics(str(copy_db), int(plan["discard_s"]), int(plan["measure_s"]),
                                    get_slo(plan["slo_profile"]), wall_t0=float(original["t_start"]))
        if not steady or steady.get("insufficient_window"):
            raise RuntimeError("回收后完整稳态窗仍不足")
        rebuilt = copy.deepcopy(original)
        rebuilt["steady"] = steady
        _refresh_flat(rebuilt, steady, compute_db_metrics(
            str(copy_db), 0, None, get_slo(plan["slo_profile"]), wall_t0=float(original["t_start"])))
        rebuilt["cache_evidence_unavailable"] = _raw_all_success_cache_absent(copy_db, rebuilt)
        if rebuilt["cache_evidence_unavailable"] and not allow_missing_cache:
            raise RuntimeError("原始缓存明细整体缺失，必须显式允许缓存前提未知")
        if rebuilt["cache_evidence_unavailable"]:
            _mark_cache_unavailable(rebuilt)
        db_proof = dict(proof)
        rebuilt["token_recovery"] = {"version": "token_v1", **execution_identity(plan),
                                      "original_result_sha256": sha256(result_path),
                                      "original_preserved": True, "raw_evidence": db_proof,
                                      "source": "closed_runner_raw_sqlite"}
        errors = validator.validate(plan, rebuilt)
        if errors:
            raise RuntimeError("重算后完整性仍失败: " + "; ".join(errors))
        _, target = original_and_recovery(plan, conc)
        if write:
            atomic_json(target, rebuilt)
        rebuilt["recovered_result_name"] = target.name
        return rebuilt
    finally:
        copy_db.unlink(missing_ok=True)
        try:
            tmp.rmdir()
        except OSError:
            pass


def recover_sources(plan: dict, conc: int, source_paths: list[Path], write: bool = False) -> dict:
    """按每个真实输出文件恢复共享 SQLite，跨 key/worker 不猜路径、不拼分位。"""
    if plan.get("form") != "dataset" or not source_paths:
        raise RuntimeError("只有存在已完成原始分片的数据集档可恢复")
    tier = (Path(plan["outputs_dir"]) / plan["sid"]).resolve()
    sources, db_paths = [], []
    for path in source_paths:
        if path.parent.resolve() != tier or strip_recovery_prefix(path.name)[1] is not None:
            raise RuntimeError("原始分片必须属于同一模型的同 SID 结果目录")
        result = json.loads(path.read_text(encoding="utf-8"))
        _identity(plan, result)
        if not str(result.get("status", "")).startswith("completed"):
            raise RuntimeError(f"原始分片未完成: {path.name}")
        import re
        match = re.fullmatch(r"c(\d+)\.k(\d+)\.json", path.name)
        if not match:
            raise RuntimeError("分片文件名不符合 c{conc}.k{index}.json")
        actual_conc, index = map(int, match.groups())
        if actual_conc != int(result["concurrency"]):
            raise RuntimeError("分片 JSON 并发与文件名不一致")
        db = _exact_db(tier, plan["sid"], actual_conc, index)
        sources.append((index, path, result, actual_conc))
        db_paths.append(db)
    sources.sort(key=lambda row: row[0])
    st_parts = [row[2]["steady"] for row in sources]
    raw_steady_starts = []
    for index, st in enumerate(st_parts):
        if st.get("time_origin") == "runner_wall_t0_aligned_to_sqlite_min_start":
            if not isinstance(st.get("raw_t_steady_start"), (int, float)):
                raise RuntimeError("已声明原始时间轴的分片缺 raw_t_steady_start")
        elif any("time_origin" in other for other in st_parts):
            raise RuntimeError("分片的 epoch/单调时钟合同混用，不能猜测合并")
        raw_steady_starts.append(st.get("raw_t_steady_start", st["t_steady_start"]))
    db_paths = [_exact_db(tier, plan["sid"], row[3], row[0]) for row in sources]
    if [row[0] for row in sources] != list(range(len(sources))):
        raise RuntimeError("原始分片索引缺失或不连续，不能冒充完整并发")
    if sum(row[3] for row in sources) != conc:
        raise RuntimeError("原始分片并发之和不等于目标并发")
    if len({id(db) for db in db_paths}) != len(db_paths) or len(set(db_paths)) != len(db_paths):
        raise RuntimeError("多个分片映射到同一 SQLite，拒绝重复累计")
    for st in st_parts:
        for key in ("t_steady_start", "t_steady_end", "discard_s", "measure_s"):
            if st.get(key) is None:
                raise RuntimeError("分片原始结果缺有效窗元数据")
        if abs(float(st["t_steady_end"]) - float(st["t_steady_start"])) < int(plan["measure_s"]) - 5:
            raise RuntimeError("分片有效窗不足")
    shared_discard = max(raw_steady_starts)
    global_start = min(shared_discard - int(plan["discard_s"]),
                       min(value - int(plan["discard_s"]) for value in raw_steady_starts))
    # 用 JSON 各自 raw_t_start 校验，而非误拿 epoch 去减 SQLite monotonic。
    tmp = Path(tempfile.mkdtemp(prefix="token_sources_", dir=tier))
    aggregate_db = tmp / "all_rows.db"
    con = None
    proof = []
    try:
        for i, (index, path, result, actual_conc) in enumerate(sources):
            copy_db = tmp / f"source_{index}.db"
            item = consistent_copy(db_paths[i], copy_db)
            item["result_sha256"] = sha256(path)
            item["result_file"] = path.name
            item["actual_concurrency"] = actual_conc
            item["proof_status"] = "consistent_snapshot_replay"
            proof.append(item)
            _check_raw_window(copy_db, int(plan["discard_s"]), int(plan["measure_s"]),
                              raw_steady_starts[i])
        con = sqlite3.connect(aggregate_db)
        for i in range(len(sources)):
            con.execute("attach database ? as src", (str(tmp / f"source_{i}.db"),))
            if i == 0:
                con.execute("create table result as select * from src.result where 0")
            con.execute("insert into result select * from src.result")
            con.commit()
            con.execute("detach database src")
        con.commit()
    finally:
        if con is not None:
            con.close()
    raw_starts = [float(value) - int(plan["discard_s"]) for value in raw_steady_starts]
    if max(raw_starts) - min(raw_starts) > 5:
        raise RuntimeError("原始分片起点偏差超过 5 秒")
    shared_discard -= global_start
    wall_t0 = min(float(row[2]["t_start"]) for row in sources)
    # 重新以合并库最早原始记录 t0 作锚点，防止非整秒偏移影响窗口选择。
    con = sqlite3.connect(f"file:{aggregate_db.as_posix()}?mode=ro", uri=True)
    try:
        raw_t0 = con.execute("select min(start_time) from result").fetchone()[0]
    finally:
        con.close()
    if raw_t0 is None:
        raise RuntimeError("合并原始库为空")
    shared_discard += global_start - raw_t0
    steady = compute_db_metrics(str(aggregate_db), shared_discard, int(plan["measure_s"]),
                                get_slo(plan["slo_profile"]), wall_t0=wall_t0)
    if not steady or steady.get("insufficient_window"):
        raise RuntimeError("原始合并不足以形成完整共同有效窗")
    full = compute_db_metrics(str(aggregate_db), 0, None, get_slo(plan["slo_profile"]), wall_t0=wall_t0)
    if not full:
        raise RuntimeError("原始全窗合并为空")
    steady.update({"selection": "all_actual_source_rows_in_common_window",
                   "time_origin": "runner_wall_t0_aligned_to_sqlite_min_start"})
    rebuilt = {"sid": plan["sid"], "model": plan["model"],
               "concurrency": conc, "concurrency_contract": validator.result_contract(plan),
               "status": "completed", "form": "dataset", "slo_profile": plan["slo_profile"],
               "t_start": wall_t0, "discard_s": int(plan["discard_s"]), "measure_s": int(plan["measure_s"]),
               "duration_planned": sum(int(s[2].get("duration_planned") or 0) for s in sources) // len(sources),
               "steady": steady, "shard_provenance": PROVENANCE,
               "multi_key": {"total_shards": len(sources), "ok_shards": len(sources),
                             "shards": len(sources), "key_count": len(plan.get("api_keys") or []),
                             "termination_mode": "source_evidence_all_completed"},
               "raw_result_files": [s[1].name for s in sources]}
    _refresh_flat(rebuilt, steady, full)
    # 单 worker 必须沿用单源合同，不能把一份输入包装为已合并的多 worker 聚合。
    # 真实多 worker 统一走下方的来源清单与逐分片 SHA 绑定。
    if len(sources) == 1:
        raise RuntimeError("单 worker 使用原始身份保留的 SQLite 恢复，禁止冒充聚合结果")
    cache_absent = _raw_all_success_cache_absent(aggregate_db, rebuilt)
    if cache_absent:
        _mark_cache_unavailable(rebuilt)
    elif any((summary.get("cache_usage_observed_success") or 0) > 0
             for summary in (steady, full)):
        # 部分缓存观测本身就是真实指标；稳定版以 0 补足其余缺失项的数量口径不变。
        _refresh_flat(rebuilt, steady, full)
    rebuilt["steady"]["raw_evidence_db_files"] = [str(p) for p in db_paths]
    rebuilt["raw_wall_t_start"] = wall_t0
    direct, target = original_and_recovery(plan, conc)
    rebuilt["token_recovery"] = {"version": "token_v1", "original_preserved": True,
                                  "raw_evidence": {"sources": proof},
                                  "source": "closed_actual_source_results_and_consistent_sqlite"}
    if direct.is_file():
        existing = json.loads(direct.read_text(encoding="utf-8"))
        _identity(plan, existing)
        if ((existing.get("multi_key") or {}).get("concurrency_parts") != [row[3] for row in sources]
                or existing.get("raw_result_files") != [row[1].name for row in sources]
                or not _valid_result(plan, existing)
                or (existing.get("steady") or {}).get("raw_t_steady_start") != steady.get("raw_t_steady_start")):
            raise RuntimeError("同目标 canonical 的来源或窗口不一致，拒绝覆盖")
        # 原 common window 仍是唯一真相：若同库计算重放数值不一致，立即停下核验，
        # 而非悄悄改写已完成聚合。
        for key in ("requests", "success", "in_tok_total", "out_tok_total",
                    "goodput_slo_requests", "goodput_slo_input_tokens", "goodput_slo_output_tokens"):
            if existing["steady"].get(key) != steady.get(key):
                raise RuntimeError(f"canonical 共同窗回放不一致: {key}")
        rebuilt = copy.deepcopy(existing)
        _mark_cache_unavailable(rebuilt)
        rebuilt["token_recovery"] = {
            "version": "token_v1", "original_preserved": True,
            "source": "closed_actual_source_results_and_consistent_sqlite",
            "original_result_sha256": sha256(direct),
            "raw_evidence": {"sources": proof},
        }
        errors = validator.validate(plan, rebuilt)
        if errors:
            raise RuntimeError("canonical 保留重放完整性失败: " + "; ".join(errors))
        if write:
            atomic_json(target, rebuilt)
        rebuilt["recovered_result_name"] = target.name
        for path in tmp.glob("*.db"):
            path.unlink(missing_ok=True)
        tmp.rmdir()
        return rebuilt
    errors = validator.validate(plan, rebuilt)
    if errors:
        raise RuntimeError("原始合并完整性校验失败: " + "; ".join(errors))
    if write:
        atomic_json(target, rebuilt)
    rebuilt["recovered_result_name"] = target.name
    for path in tmp.glob("*.db"):
        path.unlink(missing_ok=True)
    aggregate_db.unlink(missing_ok=True)
    try:
        tmp.rmdir()
    except OSError:
        pass
    return rebuilt


def _valid_time_origin(result: dict, plan: dict | None = None,
                       original_path: Path | None = None) -> bool:
    st = result.get("steady") or {}
    t0 = result.get("t_start")
    if result.get("form") == "agent":
        return isinstance(t0, (int, float)) and t0 > 100_000_000 and isinstance(st.get("t_steady_start"), (int, float))
    raw = st.get("raw_t_steady_start")
    if raw is None:
        return False
    if st.get("time_origin") == "runner_dispatch_log_aligned_to_sqlite_min_start":
        if (not isinstance(t0, (int, float)) or t0 <= 100_000_000
                or not isinstance(st.get("t_steady_start"), (int, float))
                or st["t_steady_start"] <= 100_000_000
                or not isinstance(raw, (int, float))):
            return False
        if ((result.get("token_recovery") or {}).get("source")
                != CLOSED_DATASET_SOURCE):
            return False
        # Generic validation only asserts that the original-log evidence is
        # structurally present. Full model/PID/log-SHA/db-SHA verification has
        # the plan and source path in _validate_closed_dataset_recovery().
        proof = result.get("token_recovery") or {}
        dispatch = proof.get("dispatch") or {}
        required = {"t_start", "origin_mode", "queue_progress_log",
                    "execution_log", "original_db"}
        return (required <= set(dispatch)
                and dispatch.get("origin_mode") == CLOSED_DISPATCH_SOURCE
                and result.get("dispatch") == dispatch
                and original_path is not None
                and original_path.name == prefix_for(plan) + result_name(plan, int(result["concurrency"])))
    return (isinstance(t0, (int, float)) and t0 > 100_000_000
            and st.get("time_origin") == "runner_wall_t0_aligned_to_sqlite_min_start"
            and isinstance(st.get("t_steady_start"), (int, float)) and st["t_steady_start"] > 100_000_000
            and isinstance(raw, (int, float)))


def recovery_path(plan: dict, original_path: Path) -> Path:
    name, source_prefix = strip_recovery_prefix(original_path.name)
    if source_prefix is not None and source_prefix != prefix_for(plan):
        raise RuntimeError("恢复文件版本与计划统计合同不一致")
    stem = name.removeprefix("agent_c").removeprefix("c").removesuffix(".json").split(".k", 1)[0]
    if not stem.isdigit():
        raise RuntimeError("结果文件名称不是可恢复的并发档位")
    canonical = result_name(plan, int(stem))
    shard_pattern = r"c\d+\.k\d+\.json" if not name.startswith("agent_") else r"agent_c\d+\.k\d+\.json"
    import re
    if name != canonical and re.fullmatch(shard_pattern, name) is None:
        raise RuntimeError("原始结果文件名与本轮并发合同不符")
    return original_path.with_name(prefix_for(plan) + canonical)


def replay_closed_dataset_result(plan: dict, conc: int, wall_t0: float | None = None,
                                 dispatch: dict | None = None,
                                 allow_missing_cache: bool = False,
                                 write: bool = False) -> dict:
    """只读闭合原库的派生恢复；活动检测与锁由外层队列负责。"""
    if plan.get("form") != "dataset" or plan.get("runner") != "sweep":
        raise RuntimeError("仅数据集单 worker 闭合原库允许本恢复")
    conc = int(conc)
    tier = (Path(plan["outputs_dir"]) / plan["sid"]).resolve()
    direct, target = original_and_recovery(plan, conc)
    if direct.is_file() or (tier / f"c{conc}.k0.json").is_file():
        raise RuntimeError("已有正常结果文件，禁止走缺 JSON 的原库派生路径")
    if target.is_file():
        valid, stored = validate_recovered(plan, target)
        if not valid:
            raise RuntimeError("已有本档派生件未通过原库 SHA 回验")
        return stored
    db = _exact_db(tier, plan["sid"], conc)
    previous_tmp_root = os.environ.get("LIMIT_METRICS_TMP_ROOT")
    tmp = Path(tempfile.mkdtemp(prefix="closed_dataset_", dir=tier))
    try:
        # Only compact disk-backed metric aggregates, not a same-size copy.
        os.environ["LIMIT_METRICS_TMP_ROOT"] = str(tmp)
        proof = readonly_proof(db)
        dispatch_supply = _check_raw_dispatch(
            db, int(plan["discard_s"]), int(plan["measure_s"]))
        read = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
        try:
            raw_t0, raw_end = read.execute(
                "select min(start_time),max(completed_time) from result"
            ).fetchone()
            unfinished = read.execute(
                "select count(*) from result where completed_time is null").fetchone()[0]
        finally:
            read.close()
        if raw_t0 is None or raw_end is None or unfinished:
            raise RuntimeError("原始库没有完整闭合的有效时间轴")
        if raw_end < raw_t0 + int(plan["discard_s"]) + int(plan["measure_s"]) - 5:
            raise RuntimeError("原始 SQLite 没有完整预热及 1800 秒固定窗")
        slo = get_slo(plan["slo_profile"])
        if dispatch is None or not _validate_dispatch_evidence(dispatch, plan, conc, db):
            raise RuntimeError("原库恢复必须绑定原始队列、执行 PID、原库与内核 OOM 日志，不得猜墙钟")
        provenance_t0 = dispatch["t_start"]
        wall = provenance_t0 if wall_t0 is None else float(wall_t0)
        if abs(provenance_t0 - wall) > 5:
            raise RuntimeError("执行日志时间与队列原始启动时间不一致")
        steady = compute_db_metrics(str(db), int(plan["discard_s"]), int(plan["measure_s"]),
                                    slo, wall_t0=wall)
        if not steady or steady.get("insufficient_window"):
            raise RuntimeError("原库无法形成完整固定有效窗")
        full = compute_db_metrics(str(db), 0, None, slo, wall_t0=wall)
        result = {
            "sid": plan["sid"], "concurrency": conc, "form": "dataset",
            "status": "completed_from_closed_original_sqlite",
            "result_provenance": "replayed_from_closed_original_sqlite_not_original_runner_completion",
            "concurrency_contract": validator.result_contract(plan),
            "t_start": steady["t_start"], "t_end": full["t_end"],
            "raw_t_start": raw_t0, "raw_t_end": raw_end,
            "elapsed_s": raw_end - raw_t0,
            "duration_planned": int(plan["discard_s"]) + int(plan["measure_s"]),
            "discard_s": int(plan["discard_s"]), "measure_s": int(plan["measure_s"]),
            "slo_profile": plan["slo_profile"], "cache_state": plan.get("cache_state"),
            "steady": steady, "dispatch_supply": dispatch_supply,
            "token_recovery": {"version": "token_v1", "source": CLOSED_DATASET_SOURCE,
                               "original_preserved": True, "raw_evidence": proof,
                               "original_db": dict(proof)},
            "multi_key": {"total_shards": 1, "ok_shards": 1, "shards": 1},
        }
        _refresh_flat(result, steady, full)
        if not allowed_concurrency(plan, conc):
            raise RuntimeError("目标并发不在本模型既定计划中")
        if dispatch is not None:
            result["time_origin"] = "runner_dispatch_log_aligned_to_sqlite_min_start"
            result["steady"]["time_origin"] = result["time_origin"]
            result["dispatch"] = dispatch
            result["token_recovery"]["dispatch"] = dispatch
            result["token_recovery"]["wall_clock_origin_recoverable"] = True
        else:
            raise RuntimeError("缺少原始日志映射，不得伪造单调时钟到 epoch 的换算")
        cache_absent = _raw_all_success_cache_absent(db, result)
        result["cache_evidence_unavailable"] = cache_absent
        if not _mark_cache_unavailable(result) and any(
                summary.get("cache_usage_missing_success") for summary in (steady, full)):
            raise RuntimeError("原始成功响应存在部分缓存缺失，拒绝把缓存填零或申请整体缺失豁免")
        if result.get("cache_evidence_unavailable"):
            if not allow_missing_cache:
                raise RuntimeError("缓存全缺时必须显式允许 warm 前提未知")
            result["token_recovery"]["cache_evidence_waiver"] = (
                "raw_usage_columns_verified; raw_cache_observation_absent; warm_precondition_unknown")
        if not _valid_result(plan, result, target):
            raise RuntimeError("闭合原库派生结果未通过正式完整性合同")
        if readonly_proof(db) != proof:
            raise RuntimeError("原库在独立重算后 SHA 或身份变化")
        if write:
            atomic_json(target, result)
        result["recovered_result_name"] = target.name
        return result
    finally:
        for entry in tmp.iterdir():
            if not entry.is_file():
                raise RuntimeError("恢复临时目录含未预期子目录")
            entry.unlink()
        tmp.rmdir()
        if previous_tmp_root is None:
            os.environ.pop("LIMIT_METRICS_TMP_ROOT", None)
        else:
            os.environ["LIMIT_METRICS_TMP_ROOT"] = previous_tmp_root


def _closed_dataset_proof(plan: dict, recovered: dict) -> bool:
    """结构、身份和双库证据一致；后续统一入口核验原 PID、日志和原库。"""
    proof = recovered.get("token_recovery") or {}
    if proof.get("source") != CLOSED_DATASET_SOURCE:
        return False
    origin = (recovered.get("steady") or {}).get("time_origin")
    raw = proof.get("raw_evidence") or {}
    dispatch = proof.get("dispatch") or {}
    original_db = dispatch.get("original_db") or {}
    return (isinstance(raw.get("source_sha256"), str)
            and origin == "runner_dispatch_log_aligned_to_sqlite_min_start"
            and recovered.get("dispatch") == dispatch
            and recovered.get("time_origin") == origin
            and proof.get("wall_clock_origin_recoverable") is True
            and bool(proof.get("original_preserved"))
            and isinstance(proof.get("original_db"), dict)
            and all(original_db.get(key) == raw.get(key)
                    for key in ("source", "source_sha256", "source_size"))
            and bool(dispatch.get("queue_progress_log"))
            and bool(dispatch.get("execution_log")))


def _valid_result(plan: dict, result: dict,
                  original_path: Path | None = None) -> bool:
    _identity(plan, result)
    errors = validator.validate(plan, result)
    # cache_usage_observed 表示 usage 已采集，不表示缓存字段存在。新执行器
    # 已经给出全成功 usage 及全缺缓存的计数时，无须再次复制整库计算。
    steady = result.get("steady") or {}
    complete_cache_absence = (
        _cache_observation_absent(steady)
        and steady.get("cache_usage_observed_success") == 0
        and steady.get("cached_tok_total") is None
        and steady.get("kv_cache_hit_pct") is None)
    only_cache_marker = errors == ["缺输入/输出 Token 计量字段: cached_tok_total"]
    # 部分缓存缺失、伪造0值以及其它统计错误不得借本快速路径放行。
    return (_valid_time_origin(result, plan, original_path)
            and ((only_cache_marker and complete_cache_absence) or not errors))


def _valid_result_at(plan: dict, result: dict, original_path: Path | None = None) -> bool:
    return (_valid_result(plan, result, original_path)
            and _valid_agent_audit(plan, result, original_path))


def _valid_single_recovery(plan: dict, original_path: Path, original: dict,
                           recovered: dict) -> bool:
    provenance = recovered.get("token_recovery") or {}
    if provenance.get("source") != "closed_runner_raw_sqlite":
        return False
    if (original.get("token_recovery")
            or int(original.get("multi_key", {}).get("total_shards") or 1) != 1
            or recovered.get("raw_result_files") not in (None, [original_path.name])):
        return False
    raw = provenance.get("raw_evidence") or {}
    if "raw_evidence" not in provenance and original_path.name != f"c{original['concurrency']}.k0.json":
        return False
    if raw.get("sources"):
        return False
    try:
        source_db = _exact_db(original_path.parent, plan["sid"], int(original["concurrency"]))
        if not _same_source_db(source_db, raw) or not _single_observation_complete(recovered):
            return False
    except (OSError, RuntimeError):
        return False
    return (original_path.name in (f"c{original['concurrency']}.json", f"c{original['concurrency']}.k0.json")
            and recovered.get("concurrency") == original["concurrency"]
            and provenance.get("original_result_sha256") == sha256(original_path)
            and _valid_result(plan, recovered))


def _valid_mapped_aggregate_recovery(plan: dict, original_path: Path,
                                     original: dict, recovered: dict) -> bool:
    """已完整聚合只新增来源证明，不改变原始运行指标与原件字节。"""
    provenance = recovered.get("token_recovery") or {}
    multi = original.get("multi_key") or {}
    if (provenance.get("source") != "closed_mapped_canonical_evidence_v1"
            or not (isinstance(original.get("raw_result_files"), list)
                    and isinstance(multi.get("concurrency_parts"), list)
                    and sum(multi["concurrency_parts"]) == original.get("concurrency"))
            or provenance.get("original_result_sha256") != sha256(original_path)
            or {key: value for key, value in recovered.items() if key != "token_recovery"} != original):
        return False
    sources = provenance.get("raw_evidence", {}).get("sources", [])
    names = original["raw_result_files"]
    if (len(names) < 2 or len(sources) != len(names)
            or any(name != f"c{pc}.k{i}.json"
                   for i, (pc, name) in enumerate(zip(multi["concurrency_parts"], names)))):
        return False
    for index, (name, proof) in enumerate(zip(names, sources)):
        path = original_path.parent / name
        if (not path.is_file() or proof.get("result_file") != name
                or proof.get("result_sha256") != sha256(path)):
            return False
        shard = json.loads(path.read_text(encoding="utf-8"))
        _identity(plan, shard)
        if int(shard.get("concurrency", -1)) != int(multi["concurrency_parts"][index]):
            return False
    return _valid_result(plan, recovered)


def _valid_aggregate_recovery(plan: dict, tier: Path, recovered: dict) -> bool:
    if (recovered.get("token_recovery", {}).get("source")
            != "closed_actual_source_results_and_consistent_sqlite"
            or not _valid_result(plan, recovered)):
        return False
    sources = recovered["token_recovery"].get("raw_evidence", {}).get("sources", [])
    raw_names = recovered.get("raw_result_files") or []
    if (int(recovered.get("multi_key", {}).get("total_shards") or 0) < 2
            or len(sources) != len(raw_names) or len(set(raw_names)) != len(sources)
            or any(Path(name).name != name for name in raw_names)):
        return False
    for source in sources:
        name = source.get("result_file")
        if (not isinstance(name, str) or Path(name).name != name or name not in raw_names):
            return False
        path = tier / name
        if not path.is_file() or sha256(path) != source.get("result_sha256"):
            return False
        source_result = json.loads(path.read_text(encoding="utf-8"))
        _identity(plan, source_result)
        shard_conc, shard_index = map(int, __import__("re").fullmatch(
            r"c(\d+)\.k(\d+)\.json", name).groups())
        if int(source_result.get("concurrency", -1)) != shard_conc:
            return False
        shard_index = int(__import__("re").fullmatch(r"c(\d+)\.k(\d+)\.json", name).group(2))
        if "source" not in source:
            continue  # 旧映射聚合只承诺原 JSON SHA，不冒称具备 SQLite 快照证明。
        try:
            db = _exact_db(tier, plan["sid"], shard_conc, shard_index)
        except RuntimeError:
            return False
        if not _same_source_db(db, source) or source.get("proof_status") != "consistent_snapshot_replay":
            return False
    return True


def validate_recovered(plan: dict, original_path: Path) -> tuple[bool, dict | None]:
    """CLI 的无效证据判 False；文件损坏和调用方错误保留明确异常。"""
    tier = (Path(plan["outputs_dir"]) / plan["sid"]).resolve()
    if not original_path.is_file() or original_path.parent.resolve() != tier:
        return False, None
    original = json.loads(original_path.read_text(encoding="utf-8"))
    _identity(plan, original)
    import re
    result_name, result_prefix = strip_recovery_prefix(original_path.name)
    if result_prefix is not None and result_prefix != prefix_for(plan):
        return False, None
    match = re.fullmatch(r"(agent_)?c(\d+)(?:\.k(\d+))?\.json", result_name)
    if not match or int(original.get("concurrency", -1)) != int(match[2]):
        return False, None
    out = recovery_path(plan, original_path)
    provenance = original.get("token_recovery") or {}
    prefix = prefix_for(plan)
    if result_prefix is not None:
        out = original_path.with_name(result_name)
        source = provenance.get("source")
        if source == "closed_actual_source_results_and_consistent_sqlite":
            valid = _valid_aggregate_recovery(plan, tier, original)
        elif source == CLOSED_DATASET_SOURCE:
            valid = _validate_closed_dataset_recovery(plan, tier, original)
        else:
            if source == "closed_mapped_canonical_evidence_v1":
                if not out.is_file():
                    return False, original
                original_bytes = out.read_bytes()
                original_data = json.loads(original_bytes)
            else:
                # 单个 worker的管理恢复件不能复制成 canonical 原始文件。
                # canonical 若已存在，必须是真实多 worker 原件，不能按此分支猜测。
                single_source = next((source_path for source_path in
                                      (out, out.with_name(out.stem + ".k0.json"))
                                      if source_path.is_file()), None)
                if ((source != "closed_runner_raw_sqlite" or single_source is None)
                        or len([source_path for source_path in
                                (out, out.with_name(out.stem + ".k0.json"))
                                if source_path.is_file()]) != 1):
                    return False, original
                original_bytes = single_source.read_bytes()
                original_data = json.loads(original_bytes)
            if provenance.get("original_result_sha256") != hashlib.sha256(original_bytes).hexdigest():
                return False, original
            _identity(plan, original_data)
            valid = (_valid_mapped_aggregate_recovery(plan, out, original_data, original)
                     if source == "closed_mapped_canonical_evidence_v1"
                     else _valid_single_recovery(plan, single_source, original_data, original))
        return valid, original if valid else None
    if plan.get("form") == "agent":
        if original.get("token_recovery") or original_path.name != f"agent_c{original['concurrency']}.json":
            return False, None
        valid = _valid_result_at(plan, original, original_path)
        return valid, original if valid else None
    if (int(original.get("multi_key", {}).get("total_shards") or 1) > 1
            and _valid_result(plan, original, original_path)):
        return True, original
    valid = []
    candidates = [out] if out.is_file() else sorted(tier.glob(prefix + "*.json"))
    for candidate in candidates:
        recovered = json.loads(candidate.read_text(encoding="utf-8"))
        result_identity = result_name
        match = re.fullmatch(r"(agent_)?c(\d+)(?:\.k(\d+))?\.json",
                             candidate.name[len(prefix):])
        if not match or int(recovered.get("concurrency", -1)) != int(match[2]):
            continue
        if (int(recovered.get("multi_key", {}).get("total_shards") or 1) == 1
                and int(recovered["concurrency"]) != int(original["concurrency"])):
            # 同 SID 的其他并发档恢复件不得参与本档身份与完整性判断。
            continue
        source = recovered.get("token_recovery", {}).get("source")
        if source == "closed_mapped_canonical_evidence_v1":
            if not _valid_mapped_aggregate_recovery(plan, original_path, original, recovered):
                continue
        if source == "closed_actual_source_results_and_consistent_sqlite":
            if original_path.name not in (recovered.get("raw_result_files") or []):
                continue
        elif (source not in ("closed_mapped_canonical_evidence_v1", CLOSED_DATASET_SOURCE)
              and recovered.get("token_recovery", {}).get("original_result_sha256")
              != sha256(original_path)):
            continue
        _identity(plan, recovered)
        ok = (_valid_mapped_aggregate_recovery(plan, original_path, original, recovered)
              if source == "closed_mapped_canonical_evidence_v1"
              else _valid_aggregate_recovery(plan, tier, recovered)
              if source == "closed_actual_source_results_and_consistent_sqlite"
              else _validate_closed_dataset_recovery(plan, tier, recovered)
              if source == CLOSED_DATASET_SOURCE
              else _valid_single_recovery(plan, original_path, original, recovered))
        if ok and (original_path == candidate
                   or source == "closed_mapped_canonical_evidence_v1"
                   or original_path.name in (recovered.get("raw_result_files") or [])
                   or recovered["token_recovery"].get("original_result_sha256") == sha256(original_path)):
            valid.append(recovered)
    return len(valid) == 1, valid[0] if len(valid) == 1 else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("plan", type=Path)
    ap.add_argument("result", type=Path)
    ap.add_argument("result_root", type=Path, nargs="?")
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--verify-existing", action="store_true")
    args = ap.parse_args()
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    if args.result_root is not None:
        expected = (args.result_root / plan.get("sid", "") / args.result.name).resolve()
        if expected != args.result.resolve():
            print(json.dumps({"valid": False, "error": "结果不属于指定公共结果根下的模型 SID 目录"}))
            return 1
    if args.verify_existing:
        ok, result = validate_recovered(plan, args.result)
        print(json.dumps({"valid": ok, "sid": plan.get("sid"),
                          "concurrency": (result or {}).get("concurrency")}, ensure_ascii=False))
        return 0 if ok else 1
    original = json.loads(args.result.read_text(encoding="utf-8"))
    rebuilt = recover(plan, original, args.result, args.write)
    print(json.dumps({"valid": True, "recovered_result_name": rebuilt["recovered_result_name"],
                      "steady": rebuilt["steady"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
