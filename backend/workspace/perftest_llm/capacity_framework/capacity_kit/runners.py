"""Deterministic synthetic rehearsal and streaming OpenAI-compatible workload."""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import math
import os
import random
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from .contracts import canonical, sha_bytes, atomic_json


class TransportError(RuntimeError):
    def __init__(self, message, classification="transport", **evidence):
        super().__init__(message)
        self.classification = classification
        self.evidence = evidence


def _finish_transport(exc, digest, wall_start, raw_hasher=None):
    """Retain actual issue times, partial-stream identity and safe diagnostics."""
    return TransportError(
        exc.args[0] if exc.args else type(exc).__name__, exc.classification,
        **dict(exc.evidence, wall_start=wall_start, wall_end=time.time(),
               request_sha256=digest, terminal_observed=False,
               raw_response_sha256=raw_hasher.hexdigest() if raw_hasher else ""),
    )


def set_stream_read_timeout(response, timeout):
    """Use the documented socket hop; do not assume urllib's private fp stack."""
    hop = getattr(response, "fp", None)
    raw = getattr(hop, "raw", None)
    sock = getattr(raw, "_sock", None)
    if sock is None or not callable(getattr(sock, "settimeout", None)):
        raise TransportError("stream socket does not expose for explicit read timeout",
                             "runtime_incompatible")
    sock.settimeout(timeout)


def redact_json(value):
    """Persist bounded diagnostic metadata, never credentials or business content."""
    blocked = {"authorization", "api_key", "api_keys", "password", "messages",
               "prompt", "content", "text", "raw_response", "request_body"}
    def clean(item, depth=0):
        if depth > 5:
            return "<depth_limit>"
        if isinstance(item, dict):
            return {str(key)[:100]: ("<redacted>" if str(key).lower() in blocked else clean(val, depth + 1))
                    for key, val in item.items()}
        if isinstance(item, (list, tuple)):
            return [clean(val, depth + 1) for val in item[:16]]
        if isinstance(item, (str, int, float, bool)) or item is None:
            return item
        return type(item).__name__
    return clean(value)


class EvidenceHoldRequired(RuntimeError):
    """A classified measurement error holds the complete retained tier for diagnosis."""
    def __init__(self, message, tasks=None):
        super().__init__(message)
        self.tasks = tuple(tasks or ())


class UserStopRequested(RuntimeError):
    """The queue, not an agent or a duration watchdog, requested this stop."""
    def __init__(self, message, tasks=None):
        super().__init__(message)
        self.tasks = tuple(tasks or ())


def _default_stop_check(plan):
    from .queue import stop_requested
    return stop_requested(plan)


def request_body_digest(plan, messages, max_tokens):
    wire_messages = [{key: value for key, value in message.items()
                      if key in {"role", "content", "tool_call_id", "name"}}
                     for message in messages]
    payload = {"model": plan["model_id"], "messages": wire_messages,
               "max_tokens": max_tokens, "temperature": 0, "stream": True,
               "stream_options": {"include_usage": True}}
    return hashlib.sha256(canonical(payload).encode("utf-8")).hexdigest()


