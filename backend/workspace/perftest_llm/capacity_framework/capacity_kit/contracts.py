"""Immutable plans and conservative capacity policy. No network operations."""
from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path

SCHEMA = "llm-capacity-framework/v1"
STATE_SCHEMA = "llm-capacity-state/v1"
REPORT_SCHEMA = "llm-capacity-report/v1"
FORMS = ("dataset", "agent")
STOP_POLICIES = ("observe_and_continue", "stop_after_next_slo_breach")
PANEL_FIELDS = (
    "total_requests", "successful_requests", "failed_requests", "error_rate_pct",
    "request_throughput_per_s", "latency_avg_ms", "latency_p50_ms", "latency_p95_ms",
    "latency_p99_ms", "latency_min_ms", "latency_max_ms", "ttft_avg_ms", "ttft_p95_ms",
    "generation_rate_tok_per_s", "output_tokens", "tpot_avg_ms", "itl_avg_ms",
    "total_tok_per_s", "kv_cache_hit_pct",
)
SLO_PROFILES = {
    "dataset": {
        "profile_id": "dataset_8k_1k", "unit": "concurrent_requests",
        "request_ttft_p99_ms": 2000.0, "request_tpot_p99_ms": 80.0,
        "request_slo_basis": "request_ttft_and_tpot_limits", "task_e2e_p95_ms": 10000.0, "complete_task_success_pct": 99.0,
        "technical_error_pct": 1.0, "tool_execution": "none",
        "status": "recommended_test_target_not_signed_business_sla",
    },
    "agent": {
        "profile_id": "agent_five_turn_synthetic_context", "unit": "concurrent_sessions",
        "request_ttft_p99_ms": 1500.0, "request_tpot_p99_ms": 30.0,
        "request_slo_basis": "request_ttft_and_tpot_limits", "task_e2e_p95_ms": 60000.0, "complete_task_success_pct": 95.0,
        "technical_error_pct": 1.0, "tool_execution": "simulated_context_only",
        "status": "recommended_test_target_not_signed_business_sla",
    },
}
BASE_STATE_FIELDS = (
    "schema", "scenario_id", "run_id", "form", "model_key", "model_id",
    "plan_sha256", "results_root_sha256", "scenario_root_sha256", "phase", "pending_concurrency",
    "pending_attempt", "observations", "reverify_authorizations", "decision",
    "heartbeat", "pid", "log_seq",
)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha_bytes(raw):
    return hashlib.sha256(raw).hexdigest()


