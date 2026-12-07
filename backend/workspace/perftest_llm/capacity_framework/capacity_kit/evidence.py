"""Immutable-path SQLite evidence and complete-window aggregation.

The framework inserts fact rows only. Retained files are protected by their
identity/hash checks, not by a claim that privileged out-of-band edits are impossible.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .contracts import canonical, percentile, sha_bytes, sha_file

REQUEST_DDL = """CREATE TABLE requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL, turn INTEGER NOT NULL, model_id TEXT NOT NULL,
    started REAL NOT NULL, ended REAL NOT NULL, first_token REAL,
    ttft_ms REAL, tpot_ms REAL, e2e_ms REAL, itl_ms REAL,
    input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL, cached_tokens INTEGER,
    cache_evidence_status TEXT NOT NULL CHECK (cache_evidence_status IN ('observed','unknown')),
    technical_success INTEGER NOT NULL CHECK (technical_success IN (0,1)),
    finish_reason TEXT, success INTEGER NOT NULL, terminal_observed INTEGER NOT NULL, error_class TEXT,
    server_response_id TEXT, chain_sha256 TEXT NOT NULL, raw_response_sha256 TEXT NOT NULL,
    response_text_sha256 TEXT NOT NULL,
    diagnostic_sha256 TEXT, diagnostic_bytes INTEGER,
    tool_context_kind TEXT NOT NULL, request_sha256 TEXT NOT NULL
)"""
TASK_DDL = """CREATE TABLE tasks (
    task_id TEXT PRIMARY KEY, expected_turns INTEGER NOT NULL, completed_turns INTEGER NOT NULL,
    task_started REAL NOT NULL, task_ended REAL NOT NULL, e2e_ms REAL NOT NULL,
    natural_terminal_in_window INTEGER NOT NULL CHECK (natural_terminal_in_window IN (0,1)),
    technically_complete INTEGER NOT NULL, error_count INTEGER NOT NULL,
    task_success INTEGER NOT NULL, request_slo_goodput INTEGER NOT NULL,
    model_time_ms REAL NOT NULL, technically_complete_calls INTEGER NOT NULL,
    chain_complete INTEGER NOT NULL, message_chain_sha256 TEXT NOT NULL
)"""
CHAIN_DDL = """CREATE TABLE task_chains (
    task_id TEXT PRIMARY KEY, expected_turns INTEGER NOT NULL,
    snapshots_json TEXT NOT NULL, chain_sha256 TEXT NOT NULL
)"""
META_DDL = "CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
INDEXES = ("CREATE INDEX request_task ON requests(task_id)",
           "CREATE INDEX request_window ON requests(ended)")
REQUEST_FIELDS = (
    "task_id", "turn", "model_id", "started", "ended", "first_token", "ttft_ms",
    "tpot_ms", "e2e_ms", "itl_ms", "input_tokens", "output_tokens", "cached_tokens",
    "cache_evidence_status", "technical_success", "finish_reason", "success", "terminal_observed",
    "error_class", "server_response_id", "diagnostic_sha256", "diagnostic_bytes",
    "chain_sha256", "raw_response_sha256", "response_text_sha256",
    "tool_context_kind", "request_sha256",
)
TASK_FIELDS = (
    "task_id", "expected_turns", "completed_turns", "task_started", "task_ended", "e2e_ms",
    "natural_terminal_in_window", "technically_complete", "error_count", "task_success", "request_slo_goodput", "model_time_ms", "technically_complete_calls",
    "chain_complete", "message_chain_sha256",
)


class Audit:
    """Writes only immutable per-request/per-task facts; never edits an old DB."""
    def __init__(self, path, identity):
        path = Path(path)
        self.path = path.resolve()
        if path.exists():
            raise FileExistsError(f"refusing to overwrite original audit: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path, check_same_thread=False)
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA synchronous=FULL")
        self.connection.execute("PRAGMA busy_timeout=10000")
        import threading
        self.write_lock = threading.Lock()
        self.closed = False
        self.attempt = identity["attempt"]
        with self.write_lock:
            self.connection.executescript(";".join((REQUEST_DDL, TASK_DDL, CHAIN_DDL, META_DDL, *INDEXES)))
            for key, value in identity.items():
                self.connection.execute("INSERT INTO metadata VALUES (?, ?)", (key, json.dumps(value, ensure_ascii=False)))
            self.connection.commit()

    def request(self, row):
        if set(row) != set(REQUEST_FIELDS):
            raise ValueError("request evidence has missing or unexpected fields")
        placeholders = ",".join("?" for _ in REQUEST_FIELDS)
        self.connection.execute(
            f"INSERT INTO requests ({','.join(REQUEST_FIELDS)}) VALUES ({placeholders})",
            tuple(row[key] for key in REQUEST_FIELDS))

    def task(self, row):
        if set(row) != set(TASK_FIELDS):
            raise ValueError("task evidence has missing or unexpected fields")
        placeholders = ",".join("?" for _ in TASK_FIELDS)
        self.connection.execute(
            f"INSERT INTO tasks ({','.join(TASK_FIELDS)}) VALUES ({placeholders})",
            tuple(row[key] for key in TASK_FIELDS))

    def chain(self, task_id, expected_turns, snapshots, chain_sha256):
        self.connection.execute("INSERT INTO task_chains VALUES (?,?,?,?)",
                                (task_id, expected_turns, json.dumps(snapshots, ensure_ascii=False), chain_sha256))

    def close(self, terminal):
        """Serialize one checkpoint and close with all worker transactions."""
        with self.write_lock:
            if self.closed:
                return
            try:
                self.connection.execute("INSERT INTO metadata VALUES (?, ?)",
                                        ("window_terminal", json.dumps(terminal, ensure_ascii=False)))
                self.connection.commit()
                self.closed = True
                self.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                # A final audit is read-only thereafter. Keeping journal_mode=WAL
                # would let a Windows read-only reader create empty -wal/-shm
                # sidecars after the owner had already closed cleanly.
                if self.connection.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                    raise sqlite3.Error("terminal audit did not enter rollback-journal mode")
            finally:
                # With normal ThreadPoolExecutor cleanup there may still be a
                # WAL connection held by another reader on Windows. Always
                # release the owner's handle, even if checkpointing fails.
                self.connection.close()


def metadata(connection):
    return {key: json.loads(value) for key, value in connection.execute("SELECT key,value FROM metadata")}


def read_only(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


def integrity(path):
    """Read-only final check; no recovery/replay journal operation is performed."""
    connection = read_only(path)
    try:
        return connection.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        connection.close()


def chain_gaps(task, requests, snapshots, plan):
    """Verify the exact request-time history, not accumulated duplicate snapshots."""
    failures = []
    if len(snapshots) != len(requests) or len(requests) != task["completed_turns"]:
        failures.append("chain_call_count")
        return failures
    if task["expected_turns"] != plan["workload"]["turns"]:
        failures.append("task_expected_turns")
    for call, (snapshot, row) in enumerate(zip(snapshots, requests), 1):
        messages = snapshot.get("messages") or []
        if snapshot.get("call") != call or row["turn"] != call:
            failures.append("chain_turn_order")
        if plan["form"] == "dataset":
            if [msg["role"] for msg in messages] != ["user"] or call != 1:
                failures.append("dataset_chain_contract")
            continue
        expected_roles = ["user"] + ["assistant", "tool", "user"] * (call - 1)
        if [msg["role"] for msg in messages] != expected_roles:
            failures.append("agent_role_sequence")
        for position in range(3, len(messages), 3):
            msg = messages[position - 1]
            if (msg.get("role") != "tool"
                    or msg.get("tool_call_id") != f"synthetic-context-{position // 3 + 1}"):
                failures.append("synthetic_tool_position_or_identity")
        prior = requests[:call - 1]
        assistants = [msg for msg in messages if msg["role"] == "assistant"]
        if len(assistants) != call - 1:
            failures.append("agent_history_response_count")
        for msg, history in zip(assistants, prior):
            if (msg.get("response_id") != history["server_response_id"]
                    or msg.get("content_sha256") != history["response_text_sha256"]):
                failures.append("previous_response_identity_or_text")
        if call > 1 and (len(messages) < 2 or messages[-2].get("role") != "tool"
                         or messages[-2].get("tool_call_id") != f"synthetic-context-{call}"):
            failures.append("synthetic_tool_position_or_identity")
        if row["tool_context_kind"] != "synthetic_context_only":
            failures.append("synthetic_tool_scope")
    return sorted(set(failures))


def aggregate(path, plan, concurrency, attempt):
    connection = read_only(path)
    connection.row_factory = sqlite3.Row
    try:
        meta = metadata(connection)
        if meta.get("window_terminal", {}).get("complete") is not True:
            raise ValueError("partial window cannot be admitted as a completed tier")
        expected_meta = {"plan_sha256": plan["plan_sha256"], "scenario_id": plan["scenario_id"],
                         "run_id": plan["run_id"], "form": plan["form"], "model_id": plan["model_id"],
                         "concurrency": concurrency, "attempt": attempt}
        if any(meta.get(key) != value for key, value in expected_meta.items()):
            raise ValueError("audit identity differs from the issued exact plan/tier/attempt")
        start = float(meta["issued_at"])
        discard = plan["scan"]["discard_s"]
        measure = plan["scan"]["measure_s"]
        begin, end = start + discard, start + discard + measure
        requests = [dict(row) for row in connection.execute("SELECT * FROM requests ORDER BY id")]
        tasks = [dict(row) for row in connection.execute("SELECT * FROM tasks ORDER BY task_ended,task_id")]
        chains = {row["task_id"]: row for row in connection.execute("SELECT * FROM task_chains")}
    finally:
        connection.close()
    diagnostic_root = Path(path).resolve().parent / "request_diagnostics"
    for row in requests:
        if row["ended"] < row["started"] or row["e2e_ms"] < 0:
            raise ValueError("request has an impossible issue/end interval")
        if (isinstance(row["technical_success"], bool) or row["technical_success"] not in (0, 1)
                or row["terminal_observed"] not in (0, 1)):
            raise ValueError("request technical/terminal evidence must be explicit booleans")
        if bool(row["success"]) != bool(row["technical_success"] and row["terminal_observed"]):
            raise ValueError("request success contradicts its technical/terminal facts")
        if row["cached_tokens"] is None:
            if row["cache_evidence_status"] != "unknown":
                raise ValueError("missing cached_tokens must be cache evidence unknown, not zero")
        elif (row["cache_evidence_status"] != "observed" or row["cached_tokens"] < 0
              or row["cached_tokens"] > row["input_tokens"]):
            raise ValueError("observed cache usage is inconsistent with server input usage")
        complete = bool(row["technical_success"] and row["terminal_observed"])
        if complete:
            if (row["input_tokens"] < 0 or row["output_tokens"] <= 0
                    or row["ttft_ms"] is None or row["tpot_ms"] is None
                    or row["ttft_ms"] < 0 or row["tpot_ms"] < 0
                    or row["ttft_ms"] > row["e2e_ms"] or not row["finish_reason"]
                    or not row["server_response_id"]):
                raise ValueError("technical/terminal row lacks valid server usage or streaming facts")
        elif not row["error_class"]:
            raise ValueError("failed technical/terminal request lacks an error classification")
        digest = row["diagnostic_sha256"]
        size = row["diagnostic_bytes"]
        if row["error_class"]:
            files = sorted(diagnostic_root.glob("*.json"))
            matches = []
            for candidate in files:
                if candidate.stat().st_size != size or sha_file(candidate) != digest:
                    continue
                payload = json.loads(candidate.read_text(encoding="utf-8"))
                if (payload.get("schema") == "request-diagnostic/v1"
                        and payload.get("plan_sha256") == plan["plan_sha256"]
                        and payload.get("scenario_id") == plan["scenario_id"]
                        and payload.get("run_id") == plan["run_id"]
                        and payload.get("task_id") == row["task_id"] and payload.get("turn") == row["turn"]
                        and payload.get("request_sha256") == row["request_sha256"]
                        and payload.get("error_class") == row["error_class"]
                        and payload.get("model_id") == row["model_id"]):
                    matches.append(candidate)
            if len(matches) != 1:
                raise ValueError("request diagnostic file, SHA, bytes or request identity is missing/mismatched")
        elif digest is not None or size is not None:
            raise ValueError("successful request must not have a failure diagnostic attachment")
    if not requests or not tasks:
        raise ValueError("complete tier needs request and task evidence")
    if len(chains) != len(tasks):
        raise ValueError("every task must have request-time message-chain evidence")
    gaps = []
    qualified_tasks = set()
    seen_tasks = set()
    slo = plan["slo"]
    expected_turns = plan["workload"]["turns"]
    for task in tasks:
        task_id = task["task_id"]
        if task_id in seen_tasks or task_id not in chains:
            gaps.append("task_identity_or_chain_missing")
            continue
        seen_tasks.add(task_id)
        try:
            snapshots = json.loads(chains[task_id]["snapshots_json"])
        except (TypeError, json.JSONDecodeError):
            gaps.append("chain_snapshot_json")
            continue
        task_requests = [row for row in requests if row["task_id"] == task_id]
        eligible = [row for row in task_requests if row["technical_success"] and row["terminal_observed"]
                    and row["ttft_ms"] is not None and row["tpot_ms"] is not None and row["e2e_ms"] is not None
                    and row["ttft_ms"] <= slo["request_ttft_p99_ms"]
                    and row["tpot_ms"] <= slo["request_tpot_p99_ms"]]
        digest = sha_bytes(canonical([row["chain_sha256"] for row in task_requests]).encode())
        if digest != task["message_chain_sha256"] or digest != chains[task_id]["chain_sha256"]:
            gaps.append("task_chain_digest")
        # A stop can preserve a task with zero issued model calls; it is not a
        # natural task terminal success and must not enter Goodput.
        gaps.extend(chain_gaps(task, task_requests, snapshots, plan))
        complete = (task["expected_turns"] == expected_turns
                    and task["completed_turns"] == expected_turns
                    and task["technically_complete"] and task["chain_complete"]
                    and task["error_count"] == 0 and len(task_requests) == expected_turns)
        request_good = complete and len(eligible) == expected_turns
        full_good = (request_good and begin <= task["task_ended"] < end
                     and task["e2e_ms"] <= slo["task_e2e_p95_ms"])
        if full_good:
            qualified_tasks.add(task_id)
        if bool(task["request_slo_goodput"]) != request_good:
            gaps.append("request_slo_goodput_disagrees_with_original_requests")
        expected_success = request_good and task["e2e_ms"] <= slo["task_e2e_p95_ms"]
        expected_membership = begin <= task["task_ended"] < end
        if bool(task["task_success"]) != expected_success:
            gaps.append("task_success_disagrees_with_original_requests")
        if bool(task["natural_terminal_in_window"]) != expected_membership:
            gaps.append("task_terminal_window_membership_mismatch")
    effective = [row for row in requests if begin <= row["ended"] < end]
    terminal_tasks = [row for row in tasks if begin <= row["task_ended"] < end]
    errors = sum(not (row["technical_success"] and row["terminal_observed"]) for row in effective)
    successes = [row for row in effective if row["technical_success"] and row["terminal_observed"]
                 and row["input_tokens"] is not None and row["output_tokens"] is not None]
    count = len(effective)
    request_eligible = [row for row in successes if row["ttft_ms"] is not None
                        and row["tpot_ms"] is not None and row["e2e_ms"] is not None
                        and row["ttft_ms"] <= slo["request_ttft_p99_ms"]
                        and row["tpot_ms"] <= slo["request_tpot_p99_ms"]]
    # Request-level tokens may include eligible requests from incomplete tasks;
    # complete-task tokens are counted from the five original chain members,
    # then filtered by that task's own request-level eligibility.
    request_eligible_ids = {row["id"] for row in request_eligible}
    goodput_requests = [row for row in requests if row["task_id"] in qualified_tasks
                        and row["id"] in request_eligible_ids]
    if plan["form"] == "dataset" and any(row["turn"] != 1 or row["tool_context_kind"] != "none" for row in requests):
        gaps.append("dataset_request_contract")
    if not effective or not terminal_tasks:
        gaps.append("empty_effective_window")
    if plan["form"] == "dataset" and len(effective) < max(20, concurrency * 2):
        gaps.append("dataset_min_samples")
    if plan["form"] == "agent" and len(terminal_tasks) < plan["minimum_samples"]["agent_terminal_tasks"]:
        gaps.append("agent_min_terminal_tasks")
    ttfts = [row["ttft_ms"] for row in successes]
    tpots = [row["tpot_ms"] for row in successes]
    e2es = [row["e2e_ms"] for row in successes]
    task_e2es = [task["e2e_ms"] for task in terminal_tasks]
    input_total = sum(row["input_tokens"] for row in successes)
    output_total = sum(row["output_tokens"] for row in successes)
    cache_observed = [row for row in successes if row["cache_evidence_status"] == "observed"]
    cache_unknown = [row for row in successes if row["cache_evidence_status"] == "unknown"]
    observed_input = sum(row["input_tokens"] for row in cache_observed)
    cached = sum(row["cached_tokens"] for row in cache_observed)
    error_counts = {}
    for row in effective:
        if row["error_class"]:
            error_counts[row["error_class"]] = error_counts.get(row["error_class"], 0) + 1
    request_slo_tokens = sum(row["input_tokens"] + row["output_tokens"] for row in request_eligible)
    goodput_tokens = sum(row["input_tokens"] + row["output_tokens"] for row in goodput_requests)
    avg_output = output_total / len(successes) if successes else None
    avg_e2e = sum(e2es) / len(e2es) if e2es else None
    itls = [row["itl_ms"] for row in successes if row["itl_ms"] is not None]
    metrics = {
        "measurement_window_s": float(measure), "discard_s": float(discard),
        "window_start": begin, "window_end": end, "complete_window": True,
        "total_requests": count, "successful_requests": len(successes), "failed_requests": errors,
        "error_rate_pct": 100.0 * errors / count if count else None,
        "request_throughput_per_s": count / measure,
        "latency_avg_ms": avg_e2e, "latency_p50_ms": percentile(e2es, .50),
        "latency_p95_ms": percentile(e2es, .95), "latency_p99_ms": percentile(e2es, .99),
        "latency_min_ms": min(e2es, default=None), "latency_max_ms": max(e2es, default=None),
        "ttft_avg_ms": sum(ttfts) / len(ttfts) if ttfts else None,
        "ttft_p95_ms": percentile(ttfts, .95), "ttft_p99_ms": percentile(ttfts, .99),
        "generation_rate_tok_per_s": avg_output / (avg_e2e / 1000) if avg_output and avg_e2e else None,
        "output_tokens": output_total,
        "output_tokens_p95": percentile([row["output_tokens"] for row in successes], .95),
        "output_length_deviation_pct_p95": percentile([
            abs(row["output_tokens"] - plan["workload"]["output_tokens"])
            * 100.0 / plan["workload"]["output_tokens"] for row in successes], .95),
        "tpot_avg_ms": sum(tpots) / len(tpots) if tpots else None,
        "tpot_p99_ms": percentile(tpots, .99),
        "itl_avg_ms": sum(itls) / len(itls) if itls else None,
        "total_tok_per_s": (input_total + output_total) / measure,
        "kv_cache_hit_pct": 100.0 * cached / observed_input if observed_input else None,
        "input_tokens": input_total, "cached_input_tokens": cached,
        "cache_observed_requests": len(cache_observed), "cache_unknown_requests": len(cache_unknown),
        "cache_coverage_pct": 100.0 * len(cache_observed) / len(successes) if successes else 0.0,
        "cache_metric_status": "complete" if successes and not cache_unknown else (
            "unknown" if not cache_observed else "partial"),
        "cache_metric_denominator": "observed_successful_request_input_tokens_only",
        "error_class_counts": dict(sorted(error_counts.items())),
        "model_time_p95_ms": percentile([task["model_time_ms"] for task in terminal_tasks], .95),
        "task_e2e_includes_think_time": plan["form"] == "agent",
        "raw_input_tpm": input_total * 60.0 / measure,
        "raw_output_tpm": output_total * 60.0 / measure,
        "raw_total_tpm": (input_total + output_total) * 60.0 / measure,
        "request_slo_goodput_total_tpm": request_slo_tokens * 60.0 / measure,
        "request_slo_goodput_input_tpm": sum(row["input_tokens"] for row in request_eligible) * 60.0 / measure,
        "request_slo_goodput_output_tpm": sum(row["output_tokens"] for row in request_eligible) * 60.0 / measure,
        "complete_task_goodput_total_tpm": goodput_tokens * 60.0 / measure,
        "terminal_tasks": len(terminal_tasks), "complete_tasks": len(qualified_tasks),
        "partial_or_failed_tasks": len(terminal_tasks) - len(qualified_tasks),
        "complete_task_success_pct": 100.0 * len(qualified_tasks) / len(terminal_tasks) if terminal_tasks else 0.0,
        "task_e2e_p95_ms": percentile(task_e2es, .95),
        "complete_task_goodput_per_min": len(qualified_tasks) * 60.0 / measure,
        "goodput_complete_tasks": len(qualified_tasks),
        "tool_execution_scope": plan["workload"]["tool_execution"],
        "qualification_gaps": sorted(set(gaps)),
    }
    result = dict(concurrency=concurrency, attempt=attempt, metrics=metrics,
                  qualification_gaps=sorted(set(gaps)), technical_hold=False)
    from .contracts import assess_metrics
    result.update(assess_metrics(plan, metrics))
    return result