def validate_success(result, plan, messages, max_tokens):
    """Do not let a fake client or an adapter label an unterminated response complete."""
    if result.get("terminal_observed") is not True or not result.get("finish_reason"):
        raise TransportError("a successful response needs verified stream completion", "stream_integrity")
    if not isinstance(result.get("text"), str) or not result["text"]:
        raise TransportError("a successful response needs nonempty text", "stream_integrity")
    if not isinstance(result.get("response_id"), str) or not result["response_id"]:
        raise TransportError("a successful response needs a server identity", "stream_integrity")
    for name in ("raw_response_sha256", "response_text_sha256", "request_sha256"):
        if not isinstance(result.get(name), str) or len(result[name]) != 64:
            raise TransportError("missing request/response identity digest: " + name, "evidence")
    if result["request_sha256"] != request_body_digest(plan, messages, max_tokens):
        raise TransportError("request digest does not match the issued messages", "evidence")
    if result["response_text_sha256"] != sha_bytes(result["text"].encode("utf-8")):
        raise TransportError("response text digest does not match the actual text", "evidence")
    if result.get("cache_evidence_status") not in {"observed", "unknown"}:
        raise TransportError("cache evidence provenance is required", "evidence")
    cached = result.get("cached_tokens")
    if result["cache_evidence_status"] == "unknown":
        if cached is not None:
            raise TransportError("unknown cache evidence cannot assert a token count", "evidence")
    elif not isinstance(cached, int) or isinstance(cached, bool) or cached < 0:
        raise TransportError("observed cached tokens must be a nonnegative integer", "evidence")
    for name in ("input_tokens", "output_tokens"):
        value = result.get(name)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise TransportError("server usage must use nonnegative integers: " + name, "evidence")
    for name in ("duration_ms", "ttft_ms", "tpot_ms"):
        value = result.get(name)
        if not isinstance(value, (int, float)) or isinstance(value, bool) \
                or not math.isfinite(value) or value < 0:
            raise TransportError("invalid measured latency: " + name, "evidence")
    if result["ttft_ms"] > result["duration_ms"] \
            or (cached is not None and cached > result["input_tokens"]):
        raise TransportError("response timing or cache usage is inconsistent", "evidence")
    return True


