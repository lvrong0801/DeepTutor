# -*- coding: utf-8 -*-
"""闭环多轮 Agent 压测执行器。

仅模型调用是真实请求；工具上下文是显式标记的合成输入，未执行外部工具。
逐请求审计保存响应哈希/长度/usage/错误，抽存首个 worker 会话完整报文与响应。
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import hashlib
import json
import os
import random
import socket
import sqlite3
import statistics
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request

for _key in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy"):
    os.environ.pop(_key, None)
os.environ["NO_PROXY"] = os.environ["no_proxy"] = "*"
RESULT_PREFIX = "AGENT_RESULT_JSON::"
_LOCK = threading.Lock()
_AUDIT = {"con": None}


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


REQUEST_SQL = "insert into request_trace values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
REQUEST_COLUMNS = ("ts", "worker", "session_id", "turn", "relative_s", "prompt_tokens",
                   "completion_tokens", "cached_tokens", "ttft_ms", "lat_ms", "error",
                   "http_status", "error_detail", "finish_reason", "content_chars",
                   "response_sha256", "history_verified", "request_audit", "response_audit",
                   "trace_audit", "itl_ms", "usage_observed", "cache_usage_observed")
def audit_plan_contract(plan, concurrency=None):
    sanitized = {key: value for key, value in plan.items()
                 if key not in ("api_key", "api_keys", "api_keys_all")}
    raw = json.dumps(sanitized, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return sanitized, hashlib.sha256(raw).hexdigest()


DEFAULT_AGENT_SLO = {"ttft_p99_ms": 1500, "tpot_p99_ms": 30,
                     "e2e_p95_ms": 60000}
# 已闭合旧执行只使用这两个默认阈值；只能由原库元数据恢复到该旧合同。
LEGACY_EXECUTION_SLO = {"tpot_p99_ms": 30, "e2e_p95_ms": 60000}


def recovery_plan_from_audit(path, plan):
    """仅对计划中缺省的 SLO 恢复执行时默认值；原计划身份和 SHA 必须一致。"""
    import copy
    metadata = _read_audit_metadata(path)
    original = json.loads(metadata["plan"])
    supplied, _ = audit_plan_contract(plan)
    has_explicit_slo = "slo_limits" in plan
    comparable = dict(supplied)
    original_comparable = dict(original)
    if not has_explicit_slo:
        comparable.pop("slo_limits", None)
        original_comparable.pop("slo_limits", None)
    if comparable != original_comparable:
        raise RuntimeError("Agent 恢复计划与原审计计划身份不符")
    replay_plan = copy.deepcopy(plan)
    if not has_explicit_slo:
        replay_plan["slo_limits"] = copy.deepcopy(
            original.get("slo_limits", LEGACY_EXECUTION_SLO))
    replay_sanitized, replay_sha = audit_plan_contract(replay_plan)
    if (original != replay_sanitized or metadata["plan_sha256"] != replay_sha
            or json.loads(metadata["slo_limits"]) != replay_plan["slo_limits"]):
        raise RuntimeError("Agent 原审计 SLO/计划 SHA 不允许恢复推断")
    return replay_plan


def _read_audit_plan(path):
    """读取同库计划锚点；Token/SLO 审计必须与执行时真实计划一致。"""
    con = sqlite3.connect(f"file:{os.path.abspath(path)}?mode=ro", uri=True)
    try:
        return dict(con.execute("select key,value from audit_meta"))
    finally:
        con.close()


AUDIT_META_KEYS = frozenset({"t_start", "warmup_s", "measure_s", "slo_limits", "audit_contract",
                             "plan_sha256", "plan", "sid", "model", "concurrency", "duration"})


def _read_audit_metadata(path):
    return _read_audit_plan(path)


TASK_COLUMNS = ("task_started_ts", "task_finished_ts", "worker", "session_id", "planned_turns",
                "calls", "complete", "errors", "prompt_tokens", "completion_tokens",
                "cached_tokens", "usage_complete", "cache_usage_complete", "goodput_requests",
                "task_e2e_ms", "goodput_task")


def _record_success(b, row):
    """审计重放统一走执行器的原始请求规则，避免两套 SLO/Token 口径分叉。"""
    return _request_record(b, row)


def _record_task(b, task):
    """任务 Token 用真实调用总和；goodput/技术成功数独立统计。"""
    tokens = task["tokens"]
    _add_session_result(b, task["complete"] and task["calls"] == task["planned_turns"],
                        task["errors"], task["task_e2e_ms"],
                        task["planned_turns"], task["calls"], tokens)
    if task["goodput_task"]:
        b["goodput_tasks"] += 1
        for field, suffix in (("usage_complete", "usage_complete"),
                              ("cache_usage_complete", "cache_usage_complete")):
            b["goodput_task_" + suffix].append(tokens[field])
        for key in ("in", "out", "cached"):
            b["goodput_task_" + key + "_tok"].append(tokens[key])
    b["tasks"].append(task)


def _apply_task(stats, steady, row, t_start, warmup, steady_end=None):
    """全窗不丢尾部已完成任务；有效窗必须任务整条包含。"""
    _record_task(stats, row)
    if row["task_started"] >= t_start + warmup and (steady_end is not None and row["task_finished"] < steady_end):
        _record_task(steady, row)
    return row


def slo_limit(slo, key, default):
    value = slo.get(key)
    return float(default if value is None else value)


def task_e2e_limit(slo):
    """任务 E2E 有默认上限；请求 E2E 未配置时才保持不限制。"""
    return slo_limit(slo, "e2e_p95_ms", 60000.0)


def percentile(values, p, default=0.0):
    if not values:
        return default
    v = sorted(values)
    return v[max(0, min(len(v) - 1, int(len(v) * p)))]


def health(url, key, model, timeout=20):
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": "ping"}],
                       "max_tokens": 1}).encode()
    for _ in range(3):
        req = urllib.request.Request(url, data=body, headers={
            "Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(2)
    return False


def stream_chat(url, key, model, messages, max_tokens, timeout=180):
    result = {"ttft_ms": None, "lat_ms": None, "in_tok": 0, "out_tok": 0,
              "cached_tok": 0, "cache_usage_observed": False, "itl_ms": None,
              "error": None, "error_detail": None, "content": "", "finish_reason": None}
    t0 = time.perf_counter()
    body = json.dumps({"model": model, "messages": messages, "max_tokens": max_tokens,
                       "temperature": 0.0, "stream": True,
                       "stream_options": {"include_usage": True},
                       "ignore_eos": True, "min_tokens": max_tokens}).encode()
    req = urllib.request.Request(url, data=body, headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json",
        "Accept": "text/event-stream"})
    ttft = None
    usage = {}
    events = []
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            buf = b""
            while True:
                raw = resp.read(4096)
                if not raw:
                    break
                buf += raw
                for line in buf.split(b"\n")[:-1]:
                    payload = line.strip()
                    if not payload.startswith(b"data:"):
                        continue
                    payload = payload[5:].strip()
                    if payload == b"[DONE]":
                        continue
                    try:
                        data = json.loads(payload.decode())
                    except (UnicodeDecodeError, ValueError):
                        continue
                    if data.get("error"):
                        raise ValueError(f"stream error {str(data['error'])[:800]}")
                    u = data.get("usage")
                    if isinstance(u, dict):
                        usage.update(u)
                    for choice in data.get("choices") or []:
                        text = (choice.get("delta") or {}).get("content")
                        if text:
                            if ttft is None:
                                ttft = (time.perf_counter() - t0) * 1000
                            result["content"] += text
                            events.append(time.perf_counter())
                        if choice.get("finish_reason"):
                            result["finish_reason"] = choice["finish_reason"]
                buf = buf.rsplit(b"\n", 1)[-1]
        lat = (time.perf_counter() - t0) * 1000
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
        if cached is None:
            cached = usage.get("cached_tokens")
        if cached is None:
            cached = usage.get("prompt_cache_hit_tokens")
        if not result["content"]:
            raise ValueError("empty assistant content; trailing=" + buf.decode("utf-8", "replace")[-500:])
        result.update(ttft_ms=ttft if ttft is not None else lat, lat_ms=lat,
                      usage_observed=bool(usage) and usage.get("prompt_tokens") is not None
                      and usage.get("completion_tokens") is not None,
                      cache_usage_observed=bool(usage) and cached is not None,
                      in_tok=usage.get("prompt_tokens") or 0,
                      out_tok=usage.get("completion_tokens") or 0,
                      cached_tok=cached or 0,
                      itl_ms=statistics.mean([(b - a) * 1000 for a, b in zip(events, events[1:])])
                      if len(events) > 1 else None)
        if not result["out_tok"] or not result["in_tok"]:
            result.update(error="missing_usage", error_detail="没有完整 prompt_tokens/completion_tokens，无法可信计算吞吐")
    except urllib.error.HTTPError as exc:
        result.update(error=f"http_{exc.code}" if exc.code in (429, 503)
                      else ("http_5xx" if exc.code >= 500 else "http_4xx"),
                      error_detail=exc.read().decode("utf-8", "replace")[-1000:],
                      http_status=exc.code)
    except (TimeoutError, socket.timeout) as exc:
        result.update(error="timeout", error_detail=str(exc))
    except (urllib.error.URLError, ConnectionError) as exc:
        result.update(error="read", error_detail=str(exc)[:1000])
    except Exception as exc:
        result.update(error="parse", error_detail=f"{type(exc).__name__}: {exc}")
    return result


def make_messages(system, history, user_q):
    return [{"role": "system", "content": system}, *history,
            {"role": "user", "content": user_q}]


def simulated_context(turn, plan):
    n = int(plan.get("tool_output_tokens") or 0)
    if not n:
        return ""
    unit = (f"[模拟工具上下文 {turn}，非真实工具执行] 状态正常，"
            f"校验标识 {20261117 + turn}。")
    return (unit * max(1, n // len(unit)))[:n * 3]


def new_bucket():
    return {k: [] for k in ("ttft", "lat", "in_tok", "out_tok", "cached_tok", "itl",
                              "turn_cache", "ttft_hit", "ttft_miss", "session_durations",
                              "session_turns", "session_calls", "goodput_output", "goodput_response",
                              "goodput_input", "goodput_cached", "cache_usage", "usage",
                              "session_in_tok", "session_out_tok", "session_cached_tok",
                              "session_usage_complete", "session_cache_usage_complete",
                              "cache_usage_success", "goodput_task_in_tok", "goodput_task_out_tok",
                              "goodput_task_cached_tok", "goodput_task_usage_complete",
                              "goodput_task_cache_usage_complete")
        } | {"n": 0, "errs": {}, "tpot_p99_ok": 0, "tpot_samples": 0,
             "sessions_completed": 0, "sessions_success": 0, "sessions_failed": 0,
             "sessions_partial": 0, "goodput_tasks": 0,
             "tasks": [], "requests": []}


def init_audit(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path, check_same_thread=False)
    con.execute("create table request_trace (ts real,worker int,session_id text,turn int,relative_s real,"
                "prompt_tokens int,completion_tokens int,cached_tokens int,ttft_ms real,lat_ms real,"
                "error text,http_status int,error_detail text,finish_reason text,content_chars int,"
                "response_sha256 text,history_verified int,request_audit text,response_audit text,trace_audit text,"
                "itl_ms real,usage_observed int,cache_usage_observed int)")
    con.execute("create index request_trace_time on request_trace(relative_s)")
    con.execute("create table task_trace (task_started_ts real,task_finished_ts real,"
                "worker int,session_id text,planned_turns int,calls int,complete int,"
                "errors int,prompt_tokens int,completion_tokens int,cached_tokens int,"
                "usage_complete int,cache_usage_complete int,goodput_requests int,"
                "task_e2e_ms real,goodput_task int)")
    con.execute("create table audit_meta (key text primary key,value text not null)")
    con.commit()
    return con


def _save(row):
    with _LOCK:
        if _AUDIT["con"] is None:
            raise RuntimeError("Agent 审计未初始化，拒绝产生无原始证据的请求")
        _AUDIT["con"].execute(REQUEST_SQL, tuple(row[k] for k in REQUEST_COLUMNS))
        _AUDIT["con"].commit()


def _task_save(row):
    """每个任务恰好写一行；有错误也保留已执行调用的真实证据。"""
    with _LOCK:
        if _AUDIT["con"] is not None:
            _AUDIT["con"].execute("insert into task_trace values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                  tuple(row[column] for column in TASK_COLUMNS))
            _AUDIT["con"].commit()


def replay_audit(path, plan=None):
    """从关闭时代理的原始审计重放全窗和有效窗；失败/缺失字段显式拒绝。"""
    con = sqlite3.connect(f"file:{os.path.abspath(path)}?mode=ro", uri=True)
    try:
        if con.execute("pragma integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("Agent 审计数据库完整性失败")
        tables = {row[0] for row in con.execute(
            "select name from sqlite_master where type='table'")}
        if not {"request_trace", "task_trace"} <= tables:
            raise RuntimeError("Agent 审计缺逐请求/逐任务表")
        info = {"request_trace": {row[1] for row in con.execute("pragma table_info(request_trace)")},
                "task_trace": {row[1] for row in con.execute("pragma table_info(task_trace)")}}
        tables = {row[0] for row in con.execute(
            "select name from sqlite_master where type='table'")}
        if "audit_meta" not in tables:
            raise RuntimeError("审计没有 audit_meta 表")
        if set(REQUEST_COLUMNS) != info["request_trace"] or set(TASK_COLUMNS) != info["task_trace"]:
            raise RuntimeError("Agent 审计 schema 不符合 agent-audit-v1")
        meta_rows = con.execute("select key,value from audit_meta").fetchall()
        # t_start 来自同一执行器的元数据；不能由最早请求完成时间猜预热窗。
        metadata_rows = dict(meta_rows)
        if set(metadata_rows) != AUDIT_META_KEYS:
            raise RuntimeError("Agent 审计元数据不完整")
        t0 = float(metadata_rows["t_start"])
        warmup = float(metadata_rows["warmup_s"])
        measure = float(metadata_rows["measure_s"])
        if t0 <= 0 or warmup < 0 or measure <= 0 or metadata_rows["audit_contract"] != "agent-audit-v1":
            raise RuntimeError("Agent 审计起点/窗口/合同无效")
        slo = json.loads(metadata_rows["slo_limits"])
        if plan is not None:
            sanitized, plan_hash = audit_plan_contract(plan)
            original = json.loads(metadata_rows["plan"])
            if (metadata_rows["plan_sha256"] != plan_hash or original != sanitized
                    or metadata_rows["sid"] != plan["sid"] or metadata_rows["model"] != plan["model"]
                    or warmup != float(plan["discard_s"]) or measure != float(plan["measure_s"])
                    or slo != (plan.get("slo_limits") or {})):
                raise RuntimeError("Agent 审计窗口/SLO 与计划不符")
        stats, steady = new_bucket(), new_bucket()
        requests = [dict(zip(REQUEST_COLUMNS, row)) for row in con.execute(
            "select * from request_trace order by ts,worker,session_id,turn")]
        tasks = []
        for row in con.execute("select rowid,* from task_trace order by rowid"):
            task = dict(zip(TASK_COLUMNS, row[1:]))
            task["_dispatch_id"] = row[0]
            tasks.append(task)
        relative_rows = list(con.execute("select ts,relative_s from request_trace"))
        if any(abs(ts - t0 - warmup - relative) > 0.001 for ts, relative in relative_rows):
            raise RuntimeError("Agent 审计相对时间不再指向实际完成时刻")
        expected_tasks = len({(row["worker"], row["session_id"]) for row in tasks})
        if len(tasks) != expected_tasks or not tasks or not requests:
            raise RuntimeError("Agent 审计任务行重复或缺少请求/任务")
        expected = {}
        for row in requests:
            if (row["worker"], row["session_id"], row["turn"]) in expected:
                raise RuntimeError("Agent 审计请求主键重复")
            expected[row["worker"], row["session_id"], row["turn"]] = row
        for task in tasks:
            task_requests = [(turn, row) for (worker, sid, turn), row in expected.items()
                             if worker == task["worker"] and sid == task["session_id"]]
            turns = sorted(turn for turn, _ in task_requests)
            if turns != list(range(task["calls"])) or task["calls"] > task["planned_turns"]:
                raise RuntimeError("Agent 审计任务与请求映射不完整")
            tokens = {"in": 0, "out": 0, "cached": 0, "usage_complete": True,
                      "cache_usage_complete": True}
            goodput = 0
            for turn, request in sorted(task_requests):
                if bool(request["history_verified"]) is not True:
                    raise RuntimeError("Agent 请求的会话历史校验失败")
                success = not request["error"]
                if any(request[field] not in (0, 1) for field in
                       ("usage_observed", "cache_usage_observed", "history_verified")):
                    raise RuntimeError("Agent 审计缺原始布尔观测状态")
                cache_observed = bool(request["cache_usage_observed"])
                usage_observed = bool(request["usage_observed"])
                if not success and not usage_observed:
                    # 失败响应没有 usage 是合理事实；只有缓存观测存在时才验证明细。
                    for field in ("in", "out", "cached", "prompt_tokens", "completion_tokens", "cached_tokens"):
                        request[field] = None
                elif not usage_observed:
                    raise RuntimeError("成功 Agent 请求不得缺输入/输出 Token")
                if (usage_observed and (request["prompt_tokens"] is None or request["completion_tokens"] is None)
                        or cache_observed and request["cached_tokens"] is None):
                    raise RuntimeError("Agent 审计观测状态与 Token 原始字段不一致")
                lat = request["lat_ms"]
                ttft = request["ttft_ms"]
                tpot = ((lat - ttft) / max(1, (request["completion_tokens"] or 1) - 1)
                        if success and lat is not None and ttft is not None else None)
                request.update({
                    "in": request["prompt_tokens"], "out": request["completion_tokens"],
                    "cached": request["cached_tokens"], "cache_observed": cache_observed,
                    "usage_observed": usage_observed,
                    "slo": slo, "tpot": tpot, "itl": request["itl_ms"],
                    "ttft": ttft, "lat": lat})
                for bucket in ((stats, steady) if t0 + warmup <= request["ts"] < t0 + warmup + measure
                               else (stats,)):
                    _request_record(bucket, request)
                tokens["in"] += request["prompt_tokens"] or 0
                tokens["out"] += request["completion_tokens"] or 0
                tokens["cached"] += request["cached_tokens"] or 0
                tokens["usage_complete"] &= usage_observed
                tokens["cache_usage_complete"] &= cache_observed
                if request.get("goodput"):
                    goodput += 1
            task["complete"] = bool(task["complete"])
            if task["complete"] and task["calls"] != task["planned_turns"]:
                raise RuntimeError("Agent 审计完整任务的轮数不闭合")
            task["goodput_task"] = bool(task["goodput_task"])
            task["complete"] = bool(task["complete"] and not task["errors"])
            if task["complete"] and task["calls"] != task["planned_turns"]:
                raise RuntimeError("Agent 审计任务闭合轮数不闭合")
            task["tokens"] = tokens
            expected_goodput_task = bool(
                task["complete"] and task["calls"] == task["planned_turns"]
                and not task["errors"] and goodput == task["calls"]
                and tokens["usage_complete"]
                and task["task_e2e_ms"] <= task_e2e_limit(slo))
            if (task["goodput_requests"] != goodput or task["goodput_task"] != expected_goodput_task
                    or task["prompt_tokens"] != tokens["in"] or task["completion_tokens"] != tokens["out"]
                    or task["cached_tokens"] != (tokens["cached"] if tokens["cache_usage_complete"] else None)
                    or bool(task["usage_complete"]) != tokens["usage_complete"]
                    or bool(task["cache_usage_complete"]) != tokens["cache_usage_complete"]):
                raise RuntimeError("Agent 审计任务 Token/SLO 与逐请求不一致")
            record = {key: task[key] for key in TASK_COLUMNS}
            record.update(task_started=task["task_started_ts"],
                          task_finished=task["task_finished_ts"], tokens=tokens)
            for bucket in ([stats, steady] if (task["task_started_ts"] >= t0 + warmup
                                               and task["task_finished_ts"] < t0 + warmup + measure)
                           else [stats]):
                # rowid 保存并发生产顺序；摘要不输出内部排序键，但可在调试时独立检查。
                _record_task(bucket, record)
        if len(expected) != len(requests):
            raise RuntimeError("Agent 审计请求重复")
        return stats, steady
    finally:
        con.close()


def _buckets(stats, steady, finished, t_start, warmup_s, steady_end=None):
    """按请求/会话完成时间选取固定有效窗，预热与其后的请求不可混入稳态。"""
    relative = finished - t_start
    in_steady = relative >= warmup_s and (steady_end is not None and finished < steady_end)
    return (stats, steady) if in_steady else (stats,)


def _add_session_result(b, complete, errors, busy, n_turns, calls, task_tokens=None):
    """任务 Token 只能按实际调用汇总，不能用每轮固定长度乘轮数伪造。"""
    if complete and not errors:
        b["sessions_completed"] += 1
        b["sessions_success"] += 1
        b["session_durations"].append(busy)
        b["session_turns"].append(n_turns)
        b["session_calls"].append(calls)
        token_usage = task_tokens or {"in": 0, "out": 0, "cached": 0, "usage_complete": False}
        b["session_in_tok"].append(token_usage.get("in") or 0)
        b["session_out_tok"].append(token_usage.get("out") or 0)
        b["session_cached_tok"].append(token_usage.get("cached") or 0)
        b["session_usage_complete"].append(
            calls >= int(n_turns) and bool(token_usage.get("usage_complete")))
        b["session_cache_usage_complete"].append(
            calls >= int(n_turns) and bool(token_usage.get("cache_usage_complete")))
    elif errors:
        # 调用失败按既定错误语义终止该项任务，保留其逐请求证据，但不算成功或部分成功。
        b["sessions_failed"] += 1
    else:
        b["sessions_partial"] += 1


def one_worker(wid, plan, corpus, ends_at, stats, steady, warmup_s, t_start, steady_end=None):
    keys = plan.get("api_keys") or [plan["api_key"]]
    key = keys[wid % len(keys)]
    rng = random.Random(int(plan.get("seed") or 20261117) + wid)
    choose = rng.choice
    think = tuple(plan.get("think_time") or (1.5, 4.0))
    max_tokens = int(plan.get("max_tokens") or 1024)
    timeout = int(plan.get("read_timeout") or 600)
    n_turns = int(plan["turns"])
    responses_by_session = {}
    previous = None
    slot = 0
    while time.time() < ends_at:
        slot += 1
        sid = f"w{wid}-s{slot}"
        sess = choose(corpus)
        history = []
        busy = calls = errors = goodput_request_count = 0
        task_tokens = {"in": 0, "out": 0, "cached": 0, "cached_observed": None,
                       "usage_complete": True, "cache_usage_complete": True}
        task_started = time.time()
        for turn in range(n_turns):
            # ends_at 只阻止 worker 创建下一项任务；已派发任务的所有回合自然闭合。
            user = sess["turns"][turn % len(sess["turns"])]
            messages = make_messages(sess["system"], history, user)
            # glitches/setup errors must fail this tier rather than silently completing.
            previous = history[-1]["content"] if history else None
            # 上一轮的 assistant 必须来自该会话真实的上一次响应，不能换成种子语料。
            if (history and len(history) % 2 == 0
                    and history[-1]["role"] != "assistant"):
                raise AssertionError("历史回填角色错位，不是模型 assistant 响应")
            r = stream_chat(plan["url"], key, plan["model"], messages, max_tokens, timeout=timeout)
            finished = time.time()
            # 保留未经预热裁剪的相对时刻；预热请求不能错误落在 steady 的 0 秒边界。
            elapsed_relative = finished - t_start - warmup_s
            lat, ttft, err = r["lat_ms"], r["ttft_ms"], r["error"]
            calls += 1
            busy += lat or 0
            for token_name in ("in", "out", "cached"):
                raw = r.get(token_name + "_tok")
                if raw is None and (token_name != "cached" and (r.get("error") is None or r.get("usage_observed"))
                                    or token_name == "cached" and r.get("cache_usage_observed")):
                    raise RuntimeError("已观测原始 Token 不得用 0 代替未知")
                task_tokens[token_name] += raw or 0
            task_tokens["usage_complete"] &= bool(r.get("usage_observed"))
            task_tokens["cache_usage_complete"] &= bool(r.get("cache_usage_observed"))
            success = err is None
            # 完整历史由 history 保留真实响应；不另复制到内存中的响应列表。
            history_verified = (previous is None
                                or previous == responses_by_session.get(sid, {}).get("last_response"))
            sha = hashlib.sha256(r["content"].encode()).hexdigest()
            keep = slot == 1 and wid == 0
            relative = elapsed_relative
            tpot = ((lat - ttft) / max(1, r["out_tok"] - 1)
                    if success and lat is not None and ttft is not None else None)
            slo = plan.get("slo_limits") or {}
            request_pass = bool(
                success and r.get("usage_observed") and ttft is not None and not err
                and ttft <= slo_limit(slo, "ttft_p99_ms", 1500)
                and tpot is not None and tpot <= slo_limit(slo, "tpot_p99_ms", 30)
                and (slo.get("e2e_p95_ms") is None
                     or (lat is not None and lat <= float(slo["e2e_p95_ms"]))))
            if request_pass:
                goodput_request_count += 1
            with _LOCK:
                for b in _buckets(stats, steady, finished, t_start, warmup_s, steady_end):
                    actual_pass = _request_record(b, {
                        "ts": finished, "session_id": sid, "turn": turn,
                        "relative_s": relative, "in": r["in_tok"], "out": r["out_tok"],
                        "cached": r.get("cached_tok"), "cache_observed": bool(r.get("cache_usage_observed")),
                        "usage_observed": bool(r.get("usage_observed")), "slo": slo,
                        "ttft": ttft, "lat": lat, "tpot": tpot, "itl": r.get("itl_ms"),
                        "error": err, "goodput": request_pass})
                    if actual_pass != request_pass:
                        raise AssertionError("请求 SLO 执行判定与共享证据规则不一致")
            _save({"ts": finished, "worker": wid, "session_id": sid, "turn": turn,
                   "relative_s": relative, "prompt_tokens": r["in_tok"],
                   "completion_tokens": r["out_tok"], "cached_tokens": r["cached_tok"],
                   "ttft_ms": ttft, "lat_ms": lat, "error": err,
                   "http_status": r.get("http_status"), "error_detail": r.get("error_detail"),
                   "finish_reason": r.get("finish_reason"), "content_chars": len(r["content"]),
                   "response_sha256": sha, "history_verified": int(history_verified),
                   "request_audit": json.dumps(messages, ensure_ascii=False) if keep else None,
                   "response_audit": r["content"] if keep else None,
                   "trace_audit": json.dumps({"planned_turns": n_turns, "response_history_before": history},
                                                ensure_ascii=False) if keep else None,
                   "itl_ms": r.get("itl_ms"),
                   "usage_observed": int(bool(r.get("usage_observed"))),
                   "cache_usage_observed": int(bool(r.get("cache_usage_observed")))})
            if not success:
                errors += 1
                break
            history.extend([{"role": "user", "content": user},
                            {"role": "assistant", "content": r["content"]}])
            responses_by_session[sid] = {"last_response": r["content"]}
            # think time 是用户等待，不属于 SLO 定义的 Agent E2E。
            if turn + 1 < n_turns:
                time.sleep(max(0, rng.uniform(*think)))
        task_finished = time.time()
        # 原始 complete 只表示本次派发已跑完回合或按错误语义终止，不等于技术成功。
        complete = bool(calls == n_turns and not errors)
        # 用户预算只停止派发新请求，已派发任务自然闭合；固定有效窗仍按 time.time 裁剪。
        # 长输出高并发任务的实际退出可能晚于 duration，监控不能按时长强杀。
        # 约定 E2E 为模型/真实工具的累计执行时延，排除用户 think time；
        # 会话墙钟 elapsed 另作排程控制，不能把全部等待误放进业务 E2E。
        task_e2e_ms = busy
        goodput_task = bool(calls == n_turns and not errors
                            and task_e2e_ms <= task_e2e_limit(slo)
                            and task_tokens["usage_complete"]
                            and goodput_request_count == calls)
        task_record = {
            "task_started": task_started, "task_finished": task_finished,
            "worker": wid, "session_id": sid, "planned_turns": n_turns,
            "calls": calls, "complete": complete, "errors": errors,
            "tokens": task_tokens, "goodput_requests": goodput_request_count,
            "task_e2e_ms": task_e2e_ms, "goodput_task": goodput_task}
        _task_save({
            "task_started_ts": task_started, "task_finished_ts": task_finished,
            "worker": wid, "session_id": sid, "planned_turns": n_turns,
            "calls": calls, "complete": int(complete), "errors": errors,
            "prompt_tokens": task_tokens["in"], "completion_tokens": task_tokens["out"],
            "cached_tokens": (task_tokens["cached"] if task_tokens["cache_usage_complete"] else None),
            "usage_complete": int(task_tokens["usage_complete"]),
            "cache_usage_complete": int(task_tokens["cache_usage_complete"]),
            "goodput_requests": goodput_request_count, "task_e2e_ms": task_e2e_ms,
            "goodput_task": int(goodput_task)})
        with _LOCK:
            # 任务级稳态必须完整落在有效窗内：起点在窗前的跨窗会话不能计入。
            _apply_task(stats, steady, task_record, t_start, warmup_s, steady_end)


def _request_record(b, request):
    """执行侧与审计重放共用逐请求规则；两者使用同一个原始证据合同。"""
    error = request["error"]
    ttft, lat = request["ttft"], request["lat"]
    slo = request.get("slo") or {}
    b["n"] += 1
    if error:
        b["errs"][error] = b["errs"].get(error, 0) + 1
    if error:
        # 不可用维度不计 successful-goodput，同时保持原始失败 Token 为 null。
        if not request["usage_observed"]:
            request["in"] = request["out"] = None
        if not request["cache_observed"]:
            request["cached"] = None
    if not request["usage_observed"]:
        b["usage"].append("missing" if not error else "missing_usage_failed_" + str(error))
    if not request["cache_observed"] and not error:
        b["cache_usage"].append("missing")
    passes = bool(not error and request.get("usage_observed")
                  and ttft is not None and request["tpot"] is not None
                  and ttft <= slo_limit(slo, "ttft_p99_ms", 1500)
                  and request["tpot"] <= slo_limit(slo, "tpot_p99_ms", 30)
                  and (slo.get("e2e_p95_ms") is None or lat <= float(slo["e2e_p95_ms"])))
    request["goodput"] = passes
    b["requests"].append(request)
    if error:
        return False
    b["cache_usage_success"].append(bool(request["cache_observed"]))
    b["ttft"].append(ttft)
    b["lat"].append(lat)
    for key in ("in", "out", "cached"):
        value = request[key]
        if value is None:
            if key != "cached":
                raise RuntimeError("成功请求的输入/输出 Token 未知，禁止用 0 代替")
        elif value < 0:
            raise RuntimeError("Token 不能为负")
        b[key + "_tok"].append(value)
    if request["usage_observed"]:
        b["turn_cache"].append((request["turn"], request["cached"] if request["cache_observed"] else None, request["in"]))
    if request["cache_observed"]:
        b["ttft_hit" if request["cached"] else "ttft_miss"].append(ttft)
    if request["itl"] is not None:
        b["itl"].append(request["itl"])
    if request["tpot"] is not None and request["tpot"] <= slo_limit(slo, "tpot_p99_ms", 30):
        b["tpot_p99_ok"] += 1
    b["tpot_samples"] += 1
    if passes:
        b["goodput_output"].append(request["out"])
        b["goodput_input"].append(request["in"])
        b["goodput_cached"].append(request["cached"] or 0)
        b["goodput_response"].append(1)
    return passes


def aggregate(b, span, t0=0, measure_s=0, discard_s=0):
    n = b["n"]
    errors = sum(b["errs"].values())
    session_count = b["sessions_completed"]
    tpot = [(la - tf) / max(1, out - 1) for la, tf, out in zip(b["lat"], b["ttft"], b["out_tok"])]
    successful_rows = [row for row in b["requests"] if not row["error"]]
    success = len(successful_rows)
    if any(row["in"] is None or row["out"] is None for row in successful_rows):
        raise RuntimeError("成功请求 Token 未知，拒绝聚合成已完成档")
    input_total = sum(value for value in b["in_tok"] if value is not None)
    output_total = sum(value for value in b["out_tok"] if value is not None)
    # 缓存不可观测保留 null；0 只用于实际观测到 cached_tokens=0。
    cache_observed = sum(r["cache_observed"] for r in successful_rows)
    cache_unknown = bool(success and cache_observed < success)
    cached_total = (None if not success else
                    sum(value for value in b["cached_tok"] if value is not None)
                    if cache_observed == success else None)
    # tasks 含技术成功、失败和部分任务；只有技术成功任务进入任务 Token 汇总。
    technical_success_tasks = [task for task in b["tasks"] if task["complete"] and not task["errors"]]
    task_cache_complete = (bool(technical_success_tasks)
                           and all(task["tokens"]["cache_usage_complete"] for task in technical_success_tasks))
    goodput_tasks = [task for task in technical_success_tasks if task["goodput_task"]]
    goodput_cache_complete = (bool(goodput_tasks)
                              and all(task["tokens"]["cache_usage_complete"] for task in goodput_tasks))
    session_cache_totals = ([task["tokens"]["cached"] for task in technical_success_tasks
                             if task["tokens"]["cache_usage_complete"]]
                            if task_cache_complete else [])
    goodput_cache_totals = ([task["tokens"]["cached"] for task in goodput_tasks
                             if task["tokens"]["cache_usage_complete"]]
                            if goodput_cache_complete else [])
    cache_observed_inputs = sum(r["in"] for r in successful_rows if r["cache_observed"])

    def hit(first):
        vals = [(c, p) for turn, c, p in b["turn_cache"] if (turn == 0) == first]
        return (round(sum(c for c, _ in vals) * 100 / sum(p for _, p in vals), 2)
                if vals and all(c is not None for c, _ in vals) and sum(p for _, p in vals) else None)
    return {
        "requests": n, "success": n - errors, "failed_requests": errors, "errors": errors,
        "window_s": round(span, 1), "t_start": t0, "t_steady_start": t0 + discard_s if measure_s else None,
        "t_steady_end": t0 + discard_s + measure_s if measure_s else None,
        "t_end": t0 + discard_s + span if measure_s else t0 + span,
        "error_rate": round(errors * 100 / n, 3) if n else None,
        "rps": round(n / span, 4) if span > 0 else None,
        "avg_lat_ms": round(statistics.mean(b["lat"]), 1) if b["lat"] else None,
        "min_ms": round(min(b["lat"]), 1) if b["lat"] else None,
        "max_ms": round(max(b["lat"]), 1) if b["lat"] else None,
        "p50_ms": round(percentile(b["lat"], .5), 1) if b["lat"] else None,
        "p95_ms": round(percentile(b["lat"], .95), 1) if b["lat"] else None,
        "p99_ms": round(percentile(b["lat"], .99), 1) if b["lat"] else None,
        "ttft_avg_ms": round(statistics.mean(b["ttft"]), 1) if b["ttft"] else None,
        "ttft_p95_ms": round(percentile(b["ttft"], .95), 1) if b["ttft"] else None,
        "ttft_p99_ms": round(percentile(b["ttft"], .99), 1) if b["ttft"] else None,
        "tpot_avg_ms": round(statistics.mean(tpot), 2) if tpot else None,
        "tpot_p95_ms": round(percentile(tpot, .95), 2) if tpot else None,
        "tpot_p99_ms": round(percentile(tpot, .99), 2) if tpot else None,
        "itl_avg_ms": round(statistics.mean(b["itl"]), 1) if b["itl"] else None,
        "gen_rate_tok_s": round(statistics.mean([o / (l / 1000) for o, l in zip(b["out_tok"], b["lat"])]), 2) if b["lat"] else None,
        "in_tok_total": input_total, "out_tok_total": output_total,
        "cached_tok_total": cached_total,
        "avg_in_tokens": round(input_total / (n - errors), 1) if n > errors else None,
        "avg_out_tokens": round(output_total / (n - errors), 1) if n > errors else None,
        "avg_in_tok": round(statistics.mean(b["in_tok"]), 1) if b["in_tok"] else None,
        "avg_out_tok": round(statistics.mean(b["out_tok"]), 1) if b["out_tok"] else None,
        "in_tok_per_s": round(input_total / span, 2) if span > 0 else None,
        "input_tok_s": round(input_total / span, 2) if span > 0 else None,
        "out_tok_per_s": round(output_total / span, 2) if span > 0 else None,
        "total_tok_per_s": round((input_total + output_total) / span, 2) if span > 0 else None,
        "total_tok_s": round((input_total + output_total) / span, 2) if span > 0 else None,
        "usage_observed_success": sum(bool(row["usage_observed"])
                                        for row in successful_rows),
        "usage_missing_success": sum(not row["usage_observed"]
                                       for row in successful_rows),
        "cache_usage_missing_success": sum(not value for value in b["cache_usage_success"]),
        "cache_usage_observed_success": sum(b["cache_usage_success"]),
        "cache_usage_observed_count": sum(row["cache_observed"] for row in b["requests"]),
        "kv_cache_hit_pct": round(sum(r["cached"] or 0 for r in successful_rows if r["cache_observed"]) * 100 / cache_observed_inputs, 2) if cache_observed_inputs and not cache_unknown else None,
        "first_turn_cache_hit_pct": hit(True), "later_turn_cache_hit_pct": hit(False),
        "sessions_completed": session_count, "sessions_success": b["sessions_success"],
        "sessions_failed": b["sessions_failed"], "sessions_partial": b["sessions_partial"],
        "task_success_pct": round(b["sessions_success"] * 100 /
                                  (b["sessions_success"] + b["sessions_failed"] + b["sessions_partial"]), 2)
                            if b["sessions_success"] + b["sessions_failed"] + b["sessions_partial"] else None,
        "task_e2e_p95_ms": round(percentile(b["session_durations"], .95), 1) if b["session_durations"] else None,
        "task_e2e_p99_ms": round(percentile(b["session_durations"], .99), 1) if b["session_durations"] else None,
        "goodput_request_policy": "complete_task_and_all_model_calls_pass_ttft_tpot_and_fallback_request_e2e",
        "successful_tasks_per_min": round(b["sessions_success"] * 60 / span, 2) if span > 0 else None,
        "goodput_tasks_per_min": round(b["goodput_tasks"] * 60 / span, 2) if span > 0 else None,
        "turns_per_session_avg": round(statistics.mean(b["session_turns"]), 1) if b["session_turns"] else None,
        "model_calls_per_session_avg": round(statistics.mean(b["session_calls"]), 1) if b["session_calls"] else None,
        "goodput_output_tokens": sum(b["goodput_output"]),
        "goodput_input_tokens": sum(b["goodput_input"]),
        "goodput_cached_tokens": sum(b["goodput_cached"]),
        "goodput_output_tok_s": round(sum(b["goodput_output"]) / span, 2) if span > 0 else None,
        "goodput_input_tok_s": round(sum(b["goodput_input"]) / span, 2) if span > 0 else None,
        "goodput_total_tok_s": round((sum(b["goodput_input"]) + sum(b["goodput_output"])) / span, 2) if span > 0 else None,
        "goodput_responses": sum(b["goodput_response"]),
        "session_in_tok_total": sum(b["session_in_tok"]),
        "session_out_tok_total": sum(b["session_out_tok"]),
        "session_cached_tok_total": sum(session_cache_totals) if task_cache_complete else None,
        "avg_in_tok_per_completed_task": round(statistics.mean(b["session_in_tok"]), 2) if b["session_in_tok"] else None,
        "avg_out_tok_per_completed_task": round(statistics.mean(b["session_out_tok"]), 2) if b["session_out_tok"] else None,
        "avg_cached_tok_per_completed_task": (
            round(statistics.mean(b["session_cached_tok"]), 2)
            if task_cache_complete and b["session_cached_tok"] else None),
        "sessions_usage_complete": sum(b["session_usage_complete"]),
        "sessions_cache_usage_complete": sum(b["session_cache_usage_complete"]),
        "goodput_task_in_tok_total": sum(b["goodput_task_in_tok"]),
        "goodput_task_out_tok_total": sum(b["goodput_task_out_tok"]),
        "goodput_task_cached_tok_total": sum(goodput_cache_totals) if goodput_cache_complete else None,
        "goodput_tasks_usage_complete": sum(b["goodput_task_usage_complete"]),
        "goodput_tasks_cache_usage_complete": sum(b["goodput_task_cache_usage_complete"]),
        "task_token_accounting": "sum_of_actual_model_call_usage_for_complete_tasks",
        "goodput_tasks": b["goodput_tasks"], "tpot_p99_ok_count": b["tpot_p99_ok"],
        "tpot_samples": b["tpot_samples"], "errors_by_type": dict(b["errs"]),
        "cache_usage_observed": bool(success) and not b["cache_usage"],
        "cache_observation_unavailable": cache_unknown,
        "goodput_task_cache_usage_count": sum(b["goodput_task_cache_usage_complete"]),
        "cache_usage_missing": len(b["cache_usage"]),
        "task_cache_accounting": ("all_complete_tasks_observed" if task_cache_complete
                                  else "unknown_missing_cache_usage_not_filled_with_zero"),
        "simulated_tool_context": True, "tool_p95_ms": None,
        "tool_slo_evidence": "missing_real_tool_execution",
        "cache_evidence_unavailable": cache_unknown,
        "task_cache_usage_complete": task_cache_complete,
        "goodput_task_cache_usage_complete": goodput_cache_complete,
        "goodput_cached_tokens": (sum(b["goodput_cached"]) if (
            not b["goodput_response"]
            or all(r["cache_observed"] for r in b["requests"] if r["goodput"])
        ) else None),
    }
    result["cache_evidence_unavailable"] = cache_unknown
    result["task_cache_usage_complete"] = task_cache_complete
    result["goodput_task_cache_usage_complete"] = goodput_cache_complete
    result["goodput_cached_tokens"] = (sum(b["goodput_cached"]) if (
        not b["goodput_response"] or all(r["cache_observed"] for r in b["requests"] if r["goodput"])
    ) else None)
    if technical_success_tasks and not task_cache_complete:
        result["avg_cached_tok_per_completed_task"] = None
    if b["goodput_tasks"] and not goodput_cache_complete:
        result["goodput_task_cached_tok_total"] = None
    return result


def execute(plan, corpus, conc, audit_path):
    duration = int(plan.get("duration") or 900)
    measure = int(plan.get("measure_s") or duration)
    warmup = int(plan.get("discard_s") or max(0, duration - measure))
    if duration < warmup + measure:
        raise ValueError("duration 必须覆盖 discard_s + measure_s；短测试应显式缩短 measure_s")
    t0 = time.time()
    end = t0 + duration
    stats, steady = new_bucket(), new_bucket()
    if os.path.exists(audit_path):
        raise RuntimeError("Agent 审计已存在；不得覆盖旧证据，运行前先完整核验来源")
    _AUDIT["con"] = init_audit(audit_path)
    sanitized_plan, plan_hash = audit_plan_contract(plan)
    _AUDIT["con"].executemany("insert into audit_meta values (?,?)", [
        ("plan_sha256", plan_hash), ("plan", json.dumps(sanitized_plan, ensure_ascii=False, sort_keys=True)),
        ("sid", plan["sid"]), ("model", plan["model"]), ("concurrency", str(conc)),
        ("duration", str(duration)),
        ("t_start", repr(t0)), ("warmup_s", repr(warmup)), ("measure_s", repr(measure)),
        ("slo_limits", json.dumps(plan.get("slo_limits") or {}, sort_keys=True)),
        ("audit_contract", "agent-audit-v1")])
    _AUDIT["con"].commit()
    failures = []
    try:
        with cf.ThreadPoolExecutor(max_workers=conc, thread_name_prefix=f"{plan['sid']}-worker") as pool:
            futures = [pool.submit(one_worker, w, plan, corpus, end, stats, steady, warmup, t0,
                                   t0 + warmup + measure)
                       for w in range(conc)]
            while any(not f.done() for f in futures):
                with _LOCK:
                    request_count, steady_count = stats["n"], steady["n"]
                active = sum(not future.done() for future in futures)
                print(f"Agent {plan['sid']} c{conc}: requests={request_count} "
                      f"steady_requests={steady_count} active_workers={active} "
                      f"elapsed_s={time.time() - t0:.1f}", flush=True)
                time.sleep(10)
            for f in futures:
                try:
                    f.result()
                except Exception:
                    failures.append(traceback.format_exc())
            if failures:
                raise RuntimeError("Agent workers 异常：" + "\n".join(failures)[-10000:])
        elapsed = time.time() - t0
        flat = aggregate(stats, elapsed, t0)
        steady_flat = aggregate(steady, measure, t0, measure_s=measure, discard_s=warmup)
        steady_flat.update(discard_s=warmup, measure_s=measure)
        result = {"sid": plan["sid"], "concurrency": conc, "status": "completed",
                  "concurrency_contract": "goodput-v1",
                  "schema_version": "capacity-v4", "t_start": t0, "t_end": time.time(),
                  "duration_planned": duration, "warmup_planned": warmup,
                  "elapsed_s": elapsed, "wall_s": elapsed, "discard_s": warmup,
                  "measure_s": measure, "slo_profile": plan.get("slo_profile"),
                  "cache_state": plan.get("cache_state"), "form": "agent",
                  "capacity_unit": plan.get("capacity_unit"), "max_tokens": plan["max_tokens"],
                  "session_template": plan.get("session_template"), "flat": flat, "steady": steady_flat,
                  "model": plan["model"], "url": plan["url"], "errors_by_type": {},
                  "audit_file": os.path.basename(audit_path)}
        if duration < 900:
            result["flat"]["sample_flag"] = "短窗冒烟；禁止纳入正式 C*、goodput 或 SLO 结论"
            result["steady"]["sample_flag"] = result["flat"]["sample_flag"]
        mins = int(plan.get("min_success_requests") or 0)
        if mins and steady_flat["success"] < mins:
            result["flat"]["sample_flag"] = f"稳态成功请求 {steady_flat['success']} < {mins}，分位数低置信度"
        # 关闭 writers 后才固化审计身份；JSON 是派生摘要，审计是原始证据。
        _AUDIT["con"].commit()
        _AUDIT["con"].close()
        _AUDIT["con"] = None
        replay_metadata = _read_audit_metadata(audit_path)
        replayed = replay_audit(audit_path, plan)
        replay_flat = aggregate(replayed[0], elapsed, t0)
        replay_steady = aggregate(replayed[1], measure, t0, measure_s=measure, discard_s=warmup)
        replay_steady.update(discard_s=warmup, measure_s=measure)
        def comparable(summary):
            # 原始任务轨迹由 SQLite 独立验收；摘要不重复携带数据库行副本。
            # 低样本是上层配置派生的提示，不是原始请求/任务/Token 事实。
            # 必须完整保留提示，但不得因其有无而把同一审计误判为不一致。
            return {key: value for key, value in summary.items()
                    if key not in ("sessions_completed", "sample_flag")}

        for scope, left, right in (("flat", flat, replay_flat), ("steady", steady_flat, replay_steady)):
            if comparable(left) != comparable(right):
                left, right = comparable(left), comparable(right)
                difference = {key: (repr(left.get(key))[:160], repr(right.get(key))[:160])
                              for key in left.keys() | right.keys()
                              if left.get(key) != right.get(key)}
                raise RuntimeError(f"Agent {scope} 与审计重放不一致: {difference}")
        if int(replay_metadata["concurrency"]) != conc or float(replay_metadata["duration"]) != duration:
            raise RuntimeError("Agent 审计并发或 duration 与执行参数不符")
        result.update(audit_contract="agent-audit-v1", audit_sha256=sha256_file(audit_path),
                      audit_bytes=os.path.getsize(audit_path), audit_request_rows=replayed[0]["n"],
                      audit_task_rows=len(replayed[0]["tasks"]), audit_steady_request_rows=replayed[1]["n"],
                      audit_steady_task_rows=len(replayed[1]["tasks"]))
        return result
    finally:
        if _AUDIT["con"] is not None:
            _AUDIT["con"].close()
        _AUDIT["con"] = None


def closed_audit_t_end(audit_path):
    """只读原任务的最后闭合时刻；不能用写入者尚未提交的连接猜时长。"""
    con = sqlite3.connect(f"file:{os.path.abspath(audit_path)}?mode=ro", uri=True)
    try:
        task_rows = con.execute("select count(*),max(task_finished_ts) from task_trace").fetchone()
        request_max = con.execute("select max(ts) from request_trace").fetchone()[0]
    finally:
        con.close()
    if task_rows[0] is None:
        raise RuntimeError("闭合 Agent 审计缺任务行，不能生成 t_end")
    if any(task_rows[index] is None for index in range(len(task_rows))) or request_max is None:
        raise RuntimeError("闭合 Agent 审计没有可核验的任务闭合时间")
    # 每个任务的时刻在其请求后提交；原始请求最大值不得晚于同任务末尾。
    if request_max - task_rows[1] > 0.001:
        raise RuntimeError("Agent 请求晚于最后任务闭合，审计不完整")
    return float(task_rows[1])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("plan")
    ap.add_argument("conc", type=int)
    ap.add_argument("--audit-path", default="")
    ap.add_argument("--duration", type=int)
    ap.add_argument("--warmup", type=int)
    ap.add_argument("--measure", type=int)
    ap.add_argument("--skip-health", action="store_true", help="仅本地 mock 测试使用")
    args = ap.parse_args()
    plan = json.load(open(args.plan, encoding="utf-8"))
    if args.duration:
        plan["duration"] = args.duration
    if args.warmup is not None:
        plan["discard_s"] = args.warmup
    if args.measure:
        plan["measure_s"] = args.measure
    plan["slo_limits"] = dict(DEFAULT_AGENT_SLO, **(plan.get("slo_limits") or {}))
    from corpus_synth import generate
    corpus = generate(n_sessions=64, system_scale=int(plan.get("system_scale") or 1600))
    if not args.skip_health and not health(plan["url"], plan.get("api_key") or (plan.get("api_keys") or [""])[0], plan["model"]):
        print(RESULT_PREFIX + json.dumps({"sid": plan["sid"], "concurrency": args.conc,
                                           "status": "deferred", "reason": "health probe failed 3x"}))
        return 42
    output = plan["outputs_dir"]
    audit_path = args.audit_path or os.path.join(output, plan["sid"], "audit", f"agent_c{args.conc}.db")
    try:
        result = execute(plan, corpus, args.conc, audit_path)
        out_dir = os.path.join(output, plan["sid"])
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, f"agent_c{args.conc}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=1)
        print(RESULT_PREFIX + json.dumps(result, ensure_ascii=False), flush=True)
        return 0
    except Exception:
        print(result_payload := json.dumps({"sid": plan["sid"], "concurrency": args.conc,
                                           "status": "failed", "error": traceback.format_exc()[-4000:]}, ensure_ascii=False), flush=True)
        print(RESULT_PREFIX + result_payload, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