def sha_file(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def plan_hash(plan):
    """Secrets never enter a plan hash or an evidence file."""
    excluded = {"api_key", "api_keys", "authorization", "report_generated_at"}
    clean = {k: v for k, v in plan.items() if k not in excluded}
    return sha_bytes(canonical(clean).encode("utf-8"))


def atomic_json(path, value, *, new=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if new and path.exists():
        raise FileExistsError(f"refusing to replace immutable file: {path}")
    pending = path.with_name("." + path.name + ".pending")
    if pending.exists():
        raise FileExistsError(f"unfinished atomic write: {pending}")
    import os
    handle = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    # Flush before the same-path rename. Do not repeatedly create and unlink
    # temporary JSON evidence state; failed pending files remain for diagnosis.
    os.replace(pending, path)


def tiers(start, step, end):
    if any(type(n) is not int or n <= 0 for n in (start, step, end)):
        raise ValueError("concurrency start/step/end must be positive integers")
    if step % 32:
        raise ValueError("step must be a positive multiple of 32")
    values = list(range(start, end + 1, step))
    if values[-1] != end:
        raise ValueError("end_concurrency must be reachable exactly; refusing silent clamp")
    return values


def configured_tiers(scan):
    """Reviewed explicit tiers extend, not replace, the original arithmetic queue.

    The same owner still dispatches and closes every tier; no agent per-tier calls.
    Existing plans without custom fields retain their original validation.
    """
    if scan.get("tier_mode") != "custom":
        return tiers(scan["start_concurrency"], scan["step"], scan["end_concurrency"])
    values = scan.get("explicit_tiers")
    if (not isinstance(values, list) or not values or len(values) > 1000
            or any(type(value) is not int or value <= 0 for value in values)
            or values != sorted(set(values))):
        raise ValueError("custom explicit_tiers must be strictly increasing positive integers")
    if values[0] != scan["start_concurrency"] or values[-1] != scan["end_concurrency"]:
        raise ValueError("custom tiers must exactly include the configured start/end")
    return values


def build_plan(config, output_root):
    form = config["form"]
    if form not in FORMS:
        raise ValueError("form must be dataset or agent")
    scan = config["scan"]
    tier_values = configured_tiers(scan)
    runtime = config["runtime"]
    if runtime["mode"] not in ("simulated", "openai_http"):
        raise ValueError("runtime.mode is simulated or openai_http")
    guard = config["concurrency_guard"]
    cap = min(guard["total_limit"], guard["per_key_limit"] * guard["key_count"])
    if max(tier_values) > cap:
        raise ValueError(f"requested {max(tier_values)} exceeds configured concurrency guard {cap}")
    workload = config["workload"]
    slo = SLO_PROFILES[form]
    if not config["model_id"] or any(ord(char) < 32 for char in config["model_id"]):
        raise ValueError("model_id must be a nonempty exact case-sensitive identifier")
    supplied_slo = config.get("slo")
    if supplied_slo is not None and supplied_slo != slo:
        raise ValueError("SLO requires a reviewed config profile; thresholds cannot be changed during a run")
    if form == "dataset":
        if (not isinstance(workload, dict) or set(workload) != {
                "input_tokens", "output_tokens", "turns", "tool_execution", "cache_state"}
                or type(workload.get("input_tokens")) is not int or not 1 <= workload["input_tokens"] <= 1048576
                or type(workload.get("output_tokens")) is not int or not 1 <= workload["output_tokens"] <= 131072
                or workload.get("turns") != 1 or workload.get("tool_execution") != "none"
                or workload.get("cache_state") != "warm_candidate"):
            raise ValueError("dataset accepts reviewed input/output tokens, single request and warm_candidate only")
    else:
        expected_think_time = [0.0, 0.0] if runtime["mode"] == "simulated" else [0.5, 2.0]
        if (workload.get("turns") != 5 or workload.get("tool_execution") != "simulated_context_only"
                or workload.get("output_tokens") != 1024 or workload.get("think_time_s") != expected_think_time
                or workload.get("system_scale") != 6000
                or workload.get("new_tokens_per_turn") != 1024
                or workload.get("tool_output_tokens") != 1024):
            raise ValueError("agent workload is five real model calls with synthetic tool context")
    if runtime["mode"] == "openai_http":
        if not config["target"].get("base_url") or not config["target"].get("credential_env"):
            raise ValueError("openai_http requires base_url and credential_env (never a literal secret)")
        source = runtime.get("source") or {}
        if not source.get("expected_hostname"):
            raise ValueError("openai_http requires source.expected_hostname on the load-generator")
        if runtime.get("accept_hostname", True) is not True:
            raise ValueError("source identity checking cannot be disabled")
    for key in ("discard_s", "measure_s", "cooldown_s", "terminal_grace_s"):
        if not isinstance(scan[key], int) or isinstance(scan[key], bool) or scan[key] < 0:
            raise ValueError(f"scan.{key} must be a nonnegative integer")
    if scan["discard_s"] == 0 or scan["measure_s"] <= 0:
        raise ValueError("a production measurement needs discard_s > 0 and measure_s > 0")
    if config["execution"].get("fallback_enabled") is not False:
        raise ValueError("fallback must remain disabled")
    if config["execution"].get("max_reverify_per_tier") != 1:
        raise ValueError("the framework permits at most one explicit isolated reverify per tier")
    policy = config["execution"].get("slo_stop_policy")
    if policy not in STOP_POLICIES:
        raise ValueError(f"slo_stop_policy must be one of {STOP_POLICIES}")
    if config["execution"].get("transport_failure_policy") != "hold_for_reverify":
        raise ValueError("transport failures retain the partial tier and require diagnosis; record_and_continue is not implemented")
    for key in ("request_timeout_s", "connect_timeout_s"):
        if config["execution"][key] <= 0:
            raise ValueError(f"execution.{key} must be positive")
    if runtime["mode"] == "simulated" and scan["measure_s"] > 5:
        raise ValueError("simulated mode is limited to short zero-network validation windows")
    root = Path(output_root).resolve()
    run_id = config["run_id"]
    scenario_id = config["scenario_id"]
    for name, item in (("run_id", run_id), ("scenario_id", scenario_id), ("model_key", config["model_key"])):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", item):
            raise ValueError(f"{name} must be a restricted nonempty ASCII identifier")
    if root.name != run_id or root.parent.name != scenario_id:
        raise ValueError("output must be <root>/<scenario_id>/<run_id>; no shared writable roots")
    if runtime.get("reverify_mode") is True:
        recovery = runtime.get("reverify")
        if (not isinstance(recovery, dict) or recovery.get("concurrency") not in tier_values
                or recovery.get("attempt") != 1 or recovery.get("max_attempt") != 1
                or not isinstance(recovery.get("parent_plan_sha256"), str)
                or len(recovery["parent_plan_sha256"]) != 64):
            raise ValueError("reverify_mode requires one explicit parent plan and failed tier")
    plan = {
        "schema": SCHEMA, "scenario_id": scenario_id, "run_id": run_id,
        "model_key": config["model_key"], "model_id": config["model_id"],
        "form": form, "slo": slo, "scan": dict(scan, tiers=tier_values),
        "workload": copy.deepcopy(workload), "concurrency_guard": dict(guard),
        "target": copy.deepcopy(config["target"]), "runtime": copy.deepcopy(runtime),
        "execution": copy.deepcopy(config["execution"]),
        "results_root": str(root), "state_file": str(root / "state.json"),
        "queue_lock": str(root / "queue.lock"), "report_schema": REPORT_SCHEMA,
        "minimum_samples": {"dataset_requests": max(20, config["scan"]["end_concurrency"] * 2),
                            "agent_terminal_tasks": 100},
        "capacity_plateau": {"metric": "raw_total_tpm", "consecutive_tiers": 3,
                             "relative_range_max": 0.05, "requires_eligible_samples": True},
        "evidence": {"sqlite": "tier_{label}_a{attempt}.sqlite", "usage_required": True,
                     "raw_prompt_persisted": False, "message_chain_sha256_required": True},
        "simulated_evidence_notice": "OFFLINE_SIMULATION_NOT_MEASURED" if runtime["mode"] == "simulated" else None,
    }
    plan["plan_sha256"] = compute_plan_identity(plan)
    return plan


def compute_plan_identity(plan):
    return plan_hash({k: v for k, v in plan.items() if k != "plan_sha256"})


def validate_plan(plan):
    if plan.get("schema") != SCHEMA:
        raise ValueError("unsupported plan schema")
    required = {"schema", "scenario_id", "run_id", "model_key", "model_id", "form", "slo",
                "scan", "workload", "concurrency_guard", "target", "runtime", "execution",
                "results_root", "state_file", "queue_lock", "report_schema", "minimum_samples",
                "capacity_plateau", "evidence", "simulated_evidence_notice", "plan_sha256"}
    if set(plan) != required:
        raise ValueError("plan must contain exactly the reviewed capacity schema fields")
    if plan["report_schema"] != REPORT_SCHEMA:
        raise ValueError("unsupported report schema")
    if plan.get("plan_sha256") != compute_plan_identity(plan):
        raise ValueError("plan identity mismatch; prepare a new run instead of editing a plan")
    if plan["form"] not in FORMS or plan["slo"] != SLO_PROFILES[plan["form"]]:
        raise ValueError("workload form and reviewed SLO profile disagree")
    if plan["scan"]["tiers"] != configured_tiers(plan["scan"]):
        raise ValueError("invalid explicit tier list")
    if plan["runtime"].get("reverify_mode") is True:
        recovery = plan["runtime"].get("reverify")
        if (not isinstance(recovery, dict) or recovery.get("concurrency") not in plan["scan"]["tiers"]
                or recovery.get("attempt") != 1 or recovery.get("max_attempt") != 1
                or not isinstance(recovery.get("parent_plan_sha256"), str)
                or len(recovery["parent_plan_sha256"]) != 64):
            raise ValueError("a replacement window must name one parent plan/tier and one attempt")
    elif plan["runtime"].get("reverify_mode", False):
        raise ValueError("reverify_mode must be explicitly true or absent")
    elif "reverify" in plan["runtime"]:
        raise ValueError("reverify binding requires runtime.reverify_mode=true")
    guard = plan["concurrency_guard"]
    workload = dict(plan["workload"], turns=1, tool_execution="none") if plan["form"] == "dataset" else dict(plan["workload"], think_time_s=[0.5, 2.0])
    config = {key: plan[key] for key in ("scenario_id", "run_id", "model_key", "model_id", "form",
              "slo", "scan", "workload", "concurrency_guard", "target", "runtime", "execution")}
    build_plan(config, plan["results_root"])
    expected_minimum = {"dataset_requests": max(20, plan["scan"]["end_concurrency"] * 2),
                        "agent_terminal_tasks": 100}
    plateau = {"metric": "raw_total_tpm", "consecutive_tiers": 3, "relative_range_max": 0.05,
               "requires_eligible_samples": True}
    if (plan["minimum_samples"] != expected_minimum or plan["capacity_plateau"] != plateau
            or plan["simulated_evidence_notice"] != ("OFFLINE_SIMULATION_NOT_MEASURED"
            if plan["runtime"]["mode"] == "simulated" else None)):
        raise ValueError("sample, plateau or evidence notice differs from the reviewed defaults")
    if max(plan["scan"]["tiers"]) > min(guard["total_limit"], guard["per_key_limit"] * guard["key_count"]):
        raise ValueError("configured concurrency guard rejects a tier")
    if plan["execution"]["slo_stop_policy"] not in STOP_POLICIES:
        raise ValueError("unknown SLO policy")
    root = Path(plan["results_root"]).resolve()
    if (root.name != plan["run_id"] or root.parent.name != plan["scenario_id"]
            or Path(plan["state_file"]).resolve() != root / "state.json"
            or Path(plan["queue_lock"]).resolve() != root / "queue.lock"):
        raise ValueError("result root/state/lock do not belong to this scenario and run")


def load_plan(path):
    plan = json.loads(Path(path).read_text(encoding="utf-8"))
    validate_plan(plan)
    return plan


def root_hash(plan):
    return sha_bytes(str(Path(plan["results_root"]).resolve()).encode())


def initial_state(plan):
    validate_plan(plan)
    return {
        "schema": STATE_SCHEMA, "scenario_id": plan["scenario_id"], "run_id": plan["run_id"],
        "form": plan["form"], "model_key": plan["model_key"], "model_id": plan["model_id"],
        "plan_sha256": plan["plan_sha256"], "results_root_sha256": root_hash(plan),
        "scenario_root_sha256": sha_bytes(
            str(Path(plan["results_root"]).resolve().parent).encode()),
        "phase": "ready", "pending_concurrency": plan["scan"]["tiers"][0], "pending_attempt": 0,
        "observations": [], "reverify_authorizations": [], "decision": None,
        "heartbeat": None, "pid": None, "log_seq": 0,
    }


def load_state(plan, path):
    validate_plan(plan)
    path = Path(path).resolve()
    if path != Path(plan["state_file"]).resolve():
        raise ValueError("state must be this plan's exact state.json; no relocation/rebinding")
    if not path.is_file():
        return initial_state(plan)
    state = json.loads(path.read_text(encoding="utf-8"))
    expected = initial_state(plan)
    for field in BASE_STATE_FIELDS[:8]:
        if state.get(field) != expected[field]:
            raise ValueError(f"state identity mismatch: {field}")
    if not isinstance(state.get("observations"), list) or state.get("phase") not in (
            "ready", "running", "tier_closed", "completed_boundary", "completed_plateau",
            "completed_slo_followup", "user_stopped", "execution_failed", "evidence_held",
            "reverify_authorized", "reverify_completed"):
        raise ValueError("invalid state observations or phase")
    seen = set()
    from .evidence import integrity
    for row in state["observations"]:
        if not isinstance(row, dict) or row.get("concurrency") not in plan["scan"]["tiers"] or row.get("attempt") not in (0, 1):
            raise ValueError("observation tier or attempt is outside the issued plan")
        identity = (row["concurrency"], row.get("attempt"))
        if identity in seen:
            raise ValueError("duplicate tier observation is not a new measurement")
        seen.add(identity)
        evidence = row.get("evidence") or {}
        audit_root = Path(plan["results_root"])
        if row.get("replacement_window"):
            source_root = evidence.get("source_root")
            if not source_root:
                raise ValueError("replacement observation lacks its source-root binding")
            source_root = Path(source_root).resolve()
            expected_root = (audit_root / "reverify" / f"c{row['concurrency']}" / plan["scenario_id"] / plan["run_id"]).resolve()
            if source_root != expected_root:
                raise ValueError("replacement observation source root is not its authorized child")
            audit_root = source_root
        filename = evidence.get("audit_file", "missing.sqlite")
        audit_path = audit_root / "tiers" / f"c{row['concurrency']}" / f"attempt_{row['attempt']}" / filename
        if not audit_path.is_file() or Path(filename).name != filename:
            raise ValueError("state observation's audit is missing or outside its owned tier")
        if (evidence.get("audit_file") != f"c{row['concurrency']}_a{row['attempt']}.sqlite"
                or audit_path.stat().st_size != evidence.get("audit_bytes") or sha_file(audit_path) != evidence.get("audit_sha256")):
            raise ValueError("state observation's original audit identity or SHA changed")
        if integrity(audit_path) != "ok":
            raise ValueError("state observation's closed SQLite integrity is not ok")
        from .evidence import aggregate
        evidence_plan = plan
        if row.get("replacement_window"):
            if row.get("parent_plan_sha256") != plan["plan_sha256"] or not row.get("original_audit_retained"):
                raise ValueError("replacement observation lacks its parent/original identity")
            child_plan = load_plan(source_root / "plan.json")
            binding = child_plan["runtime"]["reverify"]
            if (binding["parent_plan_sha256"] != plan["plan_sha256"]
                    or binding["concurrency"] != row["concurrency"]
                    or binding["attempt"] != 1 or binding["max_attempt"] != 1):
                raise ValueError("replacement observation is not bound to this exact authorized child")
            evidence_plan = child_plan
        fresh = aggregate(audit_path, evidence_plan, row["concurrency"], row["attempt"])
        for key in ("metrics", "qualification_gaps", "complete_window", "slo_evaluable", "slo_compliant", "slo_violations"):
            if fresh[key] != row.get(key):
                raise ValueError("state observation differs from the original request/task evidence: " + key)
    return state


def percentile(values, fraction):
    values = sorted(v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool))
    if not values:
        return None
    pos = (len(values) - 1) * fraction
    low, high = int(pos), min(int(pos) + 1, len(values) - 1)
    return values[low] + (values[high] - values[low]) * (pos - low)


def assess_metrics(plan, metrics):
    """SLO observation is not a raw throughput ceiling or an execution command."""
    form = plan["form"]
    slo = plan["slo"]
    violations = []
    comparisons = (
        ("request_ttft_p99_ms", "ttft_p99_ms", "request_ttft_p99_ms"),
        ("request_tpot_p99_ms", "tpot_p99_ms", "request_tpot_p99_ms"),
        # Request-level Goodput uses TTFT and TPOT only. Complete-task E2E
        # belongs to the full-task track, not a fabricated per-request limit.
        ("task_e2e_p95_ms", "task_e2e_p95_ms", "task_e2e_p95_ms"),
        ("complete_task_success_pct", "complete_task_success_pct", "minimum"),
        ("technical_error_pct", "error_rate_pct", "maximum"),
    )
    for threshold_key, metric, direction in comparisons:
        value = metrics.get(metric)
        threshold = slo[threshold_key]
        if value is None:
            violations.append({"metric": metric, "observed": None, "target": threshold,
                               "reason": "missing_required_evidence"})
        elif (direction == "minimum" and value < threshold) or (direction != "minimum" and value > threshold):
            violations.append({"metric": metric, "observed": value, "target": threshold})
    complete = bool(metrics.get("complete_window")) and not metrics.get("qualification_gaps")
    return {"complete_window": complete, "slo_evaluable": complete,
            "slo_compliant": complete and not violations,
            "slo_violations": violations if complete else [],
            "raw_capacity_continues": plan["execution"]["slo_stop_policy"] == "observe_and_continue"}


def evaluate(plan, observations):
    """Return a pure policy decision. The caller only serializes/executes it."""
    if not observations:
        return {"action": "run", "concurrency": plan["scan"]["tiers"][0], "reason": "initial_tier"}
    rows = sorted(observations, key=lambda row: (row["concurrency"], row["attempt"]))
    effective = {}
    for row in rows:
        key = row["concurrency"]
        if key in effective and row["attempt"] != 1:
            raise ValueError("duplicate original tier observation")
        effective[key] = row
    rows = [effective[key] for key in sorted(effective)]
    last = rows[-1]
    recent = rows[-2:]
    if (len(recent) == 2 and all(row["metrics"].get("error_rate_pct", 0) > 1.0 for row in recent)
            and recent[1]["concurrency"] > recent[0]["concurrency"]
            and recent[1]["concurrency"] - recent[0]["concurrency"] == plan["scan"]["step"]):
        return {"action": "hold_technical", "concurrency": recent[-1]["concurrency"],
                "reason": "two consecutive complete tiers have technical error rate above 1%; retain evidence for diagnosis"}
    if last.get("qualification_gaps"):
        return {"action": "hold_evidence", "concurrency": last["concurrency"],
                "reason": "incomplete window or inconsistent evidence; no automatic new load"}
    next_after = None
    if plan["execution"]["slo_stop_policy"] == "stop_after_next_slo_breach":
        breaches = [row for row in rows if row.get("slo_evaluable") and not row.get("slo_compliant")]
        if breaches:
            first = breaches[0]
            index = plan["scan"]["tiers"].index(first["concurrency"])
            following = plan["scan"]["tiers"][index + 1] if index + 1 < len(plan["scan"]["tiers"]) else None
            if following is not None and following in effective:
                return {"action": "stop_slo_followup", "first_breach_concurrency": first["concurrency"],
                        "following_concurrency": following, "reason": "configured following complete tier observed"}
            next_after = following
    eligible = [row for row in rows if row.get("slo_evaluable")]
    plateau_n = plan["capacity_plateau"]["consecutive_tiers"]
    if len(eligible) >= plateau_n:
        candidates = eligible[-plateau_n:]
        indices = [plan["scan"]["tiers"].index(row["concurrency"]) for row in candidates]
        expected = list(range(indices[0], indices[0] + plateau_n))
        values = [row["metrics"]["raw_total_tpm"] for row in candidates]
        if indices == expected and min(values) > 0 and (max(values) - min(values)) / max(values) <= plan["capacity_plateau"]["relative_range_max"]:
            return {"action": "stop_plateau", "concurrency": candidates[-1]["concurrency"],
                    "reason": "three consecutive eligible raw Token TPM tiers within configured relative range"}
    if next_after is not None:
        return {"action": "run", "concurrency": next_after,
                "reason": "one follow-up full tier after first eligible SLO breach"}
    if last["concurrency"] == plan["scan"]["end_concurrency"]:
        return {"action": "stop_boundary", "concurrency": last["concurrency"],
                "reason": "configured measurement boundary; not a proven capacity limit"}
    index = plan["scan"]["tiers"].index(last["concurrency"])
    return {"action": "run", "concurrency": plan["scan"]["tiers"][index + 1],
            "reason": "ordinary automatic increment after a complete tier"}


def gated_decision(plan, observations):
    """A technical hold can later receive one explicit isolated reverify."""
    decision = evaluate(plan, observations)
    if observations and observations[-1].get("technical_hold"):
        return {"action": "hold_technical", "concurrency": observations[-1]["concurrency"],
                "reason": "script-classified execution failure; no same-tier retry without authorization"}
    return decision


def summary(plan, observations):
    rows = [dict(row) for row in observations]
    breaches = [row["concurrency"] for row in rows if row.get("slo_evaluable") and not row.get("slo_compliant")]
    return {
        "first_slo_breach_concurrency": breaches[0] if breaches else None,
        "last_slo_compliant_concurrency": max((row["concurrency"] for row in rows
                                               if row.get("slo_evaluable") and row.get("slo_compliant")), default=None),
        "raw_tpm_peak": max(({"concurrency": row["concurrency"], "raw_total_tpm": row["metrics"]["raw_total_tpm"]}
                              for row in rows), key=lambda row: row["raw_total_tpm"], default=None),
        "request_slo_goodput_tpm_peak": max(({"concurrency": row["concurrency"],
                                               "value": row["metrics"]["request_slo_goodput_total_tpm"]}
                                              for row in rows), key=lambda row: row["value"], default=None),
        "complete_task_goodput_peak": max(({"concurrency": row["concurrency"],
                                             "value": row["metrics"]["complete_task_goodput_per_min"]}
                                            for row in rows), key=lambda row: row["value"], default=None),
        "proven_capacity_limit_concurrency": None,
        "certification_note": "A boundary, SLO observation or raw plateau does not certify an exclusive-resource safe capacity limit.",
    }