class HTTPStreamClient:
    """One process-local factory; no key material reaches plans, logs or databases."""
    def __init__(self, plan, stop_check=None):
        self.plan = plan
        self.stop_check = stop_check or _default_stop_check
        runtime = plan["runtime"]
        if runtime["mode"] != "openai_http":
            raise ValueError("production client requires runtime.mode=openai_http")
        imports = dict(runtime.get("allowed_imports") or {})
        if imports.get("socket") != "socket" or imports.get("urllib.request") != "urllib.request":
            raise ValueError("network adapter requires the reviewed socket/urllib stdlib modules")
        source = runtime["source"]
        if socket.gethostname() != source["expected_hostname"]:
            raise PermissionError("execution host differs from the explicitly authorized load generator")
        credential_env = plan["target"]["credential_env"]
        self.key = os.environ.get(credential_env)
        self.url = plan["target"]["base_url"].rstrip("/") + "/chat/completions"
        if not self.key:
            raise PermissionError(f"secret is absent from environment variable {credential_env}")
        self.url = plan["target"]["base_url"].rstrip("/") + "/chat/completions"
        if not self.url.startswith(("http://", "https://")):
            raise ValueError("only explicitly configured HTTP(S) endpoints are supported")

    def stream(self, messages, max_tokens, evidence_root=None):
        wire_messages = [{key: value for key, value in message.items()
                          if key in {"role", "content", "tool_call_id", "name"}}
                         for message in messages]
        payload = {"model": self.plan["model_id"], "messages": wire_messages,
                   "max_tokens": max_tokens, "temperature": 0, "stream": True,
                   "stream_options": {"include_usage": True}}
        body = canonical(payload).encode("utf-8")
        digest = request_body_digest(plan=self.plan, messages=messages, max_tokens=max_tokens)
        request = urllib.request.Request(self.url, data=body, method="POST", headers={
            "Content-Type": "application/json", "Authorization": "Bearer " + self.key})
        connect_timeout = self.plan["execution"]["connect_timeout_s"]
        read_timeout = self.plan["execution"]["request_timeout_s"]
        started = time.monotonic()
        started_wall = time.time()
        raw_hasher = hashlib.sha256()
        try:
            # urllib applies one socket timeout to both connect and every read.
            # Persist and test both boundaries explicitly, rather than calling
            # the post-response request_timeout_s a one-shot total deadline.
            response = urllib.request.urlopen(request, timeout=connect_timeout)
            try:
                set_stream_read_timeout(response, read_timeout)
            except BaseException:
                response.close()
                raise
        except urllib.error.HTTPError as exc:
            classification = "gateway_admin_limit" if exc.code == 429 else "http_error"
            raise _finish_transport(
                TransportError(f"HTTP {exc.code}", classification, http_status=exc.code),
                digest, started_wall) from exc
        except TransportError as exc:
            raise _finish_transport(exc, digest, started_wall) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise _finish_transport(
                TransportError(type(exc).__name__, "connect_failure"),
                digest, started_wall) from exc
        usage = None
        response_id = None
        parts = []
        finish = None
        first_token = None
        token_times = []
        stream_done = False
        terminal_observed = False
        try:
            with response:
                for raw in response:
                    if self.stop_check(self.plan):
                        raise TransportError("explicit user stop acknowledged before another SSE event",
                                             "user_stop")
                    raw_hasher.update(raw)
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        stream_done = True
                        terminal_observed = True
                        break
                    try:
                        event = json.loads(data)
                    except (json.JSONDecodeError, AttributeError, TypeError) as exc:
                        raise TransportError("invalid SSE event structure", "stream_integrity") from exc
                    event_id = event.get("id")
                    if not isinstance(event_id, str) or not event_id:
                        raise TransportError("response ID must be a nonempty server string", "stream_integrity")
                    if response_id is not None and event_id != response_id:
                        raise TransportError("stream changed the server response ID", "stream_integrity")
                    response_id = event_id
                    if event.get("usage"):
                        usage = event["usage"]
                    for choice in event.get("choices") or []:
                        if choice.get("finish_reason") is not None:
                            finish = choice["finish_reason"]
                        text = ((choice.get("delta") or {}).get("content") or "")
                        if text:
                            now = time.monotonic()
                            if first_token is None:
                                first_token = now
                            token_times.append(now)
                            parts.append(text)
        except TransportError as exc:
            raise _finish_transport(
                TransportError(str(exc), exc.classification, **dict(
                    exc.evidence, terminal_observed=terminal_observed, finish_reason=finish,
                    raw_usage=usage, response_id=response_id)), digest, started_wall, raw_hasher) from exc
        except (TimeoutError, socket.timeout) as exc:
            raise _finish_transport(
                TransportError(type(exc).__name__, "read_timeout", response_id=response_id,
                               finish_reason=finish, terminal_observed=terminal_observed,
                               raw_usage=usage), digest, started_wall, raw_hasher) from exc
        except Exception as exc:
            raise _finish_transport(
                TransportError(type(exc).__name__, "stream_integrity", response_id=response_id,
                               finish_reason=finish, terminal_observed=terminal_observed,
                               raw_usage=usage), digest, started_wall, raw_hasher) from exc
        ended = time.monotonic()
        if not isinstance(usage, dict):
            raise _finish_transport(TransportError("missing or invalid usage", "evidence"),
                                    digest, started_wall, raw_hasher)
        if (not parts or finish is None or not stream_done or first_token is None
                or not response_id):
            raise _finish_transport(
                TransportError("missing text, response ID or terminal stream", "stream_integrity"),
                digest, started_wall, raw_hasher)
        input_tokens = usage.get("prompt_tokens")
        output_tokens = usage.get("completion_tokens")
        details = usage.get("prompt_tokens_details") or {}
        if not isinstance(details, dict):
            raise _finish_transport(TransportError("invalid cached token metadata", "evidence",
                                                  raw_usage=usage), digest, started_wall, raw_hasher)
        cached = details.get("cached_tokens")
        if cached is None:
            cached = usage.get("cached_tokens", usage.get("prompt_cache_hit_tokens"))
        if not isinstance(input_tokens, int) or isinstance(input_tokens, bool) or input_tokens < 0 \
                or not isinstance(output_tokens, int) or isinstance(output_tokens, bool) or output_tokens <= 0:
            raise _finish_transport(
                TransportError("invalid server usage", "evidence", raw_usage=usage),
                digest, started_wall, raw_hasher)
        cache_status = "unknown" if cached is None else "observed"
        if cached is not None and (not isinstance(cached, int) or isinstance(cached, bool)
                                   or not 0 <= cached <= input_tokens):
            raise _finish_transport(
                TransportError("invalid cached token usage", "evidence", raw_usage=usage),
                digest, started_wall, raw_hasher)
        # SSE has no universally reliable per-token boundary. TPOT is derived from
        # server output usage and full streaming duration; never pretend it is a
        # separately sampled ITL. This limitation appears in the report.
        tpot = (ended - first_token) * 1000 / output_tokens
        return {
            "text": "".join(parts), "started_monotonic": started,
            "wall_start": started_wall, "wall_end": time.time(),
            "duration_ms": (ended - started) * 1000, "ttft_ms": (first_token - started) * 1000,
            "tpot_ms": tpot, "first_token_monotonic": first_token, "itl_ms": None,
            "input_tokens": input_tokens, "output_tokens": output_tokens, "cached_tokens": cached,
            "cache_evidence_status": cache_status, "finish_reason": finish,
            "terminal_observed": True,
            "response_id": response_id, "raw_response_sha256": raw_hasher.hexdigest(),
            "response_text_sha256": sha_bytes("".join(parts).encode("utf-8")),
            "request_sha256": digest,
        }


