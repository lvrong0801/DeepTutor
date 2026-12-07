# -*- coding: utf-8 -*-
"""闭环多轮 Agent 压测执行器。

仅模型调用是真实请求；工具上下文是显式标记的合成输入，未执行外部工具。
逐请求审计保存响应哈希/长度/usage/错误，抽存首个 worker 会话完整报文与响应。
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import copy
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
from pathlib import Path

for _key in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy"):
    os.environ.pop(_key, None)
os.environ["NO_PROXY"] = os.environ["no_proxy"] = "*"
RESULT_PREFIX = "AGENT_RESULT_JSON::"


def result_contract(plan):
    return "goodput-v2" if plan.get("exploration_mode") == "capacity_scan" else "goodput-v1"


_LOCK = threading.Lock()
_AUDIT = {"con": None}


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


LEGACY_REQUEST_COLUMNS = ("ts", "worker", "session_id", "turn", "relative_s", "prompt_tokens",
                          "completion_tokens", "cached_tokens", "ttft_ms", "lat_ms", "error",
                          "http_status", "error_detail", "finish_reason", "content_chars",
                          "response_sha256", "history_verified", "request_audit", "response_audit",
                          "trace_audit", "itl_ms", "usage_observed", "cache_usage_observed")
REQUEST_COLUMNS = ("ts", "worker", "session_id", "turn", "relative_s", "prompt_tokens",
                   "completion_tokens", "cached_tokens", "ttft_ms", "lat_ms", "error",
                   "http_status", "error_detail", "finish_reason", "content_chars",
                   "response_sha256", "history_verified", "request_audit", "response_audit",
                          "trace_audit", "itl_ms", "usage_observed", "cache_usage_observed",
                   "request_structure_sha256", "stream_terminal_observed",
                   "parent_request_sha256", "parent_response_sha256", "parent_response",
                   "tool_context_valid", "expected_tool_messages_per_task")
REQUEST_SQL = "insert into request_trace VALUES (" + ",".join("?" * len(REQUEST_COLUMNS)) + ")"


def request_trace_chain(messages, plan, turn, previous_request_sha=None, previous_response_sha=None):
    """Seal the exact OpenAI wire payload; auxiliary provenance never reaches the gateway."""
    return {
        "contract": "agent-request-chain-v2", "messages": messages,
        "turn": turn, "previous_request_structure_sha256": previous_request_sha,
        "previous_response_sha256": previous_response_sha,
        "tool_context": "synthetic_not_executed",
        "request_structure_sha256": request_structure_sha256(messages),
    }


_TOOL_CACHE = {}
_TOKENIZERS = {}


def a_hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _synthetic_tool(turn, plan):
    key = (turn, int(plan["tool_output_tokens"]), plan.get("tokenizer_path"))
    if key not in _TOOL_CACHE:
        from corpus_synth import load_tokenizer, token_count
        text = simulated_context(turn, plan)
        tokens = token_count(load_tokenizer(plan.get("tokenizer_path")), text)
        if tokens != int(plan["tool_output_tokens"]):
            raise RuntimeError("合成 tool 的实际 token 与计划不符")
        _TOOL_CACHE[key] = (text, tokens)
    return _TOOL_CACHE[key]


def simulated_context_cached(turn, plan):
    return _synthetic_tool(turn, plan)[1]


def synthetic_tool_content(turn, plan):
    """A string JSON payload follows the portable tool-message API contract."""
    text, tokens = _synthetic_tool(turn, plan)
    return json.dumps({"synthetic_tool_output": {
        "tool_name": "search_kb", "turn": turn, "content": text,
        "token_count": tokens, "tokenization_status": "public_candidate_tokenizer_verified",
    }}, ensure_ascii=False, separators=(",", ":"))


def synthetic_tool_association(turn):
    """Synthetic context uses a valid OpenAI tool-call pair, not tool execution."""
    call_id = "synthetic-search-kb-turn-%d" % turn
    assistant = {"role": "assistant", "content": None, "tool_calls": [{
        "id": call_id, "type": "function",
        "function": {"name": "search_kb", "arguments": json.dumps(
            {"query": "企业级运维性能分析", "top_k": 3},
            ensure_ascii=False, separators=(",", ":"))}}]}
    tool = {"role": "tool", "tool_call_id": call_id}
    return assistant, tool


def request_structure_sha256(messages):
    for index, message in enumerate(messages):
        role = message.get("role")
        if role in {"system", "user"} and set(message) == {"role", "content"} \
                and isinstance(message["content"], str):
            continue
        if role == "assistant" and not message.get("tool_calls") \
                and set(message) == {"role", "content"} and isinstance(message["content"], str):
            continue
        if index > 1 and role == "assistant" and set(message) == {"role", "content", "tool_calls"}:
            calls = message["tool_calls"]
            if not isinstance(message["content"], str) or not message["content"] \
                    or not isinstance(calls, list) or len(calls) != 1:
                raise RuntimeError("Agent assistant 必须携带真实响应和唯一合成 tool_call")
            call = calls[0]
            if (not isinstance(call, dict) or set(call) != {"id", "type", "function"}
                    or not isinstance(call["id"], str) or not call["id"]
                    or call["type"] != "function"):
                raise RuntimeError("Agent synthetic assistant tool_call 结构不完整")
            function = call["function"]
            if (not isinstance(function, dict) or set(function) != {"name", "arguments"}
                    or function["name"] != "search_kb" or not isinstance(function["arguments"], str)):
                raise RuntimeError("Agent synthetic function call 结构不完整")
            payload = json.loads(function["arguments"])
            if not isinstance(payload, dict):
                raise RuntimeError("Agent synthetic tool_arguments 不是 JSON 对象")
            if index + 1 >= len(messages) or messages[index + 1].get("role") != "tool" \
                    or messages[index + 1].get("tool_call_id") != call["id"]:
                raise RuntimeError("Agent assistant tool_calls 与后续 tool_call_id 不对应")
            continue
        if index > 1 and role == "tool" and set(message) == {"role", "content", "tool_call_id"} \
                and isinstance(message["content"], str) and isinstance(message["tool_call_id"], str) \
                and message["tool_call_id"]:
            previous = messages[index - 1]
            calls = previous.get("tool_calls") if previous.get("role") == "assistant" else None
            if not isinstance(calls, list) or len(calls) != 1 \
                    or calls[0].get("id") != message["tool_call_id"]:
                raise RuntimeError("Agent tool 消息缺前序 assistant 的匹配 tool_call")
            continue
        raise RuntimeError("Agent 报文消息角色/字段不符合受控 OpenAI 消息合同")
    return hashlib.sha256(json.dumps(messages, ensure_ascii=False,
        sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def validate_fixed_agent_context(messages, plan, turn):
    if plan.get("tool_execution") != "simulated_context_only":
        raise RuntimeError("本轮 Agent 必须显式使用模拟工具上下文合同")
    turns = int(plan.get("turns") or 0)
    template = plan.get("session_template") or {}
    if (turns != 5 or turn >= turns or template != {
            "turns": 5, "system_scale": 6000, "new_tokens_per_turn": 1024,
            "tool_output_tokens": 1024, "think_time_s": [0.5, 2.0]}
            or plan.get("max_tokens") != template["new_tokens_per_turn"]
            or plan.get("tool_output_tokens") != template["tool_output_tokens"]):
        raise RuntimeError("Agent 计划不符合固定五轮模板")
    expected = ["system"] + [role for _ in range(turn)
                            for role in ("user", "assistant", "tool")] + ["user"]
    if [item["role"] for item in messages] != expected:
        raise RuntimeError("Agent 五轮 user/assistant/tool 消息角色不闭合")
    request_structure_sha256(messages)
    if plan.get("agent_corpus_manifest") is not None:
        # Bind the actual system bytes to the immutable run-scoped corpus,
        # including its namespace marker; accept only a leaf assistant user
        # message, never an entire conversation response here.
        sessions, provenance = run_scoped_corpus(plan)
        matching_system = [index for index, session in enumerate(sessions)
                           if session["system"] == messages[0]["content"]]
        if len(matching_system) != 1:
            raise RuntimeError("Agent system 不是本轮唯一绑定的受控语料")
        del provenance  # Digest verification is performed by run_scoped_corpus.
    elif not messages[0]["content"].startswith("你是一个企业级客服/运维 Agent"):
        raise RuntimeError("Agent system 不是受控语料")
    for index in range(turn):
        # Preserve the real response; attach exactly one matching synthetic call.
        assistant, tool = synthetic_tool_association(index)
        assistant["content"] = messages[2 + 3 * index]["content"]
        tool["content"] = synthetic_tool_content(index, plan)
        if messages[2 + 3 * index] != assistant or messages[3 + 3 * index] != tool:
            raise RuntimeError("Agent 真实响应/合成 tool 的 ID 或内容关联不一致")
        payload = json.loads(tool["content"])
        item = payload.get("synthetic_tool_output") or {}
        if (item.get("turn") != index or item.get("tool_name") != "search_kb"
                or item.get("token_count") != int(plan["tool_output_tokens"])
                or item.get("tokenization_status") != "public_candidate_tokenizer_verified"):
            raise RuntimeError("Agent 合成 tool 的结构或 token 证明不完整")


def validate_request_history(requests, plan):
    """Reconstruct every task and bind child requests to the real parent response."""
    if not isinstance(requests, list) or not requests:
        raise RuntimeError("Agent 历史校验缺请求证据")
    by_task = {}
    sampled = None
    turns = int(plan["turns"])
    for row in requests:
        trace = (json.loads(row["trace_audit"]) if isinstance(row["trace_audit"], str)
                 else row["trace_audit"])
        if not isinstance(trace, dict) or trace.get("contract") != "agent-request-chain-v2":
            raise RuntimeError("本轮每个请求必须含完整消息结构证明")
        messages = trace.get("messages")
        turn = int(row["turn"])
        if not isinstance(messages, list) or trace.get("turn") != turn:
            raise RuntimeError("Agent 原请求结构缺 messages/turn")
        validate_fixed_agent_context(messages, plan, turn)
        sha = request_structure_sha256(messages)
        key = (row["worker"], row["session_id"], turn)
        if key in by_task or sha != row["request_structure_sha256"] or trace.get(
                "request_structure_sha256") != sha:
            raise RuntimeError("本轮消息结构、请求主键与保存的 SHA 不一致")
        parent = trace.get("parent_response")
        if parent is not None:
            if (not isinstance(parent, dict) or set(parent) != {"content", "request_structure_sha256"}
                    or not isinstance(parent.get("content"), str)):
                raise RuntimeError("Agent 父响应封存必须为 content 和父请求 SHA")
        if turn > 0:
            previous = by_task.get((row["worker"], row["session_id"], turn - 1))
            if previous is None or previous.get("error") or not isinstance(parent, dict):
                raise RuntimeError("后续请求缺前一轮成功原文")
            parent_sha = hashlib.sha256(parent["content"].encode()).hexdigest()
            prior_trace = (json.loads(previous["trace_audit"])
                           if isinstance(previous["trace_audit"], str) else previous["trace_audit"])
            prior_messages = prior_trace["messages"]
            if (trace.get("previous_request_structure_sha256") != previous["request_structure_sha256"]
                    or trace.get("previous_response_sha256") != previous["response_sha256"]
                    or parent_sha != previous["response_sha256"]
                    or parent["request_structure_sha256"] != previous["request_structure_sha256"]):
                raise RuntimeError("后续请求必须引用上一轮真实 request/response SHA")
            assistant, tool = synthetic_tool_association(turn - 1)
            assistant["content"] = parent["content"]
            tool["content"] = synthetic_tool_content(turn - 1, plan)
            expected = [*prior_messages, assistant, tool,
                        {"role": "user", "content": messages[-1]["content"]}]
            if messages != expected:
                raise RuntimeError("请求与真实 assistant 及确定性合成 tool 的历史不一致")
        elif parent is not None:
            raise RuntimeError("首轮不得伪造父请求")
        if row["worker"] == 0 and row["session_id"] == "w0-s1":
            raw_messages = (row["message_audit"] if isinstance(row["message_audit"], str)
                            else json.dumps(row["message_audit"], ensure_ascii=False))
            parent_content = (parent or {}).get("content", "")
            if (row["message_audit"] is None or raw_messages != json.dumps(messages, ensure_ascii=False)
                    or not isinstance(row["message_response"], dict)
                    or row["message_response"].get("parent_content") != parent_content
                    or hashlib.sha256(row["message_response"].get("content", "").encode()).hexdigest()
                    != row["response_sha256"]):
                raise RuntimeError("首项任务的原报文/原响应封存不一致")
            sampled = row
        by_task[key] = row
    if sampled is None:
        raise RuntimeError("缺首项任务的完整往来原文封存")
    for task in {(row["worker"], row["session_id"]) for row in by_task.values()}:
        calls = [row for (worker, sid, _), row in by_task.items() if (worker, sid) == task]
        calls.sort(key=lambda row: row["turn"])
        if any(row["error"] for row in calls[:-1]):
            raise RuntimeError("失败后继续派发的任务不符合调度合同")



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
    """恢复原执行计划；主计划只能绑定审计封存的合法单次复验子计划。

    Normal original audits may recover only an omitted slo_limits map whose
    three keys are exactly the immutable Agent defaults. The restored full
    plan, metadata map and hash must still match the SQLite exactly. When the
    controller supplies the main plan while recovering its issued reverify,
    the SQLite is the source of both isolation fields. Any other load or SLO
    difference is fatal; this routine never issues new traffic.
    """
    import copy
    metadata = _read_audit_metadata(path)
    original = json.loads(metadata["plan"])
    supplied, _ = audit_plan_contract(plan)
    comparable = dict(supplied)
    original_comparable = dict(original)
    original_slo = original.get("slo_limits")
    stored_slo = json.loads(metadata["slo_limits"])
    # main() materializes the cohort defaults for an old plan with no explicit
    # SLO map. Accept only that exact, three-key representation; in particular,
    # a newer per-call/task-SLO contract is not an omitted legacy default.
    default_slo_recovery = "slo_limits" not in plan
    if default_slo_recovery:
        if (not isinstance(original_slo, dict) or set(original_slo) != set(DEFAULT_AGENT_SLO)
                or any(type(original_slo[key]) not in (int, float)
                       or isinstance(original_slo[key], bool)
                       or original_slo[key] != DEFAULT_AGENT_SLO[key]
                       for key in DEFAULT_AGENT_SLO)
                or stored_slo != original_slo):
            raise RuntimeError("Agent 原审计 SLO/计划 SHA 不允许恢复推断")
        comparable["slo_limits"] = copy.deepcopy(original_slo)
    # A worker may materialize the same three defaults in an explicit SLO map.
    # Every one of those caller fields must be absent, with an exactly equal
    # numeric stored value. The complete metadata SLO must agree too; changed
    # thresholds, caller nulls, extra fields or unrelated differences remain
    # fatal. This branch returns the exact stored plan for SQLite hash binding.
    caller_slo = plan.get("slo_limits")
    explicit_default_aliases = (isinstance(caller_slo, dict)
                                and isinstance(original_slo, dict)
                                and not any(key in caller_slo for key in DEFAULT_AGENT_SLO))
    if explicit_default_aliases:
        if any(key not in original_slo
               or type(original_slo[key]) not in (int, float)
               or isinstance(original_slo[key], bool)
               or original_slo[key] != value for key, value in DEFAULT_AGENT_SLO.items()):
            raise RuntimeError("Agent 原审计 SLO/计划 SHA 不允许恢复推断")
        alias_comparable = dict(comparable)
        alias_comparable["slo_limits"] = dict(caller_slo, **{
            key: original_slo[key] for key in DEFAULT_AGENT_SLO})
        if alias_comparable != original_comparable:
            raise RuntimeError("Agent 恢复计划与原审计计划身份不符")
        if (stored_slo != original_slo
                or metadata["plan_sha256"] != audit_plan_contract(original)[1]):
            raise RuntimeError("Agent 原审计 SLO/计划 SHA 不允许恢复推断")
        return copy.deepcopy(original)
    reverify_recovery = False
    if comparable != original_comparable:
        differences = {key for key in comparable.keys() | original_comparable.keys()
                       if comparable.get(key) != original_comparable.get(key)}
        if default_slo_recovery:
            raise RuntimeError("Agent 恢复计划与原审计计划身份不符")
        audit_root = Path(path).resolve().parent.parent
        isolated_reverify_binding(
            plan, original, audit_root, int(metadata["concurrency"]))
        if differences != {"outputs_dir", "reverify_attempt"}:
            raise RuntimeError("Agent 恢复计划与原审计计划身份不符")
        reverify_recovery = True
    replay_plan = copy.deepcopy(original if reverify_recovery else plan)
    if "slo_limits" not in replay_plan:
        replay_plan["slo_limits"] = copy.deepcopy(original_slo)
    replay_sanitized, replay_sha = audit_plan_contract(replay_plan)
    if (original != replay_sanitized or metadata["plan_sha256"] != replay_sha
            or json.loads(metadata["slo_limits"]) != replay_plan["slo_limits"]):
        raise RuntimeError("Agent 原审计 SLO/计划 SHA 不允许恢复推断")
    return replay_plan


def isolated_reverify_binding(
        main_plan: dict, stored_plan: dict, audit_root: Path, concurrency: int) -> None:
    """Anchor a main-plan recovery to the exact valid child stored in SQLite."""
    if (int(main_plan.get("reverify_attempt") or 0) != 0
            or stored_plan.get("reverify_attempt") != 1):
        raise RuntimeError("Agent 恢复计划与原审计计划身份不符")
    if main_plan.get("exploration_mode") == "capacity_scan":
        from capacity_scan_policy import validate_plan
        if (validate_plan(main_plan)
                or validate_plan(stored_plan, execution=True)):
            raise RuntimeError("Agent 恢复计划与原审计计划身份不符")
    root = Path(str(main_plan.get("outputs_dir") or "")).resolve()
    isolated = root / f"reverification_c{concurrency}"
    expected_root = isolated / main_plan["sid"]
    if (Path(str(stored_plan.get("outputs_dir") or "")).resolve() != isolated
            or audit_root.resolve() != expected_root
            or stored_plan.get("sid") != main_plan.get("sid")):
        raise RuntimeError("Agent 恢复计划与原审计计划身份不符")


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
    """任务 Busy E2E uses the task target, never the request-level percentile."""
    return slo_limit(slo, "task_e2e_p95_ms",
                     60000.0 if slo.get("e2e_p95_ms") is None
                     else float(slo["e2e_p95_ms"]))


def request_latency_pass(ttft, tpot, lat, slo):
    """Sample-level Goodput constraints are separate from window percentiles.

    TTFT and TPOT retain the per-call thresholds of the established Goodput
    rule. A whole five-turn task's E2E target is not a single-call hard limit.
    An independently configured request_e2e_max_ms is the only E2E per-call
    constraint; window e2e_p95_ms remains a cohort statistic, never a mask.
    """
    if ttft is None or tpot is None or lat is None:
        return False
    if ttft > slo_limit(slo, "request_ttft_max_ms", 1500):
        return False
    if tpot > slo_limit(slo, "request_tpot_max_ms", 30):
        return False
    request_limit = slo.get("request_e2e_max_ms")
    return request_limit is None or lat <= float(request_limit)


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


def stream_chat(url, key, model, messages, max_tokens, timeout=180, tool_choice=None):
    result = {"ttft_ms": None, "lat_ms": None, "in_tok": 0, "out_tok": 0,
              "cached_tok": 0, "cache_usage_observed": False, "itl_ms": None,
              "error": None, "error_detail": None, "content": "", "finish_reason": None,
              "content_chars": 0, "reasoning_chars": 0, "token_output_channel": None}
    t0 = time.perf_counter()
    if tool_choice not in {None, "none"}:
        raise ValueError("模拟上下文场景只允许显式 tool_choice=none，不执行模型工具")
    body = {"model": model, "messages": messages, "max_tokens": max_tokens,
            "temperature": 0.0, "stream": True,
            "stream_options": {"include_usage": True},
            "ignore_eos": True, "min_tokens": max_tokens}
    if tool_choice is not None:
        body["tool_choice"] = tool_choice
    body = json.dumps(body).encode()
    req = urllib.request.Request(url, data=body, headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json",
        "Accept": "text/event-stream"})
    ttft = None
    done_seen = False
    usage = {}
    events = []
    terminal_events = []
    # A connection-establishment failure has no response tail, but still needs
    # bounded failure diagnostics. Do not let its missing tail mask the URLError.
    buf = b""
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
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
                        done_seen = True
                        continue
                    try:
                        data = json.loads(payload.decode())
                    except (UnicodeDecodeError, ValueError):
                        continue
                    terminal_events.append({
                        "choices": [{"finish_reason": choice.get("finish_reason"),
                            "delta_fields": sorted((choice.get("delta") or {}))}
                            for choice in data.get("choices") or []],
                        "has_usage": isinstance(data.get("usage"), dict),
                        "event_fields": sorted(data),
                    })
                    if len(terminal_events) > 12:
                        terminal_events.pop(0)
                    if data.get("error"):
                        raise ValueError(f"stream error {str(data['error'])[:800]}")
                    u = data.get("usage")
                    if isinstance(u, dict):
                        usage.update(u)
                    for choice in data.get("choices") or []:
                        delta = choice.get("delta") or {}
                        for key in ("content", "reasoning_content"):
                            text = delta.get(key)
                            if isinstance(text, str) and text:
                                result[key + "_chars" if key == "content" else "reasoning_chars"] += len(text)
                                result["content"] += text
                                result["token_output_channel"] = ("mixed_content_reasoning"
                                    if result["content_chars"] and result["reasoning_chars"]
                                    else ("content" if result["content_chars"] else "reasoning_content"))
                                if ttft is None:
                                    ttft = (time.perf_counter() - t0) * 1000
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
                      stream_terminal_observed=done_seen and result["finish_reason"] is not None,
                      usage_observed=bool(usage) and usage.get("prompt_tokens") is not None
                      and usage.get("completion_tokens") is not None,
                      cache_usage_observed=bool(usage) and cached is not None,
                      in_tok=usage.get("prompt_tokens") or 0,
                      out_tok=usage.get("completion_tokens") or 0,
                      cached_tok=cached or 0,
                      itl_ms=statistics.mean([(b - a) * 1000 for a, b in zip(events, events[1:])])
                      if len(events) > 1 else None)
        if not done_seen or not result["finish_reason"]:
            result.update(error="stream_integrity_error",
                          error_detail="stream lacks an explicit finish_reason and [DONE] terminal marker")
        elif not result["out_tok"] or not result["in_tok"]:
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
    if result["error"] is not None:
        # Network/HTTP failures legitimately have no finish_reason or [DONE].
        # Preserve the observed timing and bounded wire diagnostics without
        # turning them into successful usage or stream-terminal evidence.
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
        if cached is None:
            cached = usage.get("cached_tokens")
        if cached is None:
            cached = usage.get("prompt_cache_hit_tokens")
        lat = (time.perf_counter() - t0) * 1000
        result.update(lat_ms=lat, ttft_ms=ttft if ttft is not None else lat,
                      stream_terminal_observed=bool(done_seen and result["finish_reason"]),
                      usage_observed=bool(usage) and usage.get("prompt_tokens") is not None
                      and usage.get("completion_tokens") is not None,
                      cache_usage_observed=bool(usage) and cached is not None,
                      itl_ms=statistics.mean([(b - a) * 1000 for a, b in zip(events, events[1:])])
                      if len(events) > 1 else None)
        if result["usage_observed"]:
            result.update(in_tok=usage["prompt_tokens"], out_tok=usage["completion_tokens"],
                          cached_tok=cached or 0)
        result["stream_response_evidence"] = {
            "terminal_sse_tail": buf.decode("utf-8", "replace")[-4000:],
            "usage_fields": sorted(usage), "terminal_events": terminal_events,
            "usage_numbers": {key: value for key, value in usage.items()
                if isinstance(value, (int, float)) and not isinstance(value, bool)},
        }
    return result


def make_messages(system, history, user_q, plan=None):
    """The wire message list remains ordinary OpenAI JSON with complete history."""
    return [{"role": "system", "content": system}, *history,
            {"role": "user", "content": user_q}]


def simulated_context(turn, plan, corpus=None):
    from corpus_synth import load_tokenizer, token_count
    tokenizer = load_tokenizer(plan.get("tokenizer_path"))
    target = int(plan.get("tool_output_tokens") or 0)
    if target <= 0:
        raise RuntimeError("tool_output_tokens 必须为正")
    for attempt in range(8):
        words = ["Synthetic", "tool", "output", f"turn-{turn}", "probe", str(attempt)] + ["result"] * target
        tokens = tokenizer.encode(" ".join(words), add_special_tokens=False)
        text = tokenizer.decode(tokens[:target])
        if token_count(tokenizer, text) == target:
            return text
    raise RuntimeError("合成 tool 未能精确匹配目标 token 数")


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
"tasks": [], "requests": [], "unterminated_failed_requests": 0,
        "requests_with_expected_tool_context": 0,
             "stream_integrity_evidence_success": 0, "stream_integrity_missing_success": 0}


def init_audit(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path, check_same_thread=False)
    con.execute("create table request_trace (ts real,worker int,session_id text,turn int,relative_s real,"
                "prompt_tokens int,completion_tokens int,cached_tokens int,ttft_ms real,lat_ms real,"
                "error text,http_status int,error_detail text,finish_reason text,content_chars int,"
                "response_sha256 text,history_verified int,request_audit text,response_audit text,trace_audit text,"
                "itl_ms real,usage_observed int,cache_usage_observed int,request_structure_sha256 text,"
                "stream_terminal_observed int,parent_request_sha256 text,parent_response_sha256 text,"
                "parent_response text,tool_context_valid int,expected_tool_messages_per_task int)")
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
        meta_rows = con.execute("select key,value from audit_meta").fetchall()
        # t_start 来自同一执行器的元数据；不能由最早请求完成时间猜预热窗。
        metadata_rows = dict(meta_rows)
        if set(metadata_rows) != AUDIT_META_KEYS:
            raise RuntimeError("Agent 审计元数据不完整")
        try:
            t0 = float(metadata_rows["t_start"])
            warmup = float(metadata_rows["warmup_s"])
            measure = float(metadata_rows["measure_s"])
        except (KeyError, TypeError, ValueError):
            raise RuntimeError("Agent 审计起点/warmup_s/measure_s 必须为数值，不得与用户停顿混用") from None
        if t0 <= 0 or warmup < 0 or measure <= 0 or metadata_rows["audit_contract"] not in {"agent-audit-v1", "agent-audit-v2"}:
            raise RuntimeError("Agent 审计起点/窗口/合同无效")
        contract = metadata_rows["audit_contract"]
        expected_columns = REQUEST_COLUMNS if contract == "agent-audit-v2" else LEGACY_REQUEST_COLUMNS
        if set(expected_columns) != info["request_trace"] or set(TASK_COLUMNS) != info["task_trace"]:
            raise RuntimeError("Agent 审计 schema 不符合 " + contract)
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
        requests = []
        for values in con.execute("select * from request_trace order by ts,worker,session_id,turn"):
            row = dict(zip(expected_columns, values))
            for source, target in (("request_audit", "message_audit"),
                                   ("response_audit", "message_response"),
                                   ("trace_audit", "trace_audit")):
                value = row.pop(source)
                row[target] = json.loads(value) if isinstance(value, str) else value
            if "parent_response" in row:
                row["parent_response"] = (json.loads(row["parent_response"])
                    if isinstance(row["parent_response"], str) else row["parent_response"])
            # v1 没有本轮链式上下文/独立终止列，不能把 v2 的推断或 Goodput
            # 约束倒灌给旧库；缺 finish_reason 的坏流仍不能恢复成技术成功。
            if contract == "agent-audit-v1":
                row.setdefault("tool_context_valid", False)
                row.setdefault("expected_tool_messages_per_task", None)
                row["stream_terminal_observed"] = bool(row.get("error") or row.get("finish_reason"))
            requests.append(row)
        explicit_fixed_context = metadata_rows["audit_contract"] == "agent-audit-v2"
        if explicit_fixed_context and plan is None:
            raise RuntimeError("本轮 Agent 重放必须提供原计划")
        if plan is not None and plan.get("tool_execution") == "simulated_context_only":
            if not explicit_fixed_context:
                raise RuntimeError("固定 Agent 不得使用没有完整结构证明的旧审计")
            # History validation adds replay fields to its input. Preserve raw
            # terminal-observation fields for the subsequent accounting loop.
            validate_request_history([dict(row) for row in requests], plan)
            expected_tools = int((plan.get("session_template") or {}).get("turns") or 0)
            if expected_tools > 0:
                expected_tools -= 1
            for item in requests:
                trace = (json.loads(item["trace_audit"]) if isinstance(item["trace_audit"], str)
                         else item["trace_audit"])
                if item["tool_context_valid"] not in (0, 1, True, False):
                    raise RuntimeError("Agent 合成上下文必须为明确布尔观测值")
                item["tool_context_valid"] = bool(item["tool_context_valid"])
                if item["stream_terminal_observed"] not in (0, 1, True, False):
                    raise RuntimeError(f"Agent 流终止必须为明确布尔观测值: {item['worker']}/{item['session_id']}/turn={item['turn']}")
                terminal = bool(item["finish_reason"] and item["stream_terminal_observed"])
                if terminal != bool(item["stream_terminal_observed"]):
                    raise RuntimeError("Agent finish_reason 与 [DONE] 原始观测不一致: "
                                       f"worker={item['worker']} session={item['session_id']} turn={item['turn']}")
                if not terminal and not item["error"]:
                    raise RuntimeError("固定 Agent 成功请求必须有 finish_reason 和 [DONE] 终止证明: "
                                       f"worker={item['worker']} session={item['session_id']} turn={item['turn']}")
                # A real request-level failure has no successful stream ending.
                # It stays an error and can never enter successful TPM/Goodput;
                # the original complete-window result then enters anomaly review.
                item["unterminated_failed_request"] = bool(item["error"] and not terminal)
                if item["expected_tool_messages_per_task"] != expected_tools:
                    raise RuntimeError("Agent 每任务合成工具消息数不符")
                item["expected_tool_messages_per_task"] = expected_tools
                if not item["tool_context_valid"] or item["parent_request_sha256"] != (
                        trace.get("previous_request_structure_sha256")):
                    raise RuntimeError("Agent 上下文证明或父请求 SHA 不一致")
                if item["parent_response_sha256"] != (
                        trace.get("previous_response_sha256")):
                    raise RuntimeError("Agent 父响应 SHA 不一致")
                if item["parent_response"] != trace.get("parent_response"):
                    raise RuntimeError("Agent 父响应原始行与历史链不一致")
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
                if (plan is not None
                        and plan.get("tool_execution") == "simulated_context_only"
                        and request["stream_terminal_observed"] not in (0, 1)):
                    raise RuntimeError("Agent 审计缺原始流终止布尔观测状态")
                request["stream_terminal_observed"] = bool(request["stream_terminal_observed"])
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
                if not success and not usage_observed:
                    # A failed request may have no usage; do not turn its
                    # evidence-only row into a fabricated successful Goodput row.
                    tpot = None
                request.update({
                    "in": request["prompt_tokens"], "out": request["completion_tokens"],
                    "cached": request["cached_tokens"], "cache_observed": cache_observed,
                    "usage_observed": usage_observed,
                    "slo": slo, "tpot": tpot, "itl": request["itl_ms"],
                    "ttft": ttft, "lat": lat,
                    "tool_context_required": (plan is not None
                        and plan.get("tool_execution") == "simulated_context_only")})
                for bucket in ((stats, steady) if t0 + warmup <= request["ts"] < t0 + warmup + measure
                               else (stats,)):
                    # The in-memory verdict is window-local and is not a raw
                    # SQLite column; live execution uses the same return value.
                    _request_record(bucket, dict(request))
                goodput += int(_request_record(new_bucket(), dict(request)))
                tokens["in"] += request["prompt_tokens"] or 0
                tokens["out"] += request["completion_tokens"] or 0
                tokens["cached"] += request["cached_tokens"] or 0
                tokens["usage_complete"] &= usage_observed
                tokens["cache_usage_complete"] &= cache_observed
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
                differences = {
                    "goodput_requests": (task["goodput_requests"], goodput),
                    "goodput_task": (bool(task["goodput_task"]), expected_goodput_task),
                    "prompt_tokens": (task["prompt_tokens"], tokens["in"]),
                    "completion_tokens": (task["completion_tokens"], tokens["out"]),
                    "cached_tokens": (task["cached_tokens"], tokens["cached"] if tokens["cache_usage_complete"] else None),
                    "usage_complete": (bool(task["usage_complete"]), tokens["usage_complete"]),
                    "cache_usage_complete": (bool(task["cache_usage_complete"]), tokens["cache_usage_complete"]),
                }
                differences = {key: value for key, value in differences.items() if value[0] != value[1]}
                raise RuntimeError("Agent 审计任务 Token/SLO 与逐请求不一致: "
                                   f"worker={task['worker']} session={task['session_id']} fields={differences}")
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
    slot = 0
    max_tasks = plan.get("max_natural_tasks")
    if max_tasks is not None and (isinstance(max_tasks, bool)
                                  or not isinstance(max_tasks, int) or max_tasks <= 0):
        raise ValueError("max_natural_tasks 必须为正整数，不能在第一任务关闭后开始第二个任务")
    while time.time() < ends_at and (max_tasks is None or slot < max_tasks):
        slot += 1
        sid = f"w{wid}-s{slot}"
        sess = choose(corpus)
        history = []
        busy = calls = errors = goodput_request_count = 0
        task_tokens = {"in": 0, "out": 0, "cached": 0, "cached_observed": None,
                       "usage_complete": True, "cache_usage_complete": True}
        task_started = time.time()
        previous_request_info = {"request": None, "response": None}
        for turn in range(n_turns):
            # ends_at 只阻止 worker 创建下一项任务；已派发任务的所有回合自然闭合。
            user = sess["turns"][turn % len(sess["turns"])]
            if plan.get("tool_execution") == "simulated_context_only":
                messages = make_messages(sess["system"], history, user, plan)
                validate_fixed_agent_context(messages, plan, turn)
            else:
                messages = make_messages(sess["system"], history, user)
            previous_assistant = [item for item in history if item["role"] == "assistant"]
            previous = previous_assistant[-1]["content"] if previous_assistant else None
            if turn > 0 and previous is None:
                raise AssertionError("后续轮次缺本会话真实前序 assistant 响应")
            if (plan.get("tool_execution") == "simulated_context_only"
                    and turn > 0 and history[-1]["role"] != "tool"):
                raise AssertionError("固定五轮历史不是真实 assistant 后的合成 tool 消息")
            r = stream_chat(plan["url"], key, plan["model"], messages, max_tokens, timeout=timeout,
                tool_choice="none" if plan.get("tool_execution") == "simulated_context_only" else None)
            finished = time.time()
            # 保留未经预热裁剪的相对时刻；预热请求不能错误落在 steady 的 0 秒边界。
            elapsed_relative = finished - t_start - warmup_s
            lat, ttft, err = r["lat_ms"], r["ttft_ms"], r["error"]
            stream_terminal_observed = bool(r.get("finish_reason") and r.get("stream_terminal_observed"))
            if err is None and not stream_terminal_observed:
                err = "stream_integrity_error"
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
            keep = slot == 1
            trace = request_trace_chain(
                messages, plan, turn,
                previous_request_sha=(previous_request_info["request"] if turn else None),
                previous_response_sha=(previous_request_info["response"] if turn else None))
            if turn:
                trace["parent_response"] = {
                    "content": previous,
                    "request_structure_sha256": previous_request_info["request"],
                }
            relative = elapsed_relative
            tpot = ((lat - ttft) / max(1, r["out_tok"] - 1)
                    if success and lat is not None and ttft is not None else None)
            slo = plan.get("slo_limits") or {}
            tool_context_valid = (plan.get("tool_execution") == "simulated_context_only"
                                  and trace.get("tool_context") == "synthetic_not_executed"
                                  and trace.get("request_structure_sha256") == request_structure_sha256(messages)
                                  and (validate_fixed_agent_context(messages, plan, turn) or True))
            # 普通 legacy 会话没有合成 tool 上下文，其 Goodput 不得被
            # simulated_context-only 合同的额外约束误判为失败。
            tool_context_required = plan.get("tool_execution") == "simulated_context_only"
            request_pass = bool(
                success and r.get("usage_observed")
                and (not tool_context_required or tool_context_valid)
                and stream_terminal_observed is True
                and ttft is not None and not err
                and request_latency_pass(ttft, tpot, lat, slo))
            if request_pass:
                goodput_request_count += 1
            trace["tool_context_valid"] = tool_context_valid
            trace["model_output_evidence"] = {key: r.get(key) for key in
                ("content_chars", "reasoning_chars", "token_output_channel")}
            if not success:
                trace["stream_response_evidence"] = r.get("stream_response_evidence") or {
                    "terminal_sse_tail": "", "usage_fields": [],
                    "note": "pre-terminal HTTP/network error has no successful usage response"}
            with _LOCK:
                for b in _buckets(stats, steady, finished, t_start, warmup_s, steady_end):
                    actual_pass = _request_record(b, {
                        "ts": finished, "session_id": sid, "turn": turn,
                        "relative_s": relative, "in": r["in_tok"], "out": r["out_tok"],
                        "cached": r.get("cached_tok"), "cache_observed": bool(r.get("cache_usage_observed")),
                        "usage_observed": bool(r.get("usage_observed")), "slo": slo,
                        "ttft": ttft, "lat": lat, "tpot": tpot, "itl": r.get("itl_ms"),
                        "error": err, "goodput": request_pass,
                        "tool_context_required": tool_context_required,
                        "tool_context_valid": tool_context_valid,
                        "expected_tool_messages_per_task": (int(plan["turns"]) - 1
                            if plan.get("tool_execution") == "simulated_context_only" else None),
                    "stream_terminal_observed": stream_terminal_observed})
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
                   "response_audit": json.dumps({"content": r["content"],
                       "parent_content": previous or "",
                       "request_failed": bool(err)}, ensure_ascii=False) if keep else None,
                   "trace_audit": json.dumps(trace, ensure_ascii=False),
                   "itl_ms": r.get("itl_ms"),
                   "usage_observed": int(bool(r.get("usage_observed"))),
                   "cache_usage_observed": int(bool(r.get("cache_usage_observed"))),
                   "request_structure_sha256": request_structure_sha256(messages),
                   "stream_terminal_observed": int(stream_terminal_observed),
                   "parent_request_sha256": trace["previous_request_structure_sha256"],
                   "parent_response_sha256": trace["previous_response_sha256"],
                   "parent_response": json.dumps(trace.get("parent_response"), ensure_ascii=False),
                          "tool_context_valid": tool_context_valid,
                   "expected_tool_messages_per_task": (int(plan["turns"]) - 1
                       if plan.get("tool_execution") == "simulated_context_only" else None)})
            if not success:
                errors += 1
                break
            previous_request_info = {"request": trace["request_structure_sha256"], "response": sha}
            assistant = {"role": "assistant", "content": r["content"]}
            if plan.get("tool_execution") == "simulated_context_only":
                assistant, tool = synthetic_tool_association(turn)
                assistant["content"] = r["content"]
                tool["content"] = synthetic_tool_content(turn, plan)
            history.extend([{"role": "user", "content": user}, assistant])
            if plan.get("tool_execution") == "simulated_context_only":
                history.append(tool)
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
    # error stays the immutable upstream result; processing_error adds the
    # client's derived rejection without ever counting a single request twice.
    effective_error = request.get("processing_error")
    if effective_error is None:
        effective_error = request["error"] or (
            None if request.get("stream_terminal_observed") else "stream_integrity_error")
    error = effective_error
    request["processing_error"] = effective_error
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
                  and request.get("stream_terminal_observed")
                  and (request.get("tool_context_required") is not True
                       or request.get("tool_context_valid"))
                  and request_latency_pass(ttft, request["tpot"], lat, slo))
    request["goodput"] = passes
    b["requests"].append(request)
    if request.get("tool_context_required") is True:
        b["requests_with_expected_tool_context"] += int(bool(request.get("tool_context_valid")))
    elif "tool_context_valid" in request:
        # v1 普通会话的工具字段不是本轮五轮合同的认证证据。
        b["requests_with_expected_tool_context"] += int(bool(request.get("tool_context_valid")))
    if not request.get("stream_terminal_observed") and not request.get("error"):
        # An upstream-success response lacking terminal evidence is one derived
        # rejection, even though it never enters the technical-success subset.
        b["stream_integrity_missing_success"] += 1
    if error:
        b["unterminated_failed_requests"] += int(not request.get("stream_terminal_observed"))
        return False
    b["cache_usage_success"].append(bool(request["cache_observed"]))
    # SQLite stores booleans as the integers 0/1. Treat either representation
    # identically; successful rows have already passed the truthiness check.
    terminal_evidence = bool(request.get("stream_terminal_observed"))
    b["stream_integrity_evidence_success"] += int(terminal_evidence)
    b["stream_integrity_missing_success"] += int(not terminal_evidence)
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
    if any(row.get("error") != row.get("processing_error")
           and (row.get("error") is not None or row.get("processing_error") is not None)
           for row in b["requests"]):
        raise RuntimeError("Agent 派生流错误与原始错误身份不一致")
    session_count = b["sessions_completed"]
    tpot = [(la - tf) / max(1, out - 1) for la, tf, out in zip(b["lat"], b["ttft"], b["out_tok"])]
    # 上游/网络错误保存在不可变 error 中；processing_error 是客户端完整性
    # 拒绝的有效统计身份。一个请求只能因二者其一进入失败分母。
    successful_rows = [row for row in b["requests"]
                       if not row.get("processing_error", row["error"])]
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
        "expected_tool_messages_per_task": next((row["expected_tool_messages_per_task"]
            for row in b["requests"] if "expected_tool_messages_per_task" in row), None),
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
        "input_tpm": round(input_total * 60 / span, 3) if span > 0 else None,
        "output_tpm": round(output_total * 60 / span, 3) if span > 0 else None,
        "total_tpm": round((input_total + output_total) * 60 / span, 3) if span > 0 else None,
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
        "goodput_request_policy": "technical_success_with_complete_usage_terminal_and_optional_history;all_calls_pass_request_ttft_tpot_and_optional_request_e2e_max;task_busy_e2e_p95_target_separate_from_window_percentiles",
        "successful_tasks_per_min": round(b["sessions_success"] * 60 / span, 2) if span > 0 else None,
        "goodput_tasks_per_min": round(b["goodput_tasks"] * 60 / span, 2) if span > 0 else None,
        "turns_per_session_avg": round(statistics.mean(b["session_turns"]), 1) if b["session_turns"] else None,
        "model_calls_per_session_avg": round(statistics.mean(b["session_calls"]), 1) if b["session_calls"] else None,
        "goodput_output_tokens": sum(b["goodput_output"]),
        "goodput_input_tokens": sum(b["goodput_input"]),
        "goodput_input_tpm": round(sum(b["goodput_input"]) * 60 / span, 3) if span > 0 else None,
        "goodput_output_tpm": round(sum(b["goodput_output"]) * 60 / span, 3) if span > 0 else None,
        "goodput_total_tpm": round((sum(b["goodput_input"]) + sum(b["goodput_output"]))
                                   * 60 / span, 3) if span > 0 else None,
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
        "cache_observed_input_tokens": cache_observed_inputs if not cache_unknown else None,
        "latency_evidence_success": sum(
            1 for row in successful_rows
            if all(row.get(key) is not None for key in ("ttft", "tpot", "lat", "in", "out"))),
        "latency_evidence_from_goodput_subset": True,
        "natural_terminal_tasks": len(b["tasks"]),
        "requests_with_expected_tool_context": b["requests_with_expected_tool_context"],
        "stream_integrity_evidence_success": b["stream_integrity_evidence_success"],
        "stream_integrity_missing_success": b["stream_integrity_missing_success"],
        "unterminated_failed_requests": b["unterminated_failed_requests"],
        "task_denominator_scope": "effective_window_naturally_terminal_success_failed_partial",
        "goodput_task_cache_usage_count": sum(b["goodput_task_cache_usage_complete"]),
        "cache_usage_missing": len(b["cache_usage"]),
        "task_cache_accounting": ("all_complete_tasks_observed" if task_cache_complete
                                  else "unknown_missing_cache_usage_not_filled_with_zero"),
        "simulated_tool_context": any(row.get("tool_context_required") for row in b["requests"]),
        "tool_p95_ms": None,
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
    if plan.get("tool_execution") == "simulated_context_only":
        # Complete real import and initialization before health/dispatch/workers.
        # This is offline work only; every synthetic turn still reuses the same
        # exact token-bound tool payload rather than approximating its length.
        from corpus_synth import load_tokenizer
        for turn in range(int(plan["turns"]) - 1):
            synthetic_tool_content(turn, plan)
        if load_tokenizer(plan.get("tokenizer_path")) is None:
            raise RuntimeError("Agent tokenizer cannot be empty before dispatch")
    if plan.get("agent_corpus_manifest") is not None:
        # main() generated this exact bound corpus. An execute() caller with a
        # custom manifest also explicitly binds its own supplied input. Never
        # discard either one and silently regenerate unbound prompt bytes.
        bound, provenance = run_scoped_corpus(plan, corpus=corpus)
        if bound != corpus or provenance.get("corpus_binding") not in {
                "generated_run_namespace", "supplied_corpus_manifest"}:
            raise RuntimeError("Agent supplied corpus and its immutable namespace binding differ")
    duration = int(plan.get("duration") or 900)
    measure = int(plan.get("measure_s") or duration)
    warmup_value = plan.get("discard_s")
    if not isinstance(warmup_value, (int, float)) or isinstance(warmup_value, bool) or warmup_value < 0:
        raise ValueError("discard_s 必须为非负窗口秒数；用户停顿只使用 think_time_s")
    warmup = int(warmup_value)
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
        ("audit_contract", "agent-audit-v2" if plan.get("tool_execution") == "simulated_context_only" else "agent-audit-v1")])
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
        steady_flat.update(discard_s=warmup, measure_s=measure,
                           natural_terminal_tasks_audited=True)
        result = {"sid": plan["sid"], "concurrency": conc, "status": "completed",
                  "model": plan["model"], "form": "agent",
                  "concurrency_contract": result_contract(plan),
                  "schema_version": "capacity-v4", "t_start": t0, "t_end": time.time(),
                  "reverify_attempt": int(plan.get("reverify_attempt") or 0),
                  "duration_planned": duration, "warmup_planned": warmup,
                  "elapsed_s": elapsed, "wall_s": elapsed, "discard_s": warmup,
                  "measure_s": measure, "slo_profile": plan.get("slo_profile"),
                  "cache_state": plan.get("cache_state"), "form": "agent",
                  "capacity_unit": plan.get("capacity_unit"), "max_tokens": plan["max_tokens"],
                  "session_template": plan.get("session_template"), "flat": flat, "steady": steady_flat,
                  "model": plan["model"], "url": plan["url"], "errors_by_type": {},
                  "audit_file": os.path.basename(audit_path),
                  "observed_system_validated_against_run_scoped_corpus": bool(plan.get("agent_corpus_manifest"))}
        if duration < 900:
            result["flat"]["sample_flag"] = "短窗冒烟；禁止纳入正式 C*、goodput 或 SLO 结论"
            result["steady"]["sample_flag"] = result["flat"]["sample_flag"]
        mins = int(plan.get("min_success_requests") or 0)
        if mins and steady_flat["success"] < mins:
            advisory = f"稳态成功请求 {steady_flat['success']} < {mins}，分位数低置信度"
            result["flat"]["sample_flag"] = advisory
            result["steady"]["sample_flag"] = advisory
        # 关闭 writers 后才固化审计身份；JSON 是派生摘要，审计是原始证据。
        _AUDIT["con"].commit()
        _AUDIT["con"].close()
        _AUDIT["con"] = None
        replay_metadata = _read_audit_metadata(audit_path)
        replayed = replay_audit(audit_path, plan)
        replay_flat = aggregate(replayed[0], elapsed, t0)
        replay_steady = aggregate(replayed[1], measure, t0, measure_s=measure, discard_s=warmup)
        replay_steady.update(discard_s=warmup, measure_s=measure,
                             natural_terminal_tasks_audited=True)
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
        result.update(audit_contract=replay_metadata["audit_contract"], audit_sha256=sha256_file(audit_path),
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


def run_scoped_corpus(plan, corpus=None):
    """Bind either a generated run namespace or explicitly supplied corpus bytes.

    Legacy plans deliberately retain their original bytes. A separate
    reproduction/replay manifest can bind caller-supplied deterministic bytes;
    it does not authorize changing the normal production run namespace. Token
    accounting always uses server usage, never this local prompt computation.
    """
    from corpus_synth import generate
    manifest = plan.get("agent_corpus_manifest")
    if manifest is not None and corpus is not None:
        required = {"schema", "scenario_id", "run_id", "corpus_sha256"}
        # External/replay inputs have a four-field binding; generated inputs
        # retain the full namespace/seed/size manifest. Current execute() inputs
        # are deeply copied so namespace decoration cannot mutate the caller.
        external_manifest = set(manifest) == required
        if (manifest.get("schema") != "agent-run-scoped-corpus-v1"
                or manifest.get("scenario_id") != plan.get("sid")
                or manifest.get("run_id") != plan.get("run_id")
                or not external_manifest and set(manifest) != required | {
                    "seed", "system_scale", "sessions", "namespace_sha256", "system_marker_sha256"}):
            raise RuntimeError("Agent supplied-corpus manifest does not match this plan identity")
        corpus = copy.deepcopy(corpus)
        if not external_manifest:
            namespace = json.dumps({"scenario_id": manifest["scenario_id"], "run_id": manifest["run_id"]},
                                   ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            marker = "\n[measurement-namespace:" + namespace + "]\n"
            if (hashlib.sha256(namespace.encode()).hexdigest() != manifest.get("namespace_sha256")
                    or hashlib.sha256(marker.encode()).hexdigest() != manifest.get("system_marker_sha256")
                    or manifest.get("seed") != int(plan.get("seed") or 20261103)
                    or manifest.get("system_scale") != int(plan.get("system_scale") or 1600)
                    or manifest.get("sessions") != len(corpus)):
                raise RuntimeError("Agent generated namespace or size does not match supplied input")
            for index, session in enumerate(corpus):
                if not session["system"].startswith(marker + "session=" + str(index) + "\n"):
                    raise RuntimeError("Agent generated input lacks its exact indexed namespace marker")
        digest = hashlib.sha256(json.dumps(corpus, ensure_ascii=False,
                                           sort_keys=True).encode()).hexdigest()
        if manifest.get("corpus_sha256") != digest:
            raise RuntimeError("Agent supplied corpus differs from its immutable prompt digest")
        return corpus, dict(manifest, corpus_binding=(
            "supplied_corpus_manifest" if external_manifest else "generated_run_namespace"))
    corpus = generate(n_sessions=int(plan.get("agent_sessions") or 64),
                      seed=int(plan.get("seed") or 20261103),
                      system_scale=int(plan.get("system_scale") or 1600)) \
        if corpus is None else copy.deepcopy(corpus)
    if manifest is None:
        return corpus, None
    if (manifest.get("schema") != "agent-run-scoped-corpus-v1"
            or manifest.get("scenario_id") != plan.get("sid")
            or manifest.get("run_id") != plan.get("run_id")
            or manifest.get("seed") != int(plan.get("seed") or 20261103)
            or manifest.get("system_scale") != int(plan.get("system_scale") or 1600)
            or manifest.get("sessions") != len(corpus)):
        raise RuntimeError("Agent corpus namespace, seed and run identity are not bound to this plan")
    namespace = json.dumps({"scenario_id": manifest["scenario_id"], "run_id": manifest["run_id"]},
                           ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if hashlib.sha256(namespace.encode()).hexdigest() != manifest.get("namespace_sha256"):
        raise RuntimeError("Agent corpus namespace digest mismatch")
    marker = "\n[measurement-namespace:" + namespace + "]\n"
    if hashlib.sha256(marker.encode()).hexdigest() != manifest.get("system_marker_sha256"):
        raise RuntimeError("Agent corpus marker digest mismatch")
    for index, session in enumerate(copy.deepcopy(corpus)):
        session["system"] = marker + "session=" + str(index) + "\n" + session["system"]
        corpus[index]["system"] = session["system"]
    digest = hashlib.sha256(json.dumps(corpus, ensure_ascii=False,
                                       sort_keys=True).encode()).hexdigest()
    if digest != manifest.get("corpus_sha256"):
        raise RuntimeError("Agent corpus bytes differ from the plan's immutable prompt digest")
    return corpus, dict(manifest, corpus_binding="generated_run_namespace")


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
    corpus, _ = run_scoped_corpus(plan)
    if plan.get("tool_execution") == "simulated_context_only":
        # Preflight completes even when main()'s health check is bypassed by the
        # controller. Neither a worker nor the network sees a cold tokenizer.
        from corpus_synth import load_tokenizer
        for turn in range(int(plan["turns"]) - 1):
            synthetic_tool_content(turn, plan)
        if load_tokenizer(plan.get("tokenizer_path")) is None:
            raise RuntimeError("Agent tokenizer cannot be empty before health or dispatch")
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