def dataset_prompt(plan, task_id):
    seed = sha_bytes(f"{plan['scenario_id']}:{plan['run_id']}:{task_id}".encode())
    block = ("这是独立批次的数据集固定输入。编号 " + task_id + " 唯一材料 " + seed + "。"
             "请忠实梳理输入，不猜测不存在的事实，给出深入分析报告。")
    # Deterministic material is bound to the scenario and batch. Default 8192
    # keeps the original 11000-character shape; custom IO scales the material.
    # Exact server tokens are always the separate production calibration gate.
    # Old local fixtures may only declare output_tokens. Production configs have
    # already passed the strict input validator, so this is not a silent request fallback.
    target = plan["workload"].get("input_tokens", 8192)
    size = max(1, round(11000 * target / 8192))
    repeats = max(1, (size + len(block) - 1) // len(block))
    return (block * repeats)[:size]


def agent_first_prompt(plan, task_id):
    seed = sha_bytes(f"{plan['scenario_id']}:{plan['run_id']}:{task_id}".encode())
    prefix = ("你是受控任务执行助手。系统配置规模=" + str(plan["workload"]["system_scale"])
              + "。本任务唯一资料=" + seed + "。逐轮处理并保留前面的结论。")
    return (prefix * 512)[:11000]


def simulate_reply(plan, messages):
    text = "离线模拟回应；此回应没有访问模型或服务。"
    delay = .001 if len(messages) <= 2 else .00002
    time.sleep(delay)
    result = {
        "text": text,         "input_tokens": 8192 if len(messages) <= 2 else 4096,
        "output_tokens": 1024, "cached_tokens": 0, "cache_evidence_status": "observed",
        "terminal_observed": True, "finish_reason": "length",
        "duration_ms": max(delay * 1000, 20.0) if len(messages) <= 2 else 400.0,
        "ttft_ms": 20.0, "tpot_ms": 10.0, "itl_ms": 10.0,
        "response_id": "offline-" + uuid.uuid4().hex,
        "raw_response_sha256": sha_bytes(text.encode()),
        "response_text_sha256": sha_bytes(text.encode()),
        "request_sha256": request_body_digest(plan, messages, plan["workload"]["output_tokens"]),
    }
    return result


def run_task(plan, worker, task_index, issue_wall, client=None, audit=None, stop_check=None,
             hold_check=None):
    stop_check = stop_check if stop_check is not None else (lambda: _default_stop_check(plan))
    task_id = f"w{worker:04d}-t{task_index:08d}-{uuid.uuid4().hex[:10]}"
    start_wall = time.time()
    start_monotonic = time.monotonic()
    model_time_ms = 0.0
    if plan["form"] == "dataset":
        messages = [{"role": "user", "content": dataset_prompt(plan, task_id)}]
    else:
        messages = [{"role": "user", "content": agent_first_prompt(plan, task_id)}]
    total_errors = 0
    request_hashes = []
    last_error = None
    turn_records = []
    chain_snapshots = []
    stopped = False
    for turn in range(1, plan["workload"]["turns"] + 1):
        if stop_check():
            stopped = True
            break
        if hold_check and hold_check():
            break
        if turn > 1 and plan["runtime"]["mode"] != "simulated":
            think_end = time.monotonic() + random.uniform(*plan["workload"]["think_time_s"])
            while time.monotonic() < think_end:
                if stop_check():
                    stopped = True
                    break
                time.sleep(min(.1, think_end - time.monotonic()))
            if stopped:
                break
        snapshot = [{"role": message["role"], "tool_call_id": message.get("tool_call_id"),
                     "response_id": message.get("response_id"),
                     "content_sha256": sha_bytes(message.get("content", "").encode())}
                    for message in messages]
        if plan["form"] == "agent" and turn > 1:
            previous_assistants = [row for row in snapshot if row["role"] == "assistant"]
            if len(previous_assistants) != turn - 1:
                raise RuntimeError("number of previous responses differs from completed model calls")
            if previous_assistants[-1].get("response_id") != turn_records[-1]["server_response_id"]:
                raise RuntimeError("previous actual response ID is missing from this call's message history")
            expected_prefix = ["user"] + ["assistant", "tool", "user"] * (turn - 1)
            if [row["role"] for row in snapshot] != expected_prefix:
                raise RuntimeError(f"agent call {turn} lost its actual continuation/tool sequence")
            if snapshot[-2]["tool_call_id"] != "synthetic-context-" + str(turn):
                raise RuntimeError("synthetic tool position or identity is not bound to this exact turn")
            # A request contains only already-completed responses. Never collect
            # assistant messages across snapshots: earlier history repeats there.
            if [(row.get("response_id"), row.get("content_sha256"))
                    for row in previous_assistants] != [
                        (row["server_response_id"], row["response_text_sha256"])
                        for row in turn_records]:
                raise RuntimeError(
                    "request-time history snapshots do not bind all previous actual response content"
                )
        chain_snapshots.append({"call": turn, "messages": snapshot})
        started = time.monotonic()
        request_wall = time.time()
        try:
            if client is not None:
                result = client.stream(messages, plan["workload"]["output_tokens"])
            else:
                result = simulate_reply(plan, messages)
            fallback_wall = request_wall + (time.monotonic() - started)
            if (not isinstance(result.get("wall_start"), (int, float))
                    or isinstance(result.get("wall_start"), bool)):
                result["wall_start"] = fallback_wall
            if (not isinstance(result.get("wall_end"), (int, float))
                    or isinstance(result.get("wall_end"), bool)):
                result["wall_end"] = result["wall_start"] + result["duration_ms"] / 1000
            validate_success(result, plan, messages, plan["workload"]["output_tokens"])
            result.update(error_class=None, success=True, technical_success=True,
                          diagnostic_sha256=None, diagnostic_bytes=None)
        except TransportError as exc:
            failed_at = time.monotonic()
            fallback_wall = request_wall + (failed_at - started)
            evidence = exc.evidence
            technical = evidence.get("technical_success", False) is True
            terminal = evidence.get("terminal_observed", False) is True
            if exc.classification == "user_stop":
                if not isinstance(stop_check(), dict):
                    raise RuntimeError("executor user-stop signal lacks this plan's explicit marker") from exc
                stopped = True
            result = {
                "text": "", "input_tokens": 0, "output_tokens": 0, "cached_tokens": None,
                "cache_evidence_status": "unknown", "finish_reason": evidence.get("finish_reason"),
                "duration_ms": (failed_at - started) * 1000,
                "ttft_ms": None, "tpot_ms": None, "itl_ms": None,
                "response_id": evidence.get("response_id"),
                "raw_response_sha256": evidence.get("raw_response_sha256", ""),
                # Failure rows have no response text by contract. Preserve that
                # empty-text identity as well; do not silently invent content.
                "response_text_sha256": sha_bytes(b""),
                "request_sha256": evidence.get("request_sha256", request_body_digest(
                    plan, messages, plan["workload"]["output_tokens"])),
                "wall_start": (evidence.get("wall_start")
                               if isinstance(evidence.get("wall_start"), (int, float))
                               and not isinstance(evidence.get("wall_start"), bool) else fallback_wall),
                "wall_end": (evidence.get("wall_end")
                             if isinstance(evidence.get("wall_end"), (int, float))
                             and not isinstance(evidence.get("wall_end"), bool) else fallback_wall),
                "error_class": exc.classification, "success": technical and terminal,
                "technical_success": technical, "terminal_observed": terminal,
            }
            diagnostic = {
                "schema": "request-diagnostic/v1", "plan_sha256": plan["plan_sha256"],
                "scenario_id": plan["scenario_id"], "run_id": plan["run_id"],
                "model_id": plan["model_id"], "task_id": task_id, "turn": turn,
                "request_sha256": result["request_sha256"], "error_class": exc.classification,
                "error_type": type(exc).__name__, "http_status": evidence.get("http_status"),
                "raw_usage": redact_json(evidence.get("raw_usage")),
                "request_timeout_scope": "socket_read_not_total_lifecycle",
                "finish_reason": result["finish_reason"], "terminal_observed": terminal,
                "technical_success": technical, "wall_start": result["wall_start"],
                "wall_end": result["wall_end"], "response_id": result["response_id"],
                "raw_response_sha256": result["raw_response_sha256"],
            }
            if audit is not None:
                target = Path(audit.path).resolve().parent / "request_diagnostics" / (
                    sha_bytes(f"{task_id}:{turn}:{len(turn_records)}".encode())[:24] + ".json")
                atomic_json(target, diagnostic, new=True)
                from .contracts import sha_file
                result["diagnostic_sha256"] = sha_file(target)
                result["diagnostic_bytes"] = target.stat().st_size
            else:
                result["diagnostic_sha256"] = None
                result["diagnostic_bytes"] = None
        request_hashes.append(sha_bytes(canonical({
            key: result.get(key) for key in ("request_sha256", "response_id", "raw_response_sha256")
        }).encode()))
        tool_kind = "none" if plan["form"] == "dataset" else "synthetic_context_only"
        record = {"task_id": task_id, "turn": turn, "model_id": plan["model_id"],
                  "started": result["wall_start"], "ended": result["wall_end"],
                  "first_token": result["wall_start"] + result["ttft_ms"] / 1000 if result["ttft_ms"] is not None else None,
                  "ttft_ms": result["ttft_ms"], "tpot_ms": result["tpot_ms"],
                  "e2e_ms": result["duration_ms"], "itl_ms": result["itl_ms"],
                  "input_tokens": result["input_tokens"], "output_tokens": result["output_tokens"],
                  "cached_tokens": result["cached_tokens"],
                  "cache_evidence_status": result["cache_evidence_status"],
                  "finish_reason": result["finish_reason"], "success": int(result["success"]),
                  "technical_success": int(result["technical_success"]),
                  "terminal_observed": int(result["terminal_observed"]), "error_class": result["error_class"],
                  "diagnostic_sha256": result["diagnostic_sha256"], "diagnostic_bytes": result["diagnostic_bytes"],
                  "server_response_id": result["response_id"],
                  "chain_sha256": request_hashes[-1], "raw_response_sha256": result["raw_response_sha256"],
                  "response_text_sha256": sha_bytes(result["text"].encode("utf-8"))
                  if result.get("response_text_sha256") is None else result["response_text_sha256"],
                  "tool_context_kind": tool_kind, "request_sha256": result["request_sha256"]}
        if result.get("response_text_sha256") != record["response_text_sha256"]:
            raise RuntimeError("response text digest disagrees with the actual request history")
        turn_records.append(record)
        model_time_ms += record["e2e_ms"]
        if audit is not None:
            try:
                with audit.write_lock:
                    audit.request(record)
                    audit.connection.commit()
            except BaseException:
                # Audit writes and commit share one lock; close under that same
                # boundary so another worker cannot leave a committed row after
                # this tier has already been marked incomplete.
                audit.close({"complete": False, "reason": "request evidence transaction failed"})
                raise
            if not result["success"]:
                total_errors += 1
                last_error = result["error_class"]
                break
        if turn < plan["workload"]["turns"]:
            messages.append({"role": "assistant", "content": result["text"], "response_id": result["response_id"]})
            if plan["form"] == "agent":
                messages.append({"role": "tool", "tool_call_id": "synthetic-context-" + str(turn + 1),
                                 "name": "synthetic_context", "content": "合成工具上下文；未调用外部工具。"})
                messages.append({"role": "user", "content": "依据以上结果继续第 " + str(turn + 1) + " 轮。"})
    # A complete chain commits a hash, not raw sensitive messages, to evidence.
    chain_complete = len(turn_records) == plan["workload"]["turns"] and total_errors == 0
    chain_hash = sha_bytes(canonical(request_hashes).encode())
    if chain_complete:
        if plan["form"] == "agent":
            for call, entry in enumerate(chain_snapshots, 1):
                expected = ["user"] + ["assistant", "tool", "user"] * (call - 1)
                if [row["role"] for row in entry["messages"]] != expected:
                    raise RuntimeError("persisted agent chain has lost a role or tool message")
        if len(chain_snapshots) != plan["workload"]["turns"]:
            raise RuntimeError("missing pre-call message-chain evidence")
    complete = chain_complete
    slo_compliant = complete and all(
        row["ttft_ms"] <= plan["slo"]["request_ttft_p99_ms"]
        and row["tpot_ms"] <= plan["slo"]["request_tpot_p99_ms"] for row in turn_records)
    e2e_ms = (time.monotonic() - start_monotonic) * 1000
    # Preserve both definitions rather than silently changing the locked SLO:
    # the existing task_e2e_ms includes think time; model_time_ms excludes it.
    task_slo = slo_compliant and e2e_ms <= plan["slo"]["task_e2e_p95_ms"]
    # task_success describes the natural task itself; the complete-task Goodput
    # track additionally admits only tasks naturally terminal in the window.
    # Keep that temporal-membership fact in the original task evidence.
    task_in_window = bool(issue_wall + plan["scan"]["discard_s"] <= time.time()
                          < issue_wall + plan["scan"]["discard_s"] + plan["scan"]["measure_s"])
    return {"request_rows": turn_records, "evidence_hold": bool(
                plan["runtime"]["mode"] != "simulated" and last_error),
            "task_id": task_id, "expected_turns": plan["workload"]["turns"],
            "completed_turns": len(turn_records), "task_started": start_wall,
            "task_ended": time.time(), "e2e_ms": e2e_ms,
            "natural_terminal_in_window": int(task_in_window),
            "technically_complete": int(complete), "error_count": total_errors,
            "task_success": int(task_slo), "request_slo_goodput": int(slo_compliant),
            "error_class_counts": {key: sum(row["error_class"] == key for row in turn_records)
                                   for key in sorted({row["error_class"] for row in turn_records
                                                      if row["error_class"]})}, "model_time_ms": model_time_ms,
            "technically_complete_calls": sum(int(row["success"] and row["terminal_observed"])
                                             for row in turn_records),
            "chain_complete": int(chain_complete), "message_chain_sha256": chain_hash,
            "chain_snapshots": chain_snapshots, "last_error": last_error,
            "user_stopped": stopped}


def _timing(timing, disable_timing):
    if disable_timing:
        return
    time.sleep(max(0.0, timing - time.monotonic()))


def run_tier(plan, audit, concurrency, wall_start, client_factory=None, disable_timing=False,
             stop_check=None):
    """One autonomous closed-request/session workload; never an agent tier loop."""
    stop_check = stop_check if stop_check is not None else (lambda: _default_stop_check(plan))
    started = time.monotonic()
    duration = plan["scan"]["discard_s"] + plan["scan"]["measure_s"]
    audit_meta = {"plan_sha256": plan["plan_sha256"], "scenario_id": plan["scenario_id"],
                  "run_id": plan["run_id"], "form": plan["form"], "model_id": plan["model_id"],
                  "concurrency": concurrency, "attempt": audit.attempt, "issued_at": wall_start,
                  "evidence_mode": plan["runtime"]["mode"], "tool_scope": plan["workload"]["tool_execution"]}
    # Pass identity from tier_runner, with attempt bound by queue's audit object.
    deadline = started + duration
    terminal_grace = plan["scan"]["terminal_grace_s"]
    counter = [0] * concurrency
    task_records = [[] for _ in range(concurrency)]
    dispatch_lock = threading.Lock()
    observed = {"requests": 0, "errors": 0, "hold": False}
    diagnosis = threading.Event()
    def diagnostic_hold():
        return diagnosis.is_set()
    def work(worker):
        if client_factory is not None:
            client = client_factory()
            if client is not None and hasattr(client, "stop_check"):
                client.stop_check = lambda p: stop_check()
        else:
            client = None
        tasks = []
        should_hold = False
        while time.monotonic() < deadline and not stop_check() and not diagnosis.is_set():
            with dispatch_lock:
                if stop_check() or diagnosis.is_set() or time.monotonic() >= deadline:
                    break
                index = counter[worker]
                counter[worker] += 1
            try:
                task = run_task(plan, worker, index, wall_start, client, audit, stop_check, diagnostic_hold)
            except BaseException:
                # Queue-owned closure waits for all workers. A stop request never
                # discards request rows already produced by its sibling workers.
                raise
            tasks.append(task)
            task_records[worker].append(task)
            # Evaluating the in-memory task/response rows is synchronous and
            # non-blocking; it does not wait for the whole tier to stop a new
            # task dispatch once this batch has actually crossed the threshold.
            with dispatch_lock:
                observed["requests"] += task["completed_turns"]
                observed["errors"] += sum(not row["technical_success"]
                                          for row in task.get("request_rows", ()))
                observed["hold"] = bool(task["evidence_hold"])
                if observed["hold"] or (observed["requests"] > 0
                                        and observed["errors"] / observed["requests"] > .05):
                    diagnosis.set()
                    should_hold = True
            try:
                with audit.write_lock:
                    audit.task({key: value for key, value in task.items()
                                if key not in {"last_error", "chain_snapshots", "user_stopped",
                                               "error_class_counts", "evidence_hold", "request_rows"}})
                    audit.chain(task["task_id"], task["expected_turns"], task["chain_snapshots"],
                                task["message_chain_sha256"])
                    audit.connection.commit()
            except BaseException:
                audit.close({"complete": False, "reason": "task evidence transaction failed"})
                raise
        # Preserve completed/incomplete task records generated by any worker.
        # Closing is queue-owned after all threads finish; no next model turn
        # can then outlive the partial audit's terminal marker.
        # A part-task is still written with its actual request-chain rows. The
        # outer stop check happens only after this transaction is committed.
        # The queue sees a stopped tier only after every worker has returned;
        # it must not turn the preserved, partial evidence into a complete window.
        if stop_check():
            raise UserStopRequested(
                "user stop completed; no next task/model turn issued; in-flight tasks settled", tasks)
        if diagnosis.is_set():
            raise EvidenceHoldRequired(
                "diagnostic hold: no next task/model turn issued; original partial tier retained",
                tasks)
        if disable_timing:
            return tasks
        # Let a task cross the measurement deadline but keep the executor tail
        # bounded. A stalled remote call is still governed by request_timeout_s.
        tail_end = started + duration + terminal_grace
        if time.monotonic() > tail_end:
            raise EvidenceHoldRequired("task tail exceeded configured terminal grace", tasks)
        # The loop is the only ordinary task-dispatch clock. At the deadline,
        # just-finished tasks are recorded but no filler grace request is added.
        return tasks
    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = [pool.submit(work, worker) for worker in range(concurrency)]
        for future in futures:
            future.result()
    return {"execution_complete": True, "audit_contract": audit_meta,
            "tasks": [task for worker_tasks in task_records for task in worker_tasks]}
