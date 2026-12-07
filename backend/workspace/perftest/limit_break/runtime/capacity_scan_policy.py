"""Closed-tier capacity exploration for DS, Kimi-K3 and Kimi-K3.1-Pro.

This module only evaluates immutable, complete-window observations. It never
sends model traffic and never treats a client/gateway concurrency cap as a model
wall. Schema v2 deliberately cannot resume the legacy KIMI_PRO scan state.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from slo_profiles import get_slo

SCHEMA = "three-models-capacity-scan-v2"
RESULT_CONTRACT = "goodput-v2"
SEED_TIERS = [8, 16, 32, 64, 128]
STEP = 32
STATE_NAME = "capacity_scan_state.json"
MODELS = {
    "DS": "Deepseek-V4.1-Flash",
    "KIMI": "Kimi-K3",
    "KIMI_PRO": "Kimi-K3.1-Pro",
}
CACHE_STATES = {"cold_verified", "warm_verified", "warm_below_target", "unknown"}
BLOCKING_FLAGS = {"service_fault", "gateway_admin_limit", "stream_integrity_error"}


def plan_sha256(plan: dict) -> str:
    """Bind state to the workload contract without copying credentials."""
    clean = {key: value for key, value in plan.items()
             if key not in {"api_key", "api_keys", "api_keys_all"}}
    raw = json.dumps(clean, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def workload_sha256(plan: dict) -> str:
    return plan_sha256({key: value for key, value in plan.items()
                        if key not in {"outputs_dir", "reverify_attempt", "concurrency"}})


def model_key(plan: dict) -> str:
    parts = str(plan.get("sid") or "").split("-")
    if len(parts) != 4 or parts[0] != "S" or parts[3] != "LIMIT":
        raise ValueError("SID must be S-<model>-<WATER_DS|WATER_AGENT>-LIMIT")
    key = parts[1]
    if key not in MODELS or parts[2] not in {"WATER_DS", "WATER_AGENT"}:
        raise ValueError("unsupported model or workload in SID")
    if (parts[2] == "WATER_AGENT") != (plan.get("form") == "agent"):
        raise ValueError("SID workload and form disagree")
    return key


def validate_plan(plan: dict, execution: bool = False) -> list[str]:
    errors = []
    try:
        key = model_key(plan)
    except ValueError as exc:
        return [str(exc)]
    if plan.get("model_key") != key or plan.get("model") != MODELS[key]:
        errors.append("model_key and case-sensitive production model ID must match the SID")
    if plan.get("exploration_mode") != "capacity_scan":
        errors.append("exploration_mode must be capacity_scan")
    if plan.get("seed_tiers") != SEED_TIERS or plan.get("tiers") != SEED_TIERS:
        errors.append(f"tiers and seed_tiers must equal {SEED_TIERS}")
    start = plan.get("initial_concurrency")
    if start is not None and (not isinstance(start, int) or isinstance(start, bool)
                             or start not in SEED_TIERS):
        errors.append("an independent scan must explicitly start at one of 8, 16, 32, 64 or 128")
    if plan.get("step") != STEP:
        errors.append("the increment after 128 must be 32")
    for field in ("hard_cap", "advisory_cap", "total_cap"):
        if plan.get(field) is not None:
            errors.append(f"{field} must be null; a configured concurrency cap is not a wall")
    for field, expected in {"duration": 1980, "discard_s": 180,
                            "measure_s": 1800, "cooldown": 30}.items():
        if plan.get(field) != expected:
            errors.append(f"{field} must equal {expected}")
    if plan.get("fallback", {}).get("enabled"):
        errors.append("the scan reports a gateway quota response instead of changing keys/workload")
    if plan.get("min_success_ratio") != 0.0:
        errors.append("min_success_ratio must be zero; failed requests stay in the denominator")
    if plan.get("reverify_attempt") not in (0, 1, None):
        errors.append("reverify_attempt must only be 0 or 1")
    if plan.get("reverify_attempt"):
        output = Path(str(plan.get("outputs_dir") or ""))
        if (not execution or not output.name.startswith("reverification_c")
                or any(part.startswith("reverification_c") for part in output.parent.parts)):
            errors.append("only one controller-issued isolated execution root may run a reverify")
    if plan.get("cache_state") != "warm_candidate" or not plan.get("cache_evidence_required"):
        errors.append("cache hit ratio must be observed per tier; it never independently certifies warm serving")
    if plan.get("cache_certification_required"):
        errors.append("raw capacity exploration must not be gated by a preselected cache hit target")
    if plan.get("slo_stop_policy") not in (None, "observe_and_continue",
                                           "first_eligible_completed_tier_slo_breach",
                                           "next_tier_after_first_slo_breach"):
        errors.append("SLO stopping must be an explicit immutable plan contract")
    if plan.get("slo_stop_policy") == "next_tier_after_first_slo_breach" and (
            plan.get("transport_reverify_per_tier") is not False
            or plan.get("transport_failure_policy") != "record_and_continue"):
        errors.append("the next-tier SLO contract explicitly records transport failures without a same-load retry")
    if plan.get("transport_reverify_per_tier") not in (None, False, True):
        errors.append("transport reverify eligibility must be explicit and boolean")
    if plan.get("slo_profile") != ("agent" if plan["form"] == "agent" else "chat"):
        errors.append("SLO profile must match workload form")
    if plan["form"] == "dataset":
        if (plan.get("runner") != "sweep" or plan.get("io_profile") != "8K_1K"
                or plan.get("io_in_tok") != 8192 or plan.get("io_out_tok") != 1024
                or plan.get("max_tokens") != 1024):
            errors.append("dataset must use server-usage-verified 8192 input / 1024 output requests")
        for field in ("io_in_tok", "io_out_tok"):
            calibration = plan.get(f"{field}_calibration") or {}
            if not calibration.get("calibrated"):
                errors.append(f"dataset {field} requires target-model remote usage calibration")
            if execution:
                expected = {"prompt_tokens": plan["io_in_tok"], "completion_tokens": plan["io_out_tok"], "error": None,
                            "terminal_observed": 1, "usage_observed": 1}
                if (plan.get("calibration_binding", {}).get("model") != plan["model"]
                        or any(calibration.get(key) != value for key, value in expected.items())):
                    errors.append(f"dataset {field} must bind complete remote usage and stream evidence")
        if execution:
            import hashlib
            assets = plan.get("prompt_inputs")
            if not isinstance(assets, list) or not assets:
                errors.append("dataset requires verified prompt_inputs assets")
            else:
                for item in assets:
                    if (not isinstance(item, dict) or set(item) != {"text", "prompt_tokens", "sha256"}
                            or item["prompt_tokens"] != plan["io_in_tok"]
                            or hashlib.sha256(item["text"].encode()).hexdigest() != item["sha256"]):
                        errors.append("dataset input text or digest does not match the configured server-verified input assets")
                        break
                binding = plan.get("calibration_binding") or {}
                if (len(assets) < 4 or binding.get("search_text_sha256") != assets[0]["sha256"]
                        or binding.get("exact_text_sha256") != assets[0]["sha256"]
                        or binding.get("asset_sha256s") != [item["sha256"] for item in assets]
                        or len(binding.get("validation_file_sha256s") or []) != len(assets)
                        or len(binding.get("request_sha256s") or []) != len(assets)
                        or len(set(binding.get("request_sha256s") or [])) != len(assets)): 
                    errors.append("both input/output calibration requests must match the deployed text digest")
    elif plan["form"] == "agent":
        if plan.get("runner") != "agent" or plan.get("min_natural_tasks") != 100:
            errors.append("agent must use the closed-task runner and require 100 natural terminal tasks")
    else:
        errors.append("form must be dataset or agent")
    return errors


def initial_state(plan: dict) -> dict:
    errors = validate_plan(plan)
    if errors:
        raise ValueError("; ".join(errors))
    return {
        "schema": SCHEMA, "sid": plan["sid"], "form": plan["form"],
        "model_key": model_key(plan), "model": plan["model"],
        "plan_sha256": plan_sha256(plan),
        "results_root_sha256": hashlib.sha256(
            str(Path(plan["outputs_dir"]).resolve()).encode()).hexdigest(),
        "stage": "running", "pending_conc": plan.get("initial_concurrency", SEED_TIERS[0]),
        "pending_attempt": 0,
        "observations": [],
    }


def load_state(plan: dict, path: Path) -> dict:
    state = initial_state(plan)
    if not path.is_file():
        return state
    loaded = json.loads(path.read_text(encoding="utf-8"))
    start = plan.get("initial_concurrency", SEED_TIERS[0])
    if loaded.get("observations"):
        first = min(row.get("concurrency", -1) for row in loaded["observations"])
        if first < start:
            raise RuntimeError("state contains a tier below this independent scan's first authorized tier")
    for key in ("schema", "sid", "form", "model_key", "model",
                "plan_sha256", "results_root_sha256"):
        if loaded.get(key) != state[key]:
            raise RuntimeError(f"state does not match current isolated plan: {key}")
    if not isinstance(loaded.get("observations"), list):
        raise RuntimeError("state observations missing")
    return loaded


def atomic_save(state: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(".pending")
    # The controller enforces the exact plan root, not just a name pattern.
    path.resolve().parent.relative_to(Path(path.resolve().anchor))
    pending.write_text(json.dumps(state, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    pending.replace(path)


def goodput(result: dict, form: str) -> tuple[float | None, dict]:
    """Observed Goodput keeps its own measured value, including at SLO-failing tiers."""
    steady = result.get("steady") or {}
    if form == "dataset":
        count = steady.get("goodput_slo_requests")
        inp, out = steady.get("goodput_slo_input_tokens"), steady.get("goodput_slo_output_tokens")
        span = steady.get("window_s")
        measured = steady.get("goodput_total_tok_s")
        if (not isinstance(count, int) or isinstance(count, bool) or count < 0
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                           for v in (inp, out, span))
                or min(inp, out) < 0 or span <= 0):
            raise RuntimeError("eligible request count, token totals and a positive window are required")
        value = (inp + out) / span
        if (not isinstance(measured, (int, float)) or isinstance(measured, bool)
                or abs(value - measured) > max(0.11, value * 0.0001)):
            raise RuntimeError("total Goodput does not equal eligible input plus output tokens / seconds")
        return value, {"goodput_slo_requests": count,
                       "goodput_slo_input_tokens": inp, "goodput_slo_output_tokens": out,
                       "goodput_unit": "eligible_input_plus_output_tokens_per_second"}
    value = steady.get("goodput_tasks_per_min")
    count = steady.get("goodput_tasks")
    if not isinstance(count, (int, float)) or isinstance(count, bool) or count < 0:
        value = None
    elif (not isinstance(value, (int, float)) or isinstance(value, bool)
          or steady.get("window_s", 0) <= 0
          or abs(value - count * 60 / steady["window_s"]) > 0.011):
        raise RuntimeError("agent Goodput must equal eligible complete tasks / effective minutes")
    return value, {"goodput_tasks": count, "goodput_unit": "eligible_complete_tasks_per_minute"}


def _metric(row: dict, *keys):
    for key in keys:
        value = row.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    return None


def _safe_sample(text: str) -> str:
    """Recorded classifications must not become a secondary credential/log-payload sink."""
    import re
    return re.sub(r"(?i)(bearer\s+|sk-)[A-Za-z0-9._~+/=-]+", "[REDACTED]", text[:500])


def _log_flags(result_path: Path, result: dict) -> tuple[list[str], dict]:
    from capacity_scan_evidence import anomalous_log_paths
    conc = int(result["concurrency"])
    flags = set(result.get("error_flags") or [])
    counts = {key: 0 for key in sorted(BLOCKING_FLAGS)}
    tokens = {
        "gateway_admin_limit": ("rate_limit", "quota_exceeded", "too many requests",
                                "http 429", '"code":"429"', '"code": "429"'),
        "service_fault": ("no_available_workers", "system_cpu_overloaded"),
        "stream_integrity_error": ("TransferEncodingError", "ClientPayloadError"),
    }
    for path in anomalous_log_paths(result_path.parent, result):
        text = path.read_text(encoding="utf-8", errors="replace")
        for flag, markers in tokens.items():
            hits = sum(text.lower().count(marker.lower()) for marker in markers)
            counts[flag] += hits
            if hits:
                flags.add(flag)
    errors_by_type = result.get("steady", {}).get("errors_by_type") or {}
    gateway_count = sum(value for key, value in errors_by_type.items()
                        if ("429" in key or "quota" in key or "rate_limit" in key)
                        and isinstance(value, int) and not isinstance(value, bool))
    if gateway_count:
        flags.add("gateway_admin_limit")
    counts["gateway_admin_limit"] += gateway_count
    return sorted(flags), {key: counts[key] for key in sorted(counts)}


def cache_evidence(steady: dict, form: str, target_pct: float = 60,
                   certification_required: bool = False) -> dict:
    observed = steady.get("cache_usage_observed_success")
    missing = steady.get("cache_usage_missing_success")
    input_tokens = steady.get("cache_observed_input_tokens")
    if (not isinstance(observed, int) or isinstance(observed, bool)
            or not isinstance(missing, int) or isinstance(missing, bool)
            or observed < 0 or missing < 0 or observed + missing != steady.get("success")):
        return {"status": "unknown", "cached_tokens": None, "input_tokens": None,
                "hit_pct": None, "reason": "cache fields or the successful-request denominator are incomplete"}
    denominator_complete = (observed > 0 and missing == 0
                            and isinstance(input_tokens, (int, float)) and input_tokens > 0)
    if not denominator_complete:
        return {"status": "unknown", "cached_tokens": None, "input_tokens": input_tokens,
                "hit_pct": None, "reason": "token-level cache observations are incomplete; no zero is inferred"}
    cached = steady.get("cached_tok_total")
    hit_pct = steady.get("kv_cache_hit_pct")
    if not isinstance(cached, (int, float)) or not isinstance(hit_pct, (int, float)):
        return {"status": "unknown", "cached_tokens": cached, "input_tokens": input_tokens,
                "hit_pct": None, "reason": "hit tokens and a defined token denominator are both required"}
    if not 0 <= cached <= input_tokens or not 0 <= hit_pct <= 100:
        return {"status": "unknown", "cached_tokens": cached, "input_tokens": input_tokens,
                "hit_pct": hit_pct, "reason": "cached tokens must be within input tokens and hit ratio must be 0..100"}
    return {"status": ("warm_verified" if hit_pct >= target_pct else "warm_below_target")
                       if certification_required else "observed_uncontrolled",
            "cached_tokens": cached, "input_tokens": input_tokens, "hit_pct": hit_pct,
            "target_pct": target_pct, "certification_required": certification_required,
            "meets_explicit_warm_target": hit_pct >= target_pct if certification_required else None,
            "reason": "client usage only; cache is observed, not certified as an independent warm-domain experiment"}


AGENT_REPLAY_FIELDS = (
    "window_s", "requests", "errors", "success", "in_tok_total", "out_tok_total",
    "cached_tok_total", "input_tpm", "output_tpm", "total_tpm",
    "goodput_input_tokens", "goodput_output_tokens", "goodput_input_tpm",
    "goodput_output_tpm", "goodput_total_tpm", "goodput_tasks", "goodput_tasks_per_min",
    "ttft_p99_ms", "tpot_p99_ms", "task_e2e_p95_ms", "natural_terminal_tasks",
    "sessions_success", "sessions_failed", "sessions_partial",
    "requests_with_expected_tool_context", "expected_tool_messages_per_task",
    "stream_integrity_evidence_success", "stream_integrity_missing_success",
    "latency_evidence_success", "latency_evidence_from_goodput_subset", "p95_ms",
    "usage_observed_success", "usage_missing_success", "cache_usage_observed_success",
    "cache_usage_missing_success", "cache_observed_input_tokens", "kv_cache_hit_pct",
    "unterminated_failed_requests",
)


def _agent_replay_evidence(plan: dict, result: dict, result_path: Path) -> dict:
    """Re-establish redacted task rows from their immutable SQLite, without network.

    The formal result summary deliberately omits the large in-memory ``tasks`` list.
    Counting those missing positions is not evidence of a closed task. Recalculate
    the complete and steady windows from the same audit and bind every used metric
    to the original result/audit identities before authorizing another tier.
    """
    conc = result["concurrency"]
    audit_name = result.get("audit_file")
    if (not isinstance(audit_name, str) or not audit_name
            or Path(audit_name).name != audit_name
            or audit_name in {".", ".."}
            or result.get("audit_contract") != "agent-audit-v2"
            or not isinstance(result.get("audit_sha256"), str)
            or not isinstance(result.get("audit_bytes"), int)
            or isinstance(result.get("audit_bytes"), bool)):
        raise RuntimeError("Agent redacted task rows require the bound v2 original audit")
    audit_dir = (result_path.parent / "audit").resolve()
    audit_path = (audit_dir / audit_name).resolve()
    if audit_path.parent != audit_dir or audit_path.is_symlink() or not audit_path.is_file():
        raise RuntimeError("Agent audit must be an ordinary file in this tier's audit directory")
    import agent_runner
    actual_sha = agent_runner.sha256_file(audit_path)
    if actual_sha != result["audit_sha256"] or audit_path.stat().st_size != result["audit_bytes"]:
        raise RuntimeError("Agent original audit SHA or byte count changed; no inferred task closure")
    replay_plan = agent_runner.recovery_plan_from_audit(audit_path, plan)
    all_rows, steady_rows = agent_runner.replay_audit(str(audit_path), replay_plan)
    t0 = float(result["t_start"])
    elapsed = result.get("elapsed_s")
    if not isinstance(elapsed, (int, float)) or isinstance(elapsed, bool) \
            or elapsed < plan["duration"]:
        raise RuntimeError("Agent full window must cover the complete issued duration")
    replay_flat = agent_runner.aggregate(all_rows, elapsed, t0)
    replay_steady = agent_runner.aggregate(
        steady_rows, plan["measure_s"], t0, measure_s=plan["measure_s"],
        discard_s=plan["discard_s"])
    if result.get("t_end", 0) + .001 < agent_runner.closed_audit_t_end(audit_path) \
            or t0 + elapsed + .001 < agent_runner.closed_audit_t_end(audit_path):
        raise RuntimeError("Agent summary ended before its last natural task closure")

    def counts(tasks: list[dict]) -> dict:
        success = sum(bool(task["complete"]) and not task["errors"]
                      and task["calls"] == task["planned_turns"] for task in tasks)
        failed = sum(bool(task["errors"]) for task in tasks)
        partial = len(tasks) - success - failed
        if any(task["planned_turns"] != plan["turns"]
               or (task["complete"] and task["calls"] != plan["turns"]) for task in tasks):
            raise RuntimeError("Agent task identities disagree with the fixed five-turn plan")
        return {"natural_terminal_tasks": len(tasks), "technical_success_tasks": success,
                "failed_tasks": failed, "partial_tasks": partial}

    flat_counts = counts(all_rows["tasks"])
    steady_counts = counts(steady_rows["tasks"])
    for bucket, value in ((all_rows, flat_counts), (steady_rows, steady_counts)):
        for field, count_key in (("sessions_success", "technical_success_tasks"),
                                 ("sessions_failed", "failed_tasks"),
                                 ("sessions_partial", "partial_tasks")):
            if bucket[field] != value[count_key]:
                raise RuntimeError("Agent task success/failed/partial denominator is inconsistent")
    identities = [{"worker": task["worker"], "session_id": task["session_id"],
                   "task_started_ts": task["task_started_ts"],
                   "task_finished_ts": task["task_finished_ts"],
                   "planned_turns": task["planned_turns"], "calls": task["calls"],
                   "complete": bool(task["complete"]), "errors": task["errors"]}
                  for task in steady_rows["tasks"]]
    start, end = t0 + plan["discard_s"], t0 + plan["discard_s"] + plan["measure_s"]
    if any(task["task_started_ts"] < start or task["task_finished_ts"] >= end
           for task in identities):
        raise RuntimeError("Agent natural tasks must be reconstructed only from the steady window")

    for scope, recorded, replayed in (("flat", result.get("flat") or {}, replay_flat),
                                      ("steady", result.get("steady") or {}, replay_steady)):
        differences = {key: {"recorded": recorded.get(key), "replayed": replayed.get(key)}
                       for key in AGENT_REPLAY_FIELDS
                       if recorded.get(key) != replayed.get(key)
                       and not (key == "unterminated_failed_requests"
                                # Older closed successful windows have no failures;
                                # their zero counter is the same immutable fact.
                                and key not in recorded and replayed.get(key) == 0)}
        if differences:
            raise RuntimeError(f"Agent {scope} summary differs from original audit replay: {sorted(differences)}")
        if recorded.get("natural_terminal_tasks_audited") is False or (
                scope == "steady" and recorded.get("natural_terminal_tasks_audited") is not True):
            raise RuntimeError("Agent summary must declare independently replayed natural tasks")
    expected_counts = {
        "audit_request_rows": all_rows["n"], "audit_task_rows": len(all_rows["tasks"]),
        "audit_steady_request_rows": steady_rows["n"],
        "audit_steady_task_rows": len(steady_rows["tasks"]),
    }
    if any(result.get(key) != value for key, value in expected_counts.items()):
        raise RuntimeError("Agent result audit row counts differ from its SQLite denominator")
    return {"schema": "agent-audit-window-replay-v1", "audit_sha256": actual_sha,
            "audit_bytes": result["audit_bytes"], "result_sha256": hashlib.sha256(result_path.read_bytes()).hexdigest(),
            "task_denominator_scope": "effective_window_naturally_terminal_success_failed_partial",
            "all_window": flat_counts, **steady_counts,
            "task_identity_sha256": hashlib.sha256(json.dumps(
                identities, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
            "raw_task_rows_copied_to_state": False,
            "latency_evidence_scope": "technical_success_with_full_latency_and_usage"}


def _sample(plan: dict, steady: dict, metric_is_present: bool, cache: dict,
            task_replay: dict | None = None) -> dict:
    """Separate fixed-window observations from high-sample peak certification.

    Long fixed-IO requests at c8 cannot produce 3000 completions in 1800s.
    That is not a model capacity wall. Keep the measured raw/Goodput TPM, but
    never call a low-count observation an eligible platform-closing tier.
    """
    missing = []
    exploratory_gaps = []
    sample_reference_conc = steady.get("concurrency")
    if not isinstance(sample_reference_conc, int) or isinstance(sample_reference_conc, bool) or sample_reference_conc <= 0:
        raise RuntimeError("sample eligibility requires the issued positive concurrency")
    if plan["form"] == "dataset":
        success = steady.get("success")
        evidence = steady.get("latency_evidence_success")
        same_subset = steady.get("latency_evidence_from_goodput_subset") in {
            "technical_success_with_full_latency_and_usage", "slo_goodput_subset"}
        if not isinstance(success, int) or isinstance(success, bool) or success < max(20, int(sample_reference_conc) * 2):
            missing.append("at least max(20,2*concurrency) complete fixed-IO observations are required")
        elif success < 3000:
            exploratory_gaps.append("technical_success_and_stream_complete_requests<3000")
        if (not same_subset or not isinstance(evidence, int) or isinstance(evidence, bool)
                or evidence != success or (isinstance(success, int) and evidence > success)):
            missing.append("every technical success must retain TTFT, TPOT, E2E and token evidence")
        if isinstance(evidence, int) and not isinstance(evidence, bool) and 0 < evidence < 1000:
            exploratory_gaps.append("full-evidence_success_count<1000")
        requested = steady.get("requests")
        if success is not None and requested is not None and success > requested:
            missing.append("success_cannot_exceed_all_initiated_requests")
        natural_tasks = None
    else:
        natural_tasks = steady.get("natural_terminal_tasks")
        counts = [steady.get(key) for key in
                  ("sessions_success", "sessions_failed", "sessions_partial")]
        valid_counts = all(isinstance(value, int) and not isinstance(value, bool)
                           and value >= 0 for value in counts)
        expected = sum(counts) if valid_counts else None
        task_rows = steady.get("tasks")
        if not isinstance(task_rows, list):
            # Redaction removes payload positions, not the corresponding audit.
            # Only a complete replay bound to this exact result may replace them.
            if task_replay is None or task_replay.get("schema") != "agent-audit-window-replay-v1":
                missing.append("original_audit_replay_required_for_redacted_agent_tasks")
            else:
                replayed_counts = (task_replay.get("natural_terminal_tasks"),
                                   task_replay.get("technical_success_tasks"),
                                   task_replay.get("failed_tasks"),
                                   task_replay.get("partial_tasks"))
                if ([natural_tasks, *counts] != list(replayed_counts)
                        or task_replay.get("task_denominator_scope")
                        != steady.get("task_denominator_scope")):
                    missing.append("redacted_agent_summary_must_match_original_audit_task_denominator")
            task_count = natural_tasks if task_replay is not None else -1
        else:
            task_count = len(task_rows)
        if (not isinstance(natural_tasks, int) or isinstance(natural_tasks, bool)
                or natural_tasks < plan["min_natural_tasks"] or natural_tasks != task_count
                or not valid_counts or natural_tasks != expected):
            missing.append("natural_terminal_tasks>=100_and_complete_success_failed_partial_denominator")
        if steady.get("natural_terminal_tasks_audited") is not True:
            missing.append("natural_terminal_tasks_must_be_audited")
        request_success = steady.get("success")
        latency_evidence = steady.get("latency_evidence_success")
        same_subset = steady.get("latency_evidence_from_goodput_subset") in {
            True, "technical_success_with_full_latency_and_usage", "slo_goodput_subset"}
        if not isinstance(request_success, int) or isinstance(request_success, bool) \
                or request_success < 0:
            missing.append("agent_request_success_denominator_required")
        elif (not same_subset or latency_evidence != request_success
              or steady.get("usage_observed_success") != request_success
              or steady.get("usage_missing_success") != 0):
            missing.append("every_successful_agent_call_must_have_full_latency_and_usage_evidence")
        success = steady.get("sessions_success")
        if _metric(steady, "p95_ms", "lat_p95_ms", "e2e_p95_ms") is None:
            missing.append("per_model_request_e2e_p95_required_for_dataset_comparable_platform_latency")
    if not metric_is_present:
        missing.append("observed_goodput_required")
    if plan["form"] == "dataset":
        rationale = steady.get("fixed_io_evidence") or {}
        for token_name in ("input_tokens", "output_tokens"):
            profile = rationale.get(token_name) or {}
            if profile.get("exact_match_requests") != success or profile.get("status") != "exact":
                missing.append(f"actual_{token_name}_must_exactly_match_fixed_io")
        if (steady.get("stream_integrity_evidence_success") != success
                or steady.get("stream_integrity_missing_success") != 0):
            missing.append("every_successful_dataset_request_must_have_stream_terminal_evidence")
    elif plan.get("tool_execution") == "simulated_context_only":
        rationale = plan.get("session_template") or {}
        expected_tools = max(0, int(rationale.get("turns") or 0) - 1)
        # A failure after some completed calls can leave valid call evidence in
        # an unsuccessful task. Those calls still belong to the successful-call
        # denominator; replay verifies their parent/response/tool chain itself.
        # Do not confuse this subset with the whole measurement-window count.
        if (steady.get("requests_with_expected_tool_context") != steady.get("success")
                or steady.get("expected_tool_messages_per_task") != expected_tools):
            missing.append("all_agent_model_calls_and_tasks_must_have_synthetic_tool_context")
        expected_terminal = steady.get("success")
        if (steady.get("stream_integrity_evidence_success") != expected_terminal
                or steady.get("stream_integrity_missing_success") != 0):
            missing.append("every_successful_agent_call_must_have_stream_terminal_evidence")
    sample_eligible = not missing
    cache_certification_required = steady.get("cache_certification_required") is True
    if cache_certification_required and cache.get("status") != "warm_verified":
        missing.append("explicit_warm_certification_requires_complete_observations_and_target_hit_ratio")
    cache_eligible = not cache_certification_required or cache.get("status") == "warm_verified"
    decision_eligible = not missing and not exploratory_gaps and cache_eligible
    sample_advisory = steady.get("sample_flag")
    if (plan["form"] == "agent" and not sample_advisory
            and isinstance(steady.get("success"), int)
            and steady["success"] < int(plan.get("min_success_requests") or 0)):
        sample_advisory = f"稳态成功请求 {steady['success']} < {plan['min_success_requests']}，分位数低置信度"
    return {"sample_confidence": ("formal" if sample_eligible and not exploratory_gaps
            else "insufficient_samples" if sample_eligible and exploratory_gaps
            else "observation_low_confidence"),
            "sample_observation_eligible": sample_eligible,
            "sample_exploratory_gaps": exploratory_gaps,
            "decision_eligible": decision_eligible,
            "sample_decision_eligible": sample_eligible,
            "decision_gaps": sorted(set(missing)),
            "natural_terminal_tasks": natural_tasks, "technical_success": success,
            "latency_evidence_success": steady.get("latency_evidence_success"),
            "latency_evidence_scope": steady.get("latency_evidence_scope"),
            "sample_advisory": sample_advisory,
            "agent_audit_evidence": task_replay}


def _audit_flags(result_path: Path, result: dict) -> tuple[set[str], dict]:
    import sqlite3
    from contextlib import closing
    from capacity_scan_evidence import bound_agent_audit, MARKERS
    flags, counts = set(), {key: 0 for key in MARKERS}
    # Only the audit already bound to this exact result contributes errors.
    # A preserved pre-traffic/rejected database is not a second observation.
    db_path = bound_agent_audit(result_path.parent, result)
    if db_path is not None:
        uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as con:
            if con.execute("pragma integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("Agent audit integrity check failed")
            for error, detail in con.execute(
                    "select error,error_detail from request_trace where error is not null"):
                combined = f"{error or ''} {detail or ''}".lower()
                for flag, markers in MARKERS.items():
                    if any(marker.lower() in combined for marker in markers):
                        flags.add(flag)
                        counts[flag] += 1
    return flags, counts


def measure(plan: dict, result: dict, result_path: Path) -> dict:
    if (result.get("sid") != plan["sid"] or result.get("form") != plan["form"]
            or result.get("concurrency_contract") != RESULT_CONTRACT
            or result.get("status") != "completed" or result.get("model") != plan["model"]
            or int(result.get("reverify_attempt") or 0) not in (0, 1)):
        raise RuntimeError("result identity/model/schema does not match the current plan")
    conc = result.get("concurrency")
    if not isinstance(conc, int) or isinstance(conc, bool) or conc <= 0:
        raise RuntimeError("positive integer concurrency is required")
    attempt = int(result.get("reverify_attempt") or 0)
    expected_name = ("agent_c" if plan["runner"] == "agent" else "c") + str(conc) + ".json"
    if result_path.name in {"__token_v2_" + expected_name, "__token_v1_" + expected_name}:
        result_path = result_path.with_name(expected_name)
    expected_path = Path(plan["outputs_dir"]) / plan["sid"] / expected_name
    if attempt == 1:
        expected_path = reverify_result_path(plan, conc, expected_name)
    if attempt == 0 and any(part.startswith("reverification_c") for part in result_path.parts):
        raise RuntimeError("an original result cannot be read from a reverify root")
    if result_path != expected_path.resolve() or not result_path.is_file():
        raise RuntimeError("result path, concurrency and attempt must exactly match the issued isolated root")
    root = Path(plan["outputs_dir"]).resolve()
    if not result_path.is_relative_to(root):
        raise RuntimeError("result outside current result root")
    steady = result.get("steady") or {}
    if steady.get("insufficient_window") or not isinstance(steady.get("window_s"), (int, float)):
        raise RuntimeError("insufficient measurement window cannot authorize a decision")
    if steady["window_s"] < plan["measure_s"]:
        raise RuntimeError("measurement window not complete")
    requests, errors = steady.get("requests"), steady.get("errors")
    if (not isinstance(requests, int) or isinstance(requests, bool) or requests <= 0
            or not isinstance(errors, int) or isinstance(errors, bool)
            or errors < 0 or errors > requests):
        raise RuntimeError("complete initiated-request counts and failure counts are required")
    agent_transport_failures = 0
    if plan["form"] == "agent":
        transport = (steady.get("errors_by_type") or {}).get("read", 0)
        unterminated = steady.get("unterminated_failed_requests", 0)
        if (not isinstance(transport, int) or isinstance(transport, bool) or transport < 0
                or not isinstance(unterminated, int) or isinstance(unterminated, bool)
                or unterminated < transport):
            raise RuntimeError("Agent failed-request and unterminated-read denominators must be complete")
        agent_transport_failures = transport
    metric, extra = goodput(result, plan["form"])
    ttft_p99 = _metric(steady, "ttft_p99_ms")
    tpot_p99 = _metric(steady, "tpot_p99_ms")
    slo = get_slo(plan["slo_profile"])
    if plan["form"] == "dataset":
        lat = _metric(steady, "e2e_p95_ms", "lat_p95_ms", "p95_ms")
        platform_lat = lat
        task_success = None
    else:
        # A five-turn task includes think time and four user/turn transitions.
        # It cannot stand in for Dataset's single-model-request latency proof.
        lat = _metric(steady, "task_e2e_p95_ms")
        platform_lat = _metric(steady, "p95_ms", "lat_p95_ms", "e2e_p95_ms")
        task_success = _metric(steady, "task_success_pct")
    task_violations = []
    if plan["form"] == "agent" and (task_success is None or task_success < slo["task_success_pct"]):
        task_violations.append("task_success_pct")
    violations = [name for name, value, limit in
                  (("ttft_p99_ms", ttft_p99, slo["ttft_p99_ms"]),
                   ("tpot_p99_ms", tpot_p99, slo["tpot_p99_ms"]),
                   ("task_e2e_p95_ms" if plan["form"] == "agent" else "e2e_p95_ms",
                    lat, slo["e2e_p95_ms"]))
                  if value is None or value > limit]
    evidence_incomplete = any(value is None for value in (lat, ttft_p99, tpot_p99, platform_lat))
    cache = cache_evidence(steady, plan["form"], get_slo(plan["slo_profile"])["cache_hit_min_pct"],
                           steady.get("cache_certification_required", False))
    task_replay = None
    if plan["form"] == "agent" and plan.get("tool_execution") == "simulated_context_only" \
            and not isinstance(steady.get("tasks"), list):
        task_replay = _agent_replay_evidence(plan, result, result_path)
    sample = _sample(plan, dict(steady, concurrency=conc), metric is not None and metric >= 0, cache,
                     task_replay=task_replay)
    flags, flag_counts = _log_flags(result_path, result)
    if plan["form"] == "agent":
        audit_flags, audit_counts = _audit_flags(result_path, result)
        flags = sorted(set(flags) | audit_flags)
        flag_counts = {key: flag_counts.get(key, 0) + audit_counts[key] for key in flag_counts}
    # Integrity flags come from this tier's own result/audit, not old logs.
    stream_errors = (steady.get("errors_by_type") or {}).get("stream_integrity_error", 0)
    if plan["form"] == "agent" and steady.get("stream_integrity_missing_success"):
        stream_errors += int(steady["stream_integrity_missing_success"])
    if int(stream_errors) > 0:
        flags = sorted(set(flags) | {"stream_integrity_error"})
        flag_counts["stream_integrity_error"] += int(stream_errors)
    throughput = raw_token_metrics(steady)
    _token_metrics(steady, steady["window_s"], prefix="goodput_")
    scalars = {key: throughput.get(key) for key in ("input_tpm", "output_tpm", "total_tpm")}
    scalars.update({key: steady.get(key) for key in
                    ("goodput_input_tpm", "goodput_output_tpm", "goodput_total_tpm",
                     "non_cached_input_tpm", "success")})
    for key in list(scalars):
        if key.startswith("goodput_") and not isinstance(scalars[key], (int, float)):
                raise RuntimeError(f"{key} must be measured; it cannot be inferred from raw TPM")
    if plan["form"] == "dataset":
        if steady.get("non_cached_input_tpm") is None:
            scalars["non_cached_input_tpm_status"] = "unknown_incomplete_cache_observation"
        else:
            expected = (throughput["input_tokens"] - cache["cached_tokens"]) * 60 / steady["window_s"] \
                if cache.get("input_tokens") == throughput["input_tokens"] else None
            if expected is None or abs(steady["non_cached_input_tpm"] - expected) > max(.0001, expected * .000001):
                raise RuntimeError("non-cached input TPM must use the same successful token and cache denominators")
    return {"concurrency": conc, "requests": requests, "errors": errors,
            **scalars,
            "error_rate": round(errors * 100 / requests, 4), "goodput": metric,
            "goodput_detail": extra,
            "lat_p95_ms": platform_lat,
            "request_e2e_p95_ms": platform_lat,
            "task_e2e_p95_ms": lat if plan["form"] == "agent" else None,
            "platform_latency_metric": "per_model_request_e2e_p95_ms",
            "ttft_p95_ms": _metric(steady, "ttft_p95_ms"),
            "ttft_p99_ms": ttft_p99, "tpot_p99_ms": tpot_p99,
            "task_success_pct": task_success, "slo_violations": violations,
            "task_slo_violations": task_violations,
            "slo_compliant": not violations and not evidence_incomplete,
            "slo_violations_observational": violations if sample["decision_eligible"] else [],
            "technical_success_rate_pct": round((requests - errors) * 100 / requests, 4),
            "agent_transport_failures": agent_transport_failures,
            "cache": cache, **sample, "error_flags": flags, "error_flags_count": flag_counts,
            "measurement_window_s": steady["window_s"],
            "tool_execution_verified": False,
            "result_file": result_path.name,
            "result_sha256": hashlib.sha256(result_path.read_bytes()).hexdigest()}


def _next_conc(rows: list[dict]) -> int:
    if not rows:
        return SEED_TIERS[0]
    conc = rows[-1]["concurrency"]
    if conc < 128:
        index = SEED_TIERS.index(conc)
        return SEED_TIERS[index + 1]
    return conc + STEP


def effective_rows(observations: list[dict]) -> list[dict]:
    """Use at most one analysis value per tier; retain failed originals in raw history."""
    by_conc = {}
    for row in observations:
        by_conc[row["concurrency"]] = row  # apply_result permits original -> one reverify only.
    return [by_conc[conc] for conc in sorted(by_conc)]


def _reject_discontinuous(rows: list[dict]) -> None:
    previous = None
    for row in rows:
        if previous is not None and row["concurrency"] != _next_conc([previous]):
            raise RuntimeError("decision tiers cannot jump across low-confidence, held, or missing tiers")
        previous = row
    eligible = [row for row in rows if row.get("decision_eligible")]
    if len(eligible) != len(rows):
        raise LookupError("a low-confidence/cache-unverified tier can only remain an observation")


def _plateau(plan: dict, rows: list[dict], metric: str = "goodput",
             exploratory: bool = False) -> dict | None:
    """Close adjacent observed tiers; high-sample certification is a separate domain."""
    if metric not in {"goodput", "total_tpm", "goodput_total_tpm"}:
        raise ValueError("throughput peak must use measured Goodput or raw total TPM")
    if metric == "total_tpm" and plan["form"] != "dataset" and not exploratory:
        raise ValueError("Agent raw total-TPM closure requires the observed-tier track")
    if exploratory:
        for previous, current in zip(rows, rows[1:]):
            if current["concurrency"] != _next_conc([previous]):
                raise RuntimeError("exploratory plateau cannot cross unmeasured tiers")
        if any(not row.get("sample_observation_eligible", row.get("decision_eligible"))
               or _blocking(row, get_slo(plan["slo_profile"])) for row in rows):
            return None
    else:
        try:
            _reject_discontinuous(rows)
        except (LookupError, RuntimeError):
            return None
    for first, second, third in zip(rows, rows[1:], rows[2:]):
        values = [row.get(metric) for row in (first, second, third)]
        if any(not isinstance(value, (int, float)) or isinstance(value, bool)
               or value < 0 for value in values):
            continue
        if values[0] == 0:
            # Three adjacent technically complete zero-Goodput tiers establish
            # a measured zero-productive-output boundary, not a throughput peak.
            if values == [0, 0, 0] and any(row.get("lat_p95_ms") is None
                                          for row in (first, second, third)):
                # Per-request p95 is still mandatory for an Agent cohort even
                # when no complete task satisfies the stricter task-level SLO.
                continue
            if values == [0, 0, 0]:
                return {"conc": third["concurrency"], "base_conc": first["concurrency"],
                        "growth_ratios": (0.0, 0.0),
                        "e2e_p95_ms": [row["lat_p95_ms"] for row in (first, second, third)],
                        "formula": "adjacent_closed_zero_goodput_v1",
                        "zero_goodput_boundary": True}
            continue
        if values[0] <= 0:
            continue
        growth = (second[metric] / first[metric] - 1,
                  third[metric] / second[metric] - 1)
        latencies = (first.get("lat_p95_ms"), second.get("lat_p95_ms"), third.get("lat_p95_ms"))
        if any(value is None for value in latencies):
            continue
        # The first point must be the Goodput peak of all preceding
        # SLO-compliant, decision-eligible tiers, not merely the leftmost
        # member of a numerically convenient triple.
        preceding = [row for row in rows
                     if row["concurrency"] <= first["concurrency"]
                     and row.get("sample_observation_eligible" if exploratory else "decision_eligible")
                     and (exploratory or (metric == "total_tpm" or row.get("slo_compliant")))
                     and isinstance(row.get(metric), (int, float))
                     and not isinstance(row.get(metric), bool)]
        prior_peak = max((row[metric] for row in preceding), default=None)
        first_is_peak = prior_peak is not None and first[metric] == prior_peak
        if (first_is_peak and all(value < 0.05 for value in growth)
                and latencies[2] > 1.5 * latencies[0]):
            return {"conc": third["concurrency"], "base_conc": first["concurrency"],
                    "growth_ratios": growth, "e2e_p95_ms": latencies, "formula": ("adjacent_closed_raw_total_tpm_v1" if metric == "total_tpm" else "adjacent_closed_goodput_v2")}
    return None


def _slo_breaches(rows: list[dict], plan: dict | None = None) -> list[tuple[dict, list[str]]]:
    # This new contract is intentionally restricted to the explicit Agent
    # plan; do not infer the task-success profile from an empty result row.
    slo = get_slo((plan or {}).get("slo_profile", "agent"
                  if rows and rows[0].get("task_success_pct") is not None else "chat"))
    breaches = []
    for row in rows:
        if row.get("decision_eligible") or _recording_transport_gap(plan or {}, row):
            metrics = sorted(set(row.get("slo_violations") or [])
                             | set(row.get("task_slo_violations") or []))
        else:
            metrics = []
        if row.get("error_rate", 0) > slo["error_rate_pct"]:
            metrics.append("technical_error_rate_pct")
        if metrics:
            breaches.append((row, metrics))
    return breaches


def _first_slo_stop(rows: list[dict]) -> dict | None:
    """Retain the legacy explicit opt-in; it is not the new default contract."""
    breaches = _slo_breaches(rows)
    if not breaches:
        return None
    row, metrics = breaches[0]
    slo = get_slo("agent" if rows and rows[0].get("task_success_pct") is not None else "chat")
    compliant = [previous["concurrency"] for previous in rows
                 if previous["concurrency"] < row["concurrency"]
                 and previous.get("decision_eligible")
                 and previous.get("slo_compliant")
                 and not previous.get("task_slo_violations")
                 and previous.get("error_rate", 0) <= slo["error_rate_pct"]]
    return {"action": "slo_wall", "conc": row["concurrency"],
            "metrics": metrics, "last_slo_compliant_conc": max(compliant) if compliant else None,
            "rule": "first_eligible_completed_tier_slo_breach"}


def _next_tier_after_slo_breach(plan: dict, rows: list[dict]) -> dict | None:
    """Complete the tier after the first eligible SLO breach before stopping."""
    breaches = _slo_breaches(rows, plan)
    if not breaches:
        return None
    first, metrics = breaches[0]
    if rows[-1]["concurrency"] == first["concurrency"]:
        # Preserve this first breach as the pending stop boundary. Blocking
        # anomalies are already handled before this clean-evidence branch;
        # after the next tier arrives, evaluate() must still find this row.
        return None
    following = [row for row in rows if row["concurrency"] > first["concurrency"]]
    if not following or following[0]["concurrency"] != _next_conc([first]):
        raise RuntimeError("the tier after the first SLO breach must be the next contiguous concurrency")
    if any(not (row.get("sample_observation_eligible", row.get("decision_eligible"))
                or _recording_transport_gap(plan, row)) for row in following):
        raise RuntimeError("the next tier must have complete evidence without rewriting an anomaly")
    compliant = [row["concurrency"] for row in rows
                 if row["concurrency"] < first["concurrency"] and row.get("slo_compliant")]
    return {"action": "slo_wall", "conc": following[0]["concurrency"],
            "first_breach_conc": first["concurrency"], "metrics": metrics,
            "last_slo_compliant_conc": max(compliant) if compliant else None,
            "rule": "next_tier_after_first_slo_breach",
            "reason": "the complete tier after the first eligible SLO breach has been measured"}


def _transport_is_recording_only(plan: dict, block: dict | None, attempt: int) -> bool:
    # observe_and_continue plans treat transport anomalies as recorded evidence,
    # not as terminal stops: the queue keeps climbing until measured plateau.
    return (attempt == 0 and block is not None
            and block["kind"] == "transport_observation_anomaly"
            and plan.get("form") == "agent"
            and plan.get("transport_failure_policy") == "record_and_continue"
            and plan.get("transport_reverify_per_tier") is False
            and plan.get("slo_stop_policy") in ("next_tier_after_first_slo_breach",
                                                "observe_and_continue"))


def _pressure_boundary(rows: list[dict]) -> dict | None:
    for left, right in zip(rows, rows[1:]):
        if not (left.get("decision_eligible") and right.get("decision_eligible")):
            continue
        shared = (set(left.get("slo_violations") or []) | set(left.get("task_slo_violations") or [])) & (
            set(right.get("slo_violations") or []) | set(right.get("task_slo_violations") or []))
        slo = get_slo("agent" if right.get("task_success_pct") is not None else "chat")
        if min(left["error_rate"], right["error_rate"]) > slo["error_rate_pct"]:
            shared.add("technical_error_rate_pct")
        if shared:
            return {"action": "slo_wall", "conc": right["concurrency"],
                    "metrics": sorted(shared), "start_conc": left["concurrency"],
                    "reason": "same controlled SLO metric breached on two consecutive eligible tiers"}
    return None


def _blocking(row: dict, slo: dict) -> dict | None:
    flags = set(row.get("error_flags") or []) & BLOCKING_FLAGS
    if flags:
        return {"kind": sorted(flags)[0], "flags": sorted(flags),
                "reason": "classified service/gateway/stream anomaly; not automatically a model capacity limit"}
    if row["error_rate"] > 5:
        return {"kind": "service_fault", "flags": ["service_fault_error_rate"],
                "reason": "observed technical error rate exceeds the 5% exploration guard"}
    if row.get("agent_transport_failures", 0):
        # A low-rate network failure is neither a capacity wall nor a clean tier.
        # Preserve all measured successful-token/task values in a held original;
        # only its controller-issued isolated reverify can enter plateau analysis.
            return {"kind": "transport_observation_anomaly",
                "flags": ["transport_observation_anomaly"],
                "reason": "request-level transport failure in a complete audited Agent window; preserve the original and permit one isolated same-load reverify"}
    return None


def _format_block(row: dict, block: dict, attempt: int) -> dict:
    repeated = attempt > 0
    return {"action": block["kind"] if repeated else "hold_diagnose",
            "conc": row["concurrency"], "attempt": attempt,
            "error_flags": block["flags"], "reason": block["reason"] + (
                "; single full-window reverify still blocked" if repeated
                else "; preserve original and permit exactly one isolated same-load reverify")}


def _first_closed_plateau(plan: dict, rows: list[dict], metric: str = "goodput",
                          exploratory: bool = False) -> dict | None:
    """Certify only the first plateau whose full prefix has no earlier SLO wall.

    The scan stops as soon as this triple closes. Later handcrafted/spliced
    observations cannot redefine the peak or keep escalating after the stop.
    """
    for index in range(len(rows) - 2):
        prefix = rows[:index + 3]
        triple = rows[index:index + 3]
        plateau = _plateau(plan, prefix, metric, exploratory=exploratory)
        if (plateau is not None
                and plateau["conc"] == triple[2]["concurrency"]
                and plateau["base_conc"] == triple[0]["concurrency"]):
            return {"conc": triple[2]["concurrency"],
                    "base_conc": triple[0]["concurrency"],
                    "growth_ratios": plateau["growth_ratios"],
                    "e2e_p95_ms": [row["lat_p95_ms"] for row in triple],
                    "formula": plateau["formula"],
                    "zero_goodput_boundary": plateau.get("zero_goodput_boundary", False),
                    "confidence": ("observed_low_sample_candidate" if exploratory
                                   else "high_sample_certified"),
                    "sample_gaps": sorted({gap for row in triple for gap in
                                           row.get("sample_exploratory_gaps") or []})}
    return None


def _token_metrics(steady: dict, span: float, prefix: str = "") -> dict:
    """Validate raw or SLO-goodput token rates against the same complete window."""
    names = {"input_tokens": "in_tok_total", "output_tokens": "out_tok_total"}
    if prefix:
        names = {key: "goodput_slo_" + key for key in names}
        if "goodput_slo_input_tokens" not in steady and "goodput_input_tokens" in steady:
            names = {"input_tokens": "goodput_input_tokens",
                     "output_tokens": "goodput_output_tokens"}
    inputs, outputs = (steady.get(names[key]) for key in ("input_tokens", "output_tokens"))
    if not all(isinstance(value, (int, float)) and not isinstance(value, bool)
               and value >= 0 for value in (inputs, outputs)):
        raise RuntimeError("raw and Goodput token totals must be complete non-negative numbers")
    fields = {}
    for name, value in (("input", inputs), ("output", outputs), ("total", inputs + outputs)):
        tpm_name = (prefix + name + "_tpm") if prefix else name + "_tpm"
        measured = steady.get(tpm_name)
        expected = value * 60 / span
        # Agent aggregate emits three decimal TPM places. A half-unit
        # rounding difference is the same evidence, not a zero/unknown
        # token exemption or permission to bypass the denominator check.
        if not isinstance(measured, (int, float)) or isinstance(measured, bool) \
                or abs(measured - expected) > max(0.000501, expected * 0.000001):
            raise RuntimeError(f"{tpm_name} must equal its validated token total / effective window")
        fields[tpm_name] = measured
        fields[prefix + name + "_tokens"] = value
    return fields


def raw_token_metrics(steady: dict) -> dict:
    span = steady.get("window_s")
    if not isinstance(span, (int, float)) or isinstance(span, bool) or span <= 0:
        raise RuntimeError("raw TPM requires a positive effective window")
    return _token_metrics(steady, span)


def _leading_formal_tiers(rows: list[dict]) -> list[dict]:
    """No certified metric may cross a sparse or nonconcurrent observation."""
    try:
        previous = None
        for row in rows:
            if previous is not None and row["concurrency"] != _next_conc([previous]):
                raise RuntimeError("formal tiers cannot skip a measured concurrency")
            previous = row
    except RuntimeError:
        return []
    prefix = []
    for row in rows:
        if not row.get("decision_eligible"):
            break
        prefix.append(row)
    return prefix


def _certifiable_rows(rows: list[dict]) -> list[dict]:
    """A formal domain may begin after sparse observations, never in the middle."""
    previous = None
    for row in rows:
        if previous is not None and row["concurrency"] != _next_conc([previous]):
            return []
        previous = row
    domain = None
    for row in rows:
        if row.get("decision_eligible"):
            if domain is None:
                domain = []
            domain.append(row)
        elif domain is not None:
            return []
    return domain or []


def _first_closed_plateau_with_prefix(plan: dict, rows: list[dict], metric: str):
    return _first_closed_plateau(plan, rows, metric, exploratory=True)


def _recording_transport_gap(plan: dict, row: dict) -> bool:
    gaps = set(row.get("decision_gaps") or [])
    tool_context_gap = "all_agent_model_calls_and_tasks_must_have_synthetic_tool_context"
    return (plan.get("form", "agent") == "agent"
            and plan.get("slo_stop_policy", "next_tier_after_first_slo_breach") in {
                "next_tier_after_first_slo_breach", "observe_and_continue"}
            and plan.get("transport_failure_policy", "record_and_continue") == "record_and_continue"
            and plan.get("transport_reverify_per_tier", False) is False
            and row.get("agent_transport_failures", 0) > 0
            and not row.get("decision_eligible")
            and gaps == {tool_context_gap}
            and row.get("sample_exploratory_gaps") == []
            and (row.get("cache") or {}).get("certification_required") is not True
            and row.get("measurement_window_s", 0) >= plan.get("measure_s", 1800)
            and row.get("requests", 0) == row.get("errors", -1) + row.get("success", -2)
            and not (set(row.get("error_flags") or []) & BLOCKING_FLAGS)
            and row.get("error_rate", 100) <= 5)


def _next_for_clean(plan: dict, rows: list[dict]) -> dict:
    for previous, current in zip(rows, rows[1:]):
        if current["concurrency"] != _next_conc([previous]):
            return {"action": "observation_low_confidence", "conc": rows[-1]["concurrency"],
                    "reason": "nonconcurrent tiers cannot authorize a new tier"}
    if any(
            not (row.get("sample_observation_eligible", row.get("decision_eligible"))
                 or _recording_transport_gap(plan, row)) for row in rows):
        return {"action": "observation_low_confidence", "conc": rows[-1]["concurrency"],
                "reason": "incomplete fixed-window technical evidence cannot authorize escalation"}
    # The selected contract is immutable plan identity, not a monitor toggle.
    # A recommended SLO is an experience boundary; it is not inferred to be
    # the raw throughput ceiling when this new batch explicitly continues.
    if plan["form"] == "agent" and plan.get("slo_stop_policy") == "next_tier_after_first_slo_breach":
        slo_stop = _next_tier_after_slo_breach(plan, rows)
        if slo_stop is not None:
            return slo_stop
    elif plan["form"] == "agent" and plan.get("slo_stop_policy") != "observe_and_continue":
        first_slo_stop = _first_slo_stop(rows)
        if first_slo_stop is not None:
            return first_slo_stop
    if plan["form"] == "dataset":
        if (rows[-1].get("cache", {}).get("certification_required")
                and not rows[-1].get("decision_eligible")):
            return {"action": "observation_low_confidence", "conc": rows[-1]["concurrency"],
                    "reason": "explicit cache certification failed; raw TPM is preserved without authorizing the next tier"}
        plateau = _first_closed_plateau_with_prefix(plan, rows, "total_tpm")
        if plateau:
            return {"action": "capacity_plateau", "track": "raw_total_tpm", **plateau,
                    "reason": "three adjacent complete observed tiers close on raw total TPM; confidence is recorded independently; SLO Goodput is reported separately"}
        conc = _next_conc(rows)
        return {"action": "continue", "conc": conc, "attempt": 0,
                "sample_limited": any(not row.get("decision_eligible") for row in rows),
                "cooldown_s": plan["cooldown"] if rows else 0}
    # Raw TPM, request-SLO Goodput TPM and complete-task Goodput are separate
    # stopping tracks. A closed track is recorded; it must not mask an open one.
    closed_tracks = {}
    for measured_key in ("total_tpm", "goodput_total_tpm"):
        closed = _first_closed_plateau(plan, rows, measured_key, exploratory=True)
        if closed is not None:
            closed_tracks[measured_key] = {
                "track": measured_key, "token_track": True, **closed,
                "reason": "three adjacent complete observed tiers close this measured token-TPM track"}
    pressure = _pressure_boundary(rows)
    # Task Goodput already excludes SLO-failing tasks. Its platform closure is
    # independent of whether the remaining raw requests meet their SLO too.
    task_plateau = _first_closed_plateau(plan, rows, exploratory=True)
    if task_plateau is not None:
        closed_tracks["goodput"] = {
            "track": "goodput", "token_track": False, **task_plateau,
            "reason": "complete natural-task Goodput platform is closed independently of token throughput"}
    if pressure is not None:
        # SLO degradation is observed and reported; it cannot abbreviate raw
        # capacity search before all three measured tracks have actually closed.
        pressure = dict(pressure, closed_tracks=closed_tracks,
                        stop_scope="independent_slo_boundary_not_unmeasured_tracker_closure")
    if len(closed_tracks) == 3:
        return {"action": "capacity_plateau", "track": "all_measured_tracks",
                "all_tracks_closed": True, "closed_tracks": closed_tracks,
                "conc": rows[-1]["concurrency"],
                "reason": "raw token TPM, request-SLO Goodput token TPM and complete-task Goodput are each closed; no track was inferred from another"}
    return {"action": "continue", "conc": _next_conc(rows), "attempt": 0,
            "closed_tracks_pending_other_measurements": closed_tracks,
            "pressure_boundary_pending_other_measurements": pressure,
            "cooldown_s": plan["cooldown"]}
    # Kept unreachable legacy return removed: peaks must never overwrite one another.


def _candidate_action(plan: dict, rows: list[dict]) -> dict:
    if not rows:
        return {"action": "continue", "conc": plan.get("initial_concurrency", SEED_TIERS[0]),
                "attempt": 0, "cooldown_s": 0}
    current = rows[-1]
    block = _blocking(current, get_slo(plan["slo_profile"]))
    if block and not _transport_is_recording_only(plan, block, int(current.get("attempt", 0))):
        # Service/gateway/stream anomalies always precede sample sufficiency.
        # A new scan may explicitly preserve transport failures as terminal
        # evidence instead of reissuing a very expensive slow window to pass.
        if (int(current.get("attempt", 0)) == 0
                and plan.get("transport_reverify_per_tier") is False
                and block["kind"] == "transport_observation_anomaly"):
            return {"action": "transport_observation_anomaly", "conc": current["concurrency"],
                    "attempt": 0, "error_flags": block["flags"],
                    "reason": "preserve the original transport-failure window; this batch does not issue a same-load retry or authorize a higher tier",
                    "new_model_requests": 0}
        return _format_block(current, block, int(current.get("attempt", 0)))
    pending_first_breach = (
        plan.get("slo_stop_policy") == "next_tier_after_first_slo_breach"
        and _transport_is_recording_only(plan, block, int(current.get("attempt", 0)))
        and any(row["concurrency"] == current["concurrency"]
                for row, _ in _slo_breaches([current], plan))
        and set(current.get("decision_gaps") or []) == {
            "all_agent_model_calls_and_tasks_must_have_synthetic_tool_context"}
    )
    sample_incomplete = not (
        current.get("sample_observation_eligible", current.get("decision_eligible"))
        or _recording_transport_gap(plan, current)
        or pending_first_breach
    )
    cache_not_certified = (current.get("cache", {}).get("certification_required")
                           and not current.get("decision_eligible"))
    if sample_incomplete or cache_not_certified:
        return {"action": "observation_low_confidence", "conc": current["concurrency"],
                "reason": "insufficient samples or failed explicit cache certification; retain this raw observation without escalation",
                "requires": "same load/concurrency in a newly authorized isolated evidence run; never repeat-to-pass"}
    return _next_for_clean(plan, rows)


def superseded_transport_remains_recorded(observation: dict) -> bool:
    """Acknowledge an old stop without erasing its measurement or failure count."""
    return (int(observation.get("attempt", 0)) == 0
            and observation.get("agent_transport_failures", 0) > 0
            and observation.get("decision", {}).get("action") == "transport_observation_anomaly"
            and not (set(observation.get("error_flags") or []) & BLOCKING_FLAGS)
            and observation.get("error_rate", 100) <= 5
            and observation.get("measurement_window_s", 0) >= 1800)


def evaluate(plan: dict, observations: list[dict]) -> dict:
    """Derive a dispatch decision without mutating evidence or repairing old anomalies."""
    if not observations:
        return {"action": "continue", "conc": plan.get("initial_concurrency", SEED_TIERS[0]),
                "attempt": 0, "cooldown_s": 0}
    terminal = observations[-1].get("decision", {}).get("action") not in (None, "continue", "recorded")
    if terminal and not (plan.get("slo_stop_policy") == "next_tier_after_first_slo_breach"
                         and superseded_transport_remains_recorded(observations[-1])):
        return dict(observations[-1]["decision"])
    rows = effective_rows(observations)
    # A same-concurrency retry must not evaluate itself as a new plateau pair.
    if any(row.get("attempt") == 1 for row in rows):
        return _next_for_clean(plan, rows)
    return _candidate_action(plan, rows)


def adopt_replayed_observation(plan: dict, state: dict, result: dict) -> dict:
    """Re-evaluate one already captured observation, never refresh its measurements.

    This is deliberately limited to a single low-confidence c8 stop caused by
    redacted task rows. It cannot add traffic, consume a reverify, cross an
    anomaly, or turn a genuine capacity/SLO stop into an escalation.
    """
    old = state.get("observations") or []
    if (state.get("stage") != "observation_low_confidence" or len(old) != 1
            or state.get("pending_conc") != 8 or state.get("pending_attempt") != 0
            or old[0].get("concurrency") != 8 or old[0].get("attempt", 0) != 0
            or old[0].get("decision", {}).get("action") != "observation_low_confidence"):
        raise RuntimeError("only the exact retained single-c8 evidence stop may be re-evaluated")
    previous = old[0]
    if (result.get("concurrency") != 8
            or result.get("result_sha256") != previous.get("result_sha256")
            or result.get("agent_audit_evidence", {}).get("schema") != "agent-audit-window-replay-v1"):
        raise RuntimeError("replayed observation is not bound to the same original result/audit")
    decision = _candidate_action(plan, [result])
    if decision["action"] != "continue" or decision["conc"] != 16:
        raise RuntimeError("recalculation did not establish a clean, technical c16 authorization")
    permitted_changes = {"decision", "decision_gaps", "decision_eligible", "attempt",
                         "sample_observation_eligible", "sample_decision_eligible",
                         "sample_confidence", "sample_exploratory_gaps",
                         "slo_violations_observational", "sample_advisory",
                         "latency_evidence_scope", "agent_audit_evidence"}
    differences = {key for key in previous.keys() | result.keys()
                   if previous.get(key) != result.get(key)} - permitted_changes
    if differences:
        raise RuntimeError("replayed observation changed original measurement evidence: "
                           + repr(sorted(differences)))
    updated = dict(result, attempt=0, decision=decision)
    state["observations"] = [updated]
    state["decision"] = decision
    state["stage"] = "running"
    state["pending_conc"], state["pending_attempt"] = 16, 0
    return decision


def apply_result(plan: dict, state: dict, result: dict, attempt: int = 0) -> dict:
    conc = result.get("concurrency")
    if conc != state.get("pending_conc") or attempt != state.get("pending_attempt"):
        raise RuntimeError("result is not the exact concurrency/attempt authorized by this state")
    if attempt not in (0, 1):
        raise RuntimeError("at most one original and one reverify are permitted")
    if any(row["concurrency"] == conc and row.get("attempt", 0) == attempt
           for row in state["observations"]):
        raise RuntimeError("duplicate observation not permitted")
    if attempt == 1 and not any(row["concurrency"] == conc and row.get("attempt", 0) == 0
                                for row in state["observations"]):
        raise RuntimeError("reverify must retain its original observation")
    if any(row["concurrency"] > conc for row in state["observations"]):
        raise RuntimeError("tier ordering cannot move backwards or splice an old higher tier")
    if state["stage"] != "running" and state["stage"] != "hold_diagnose":
        raise RuntimeError(f"terminal state does not accept new load: {state['stage']}")
    if state["stage"] == "hold_diagnose" and attempt != 1:
        raise RuntimeError("a held original cannot be replaced; explicit isolated reverify is required")
    previous = effective_rows(state["observations"])
    row = dict(result, attempt=attempt)
    candidate = dict(row)
    block = _blocking(candidate, get_slo(plan["slo_profile"]))
    if block and not _transport_is_recording_only(plan, block, attempt):
        # Keep service, gateway and stream errors as the first blocking gate;
        # no SLO stop or sample exception may hide these classifications.
        decision = _candidate_action(plan, previous + [candidate])
    elif plan.get("transport_reverify_per_tier") is False:
        analysis = previous + [candidate]
        block = _blocking(candidate, get_slo(plan["slo_profile"]))
        pending_first_breach = (
            plan.get("slo_stop_policy") == "next_tier_after_first_slo_breach"
            and _transport_is_recording_only(plan, block, attempt)
            and any(row["concurrency"] == conc
                    for row, _ in _slo_breaches([candidate], plan))
            and set(candidate.get("decision_gaps") or []) == {
                "all_agent_model_calls_and_tasks_must_have_synthetic_tool_context"}
        )
        if pending_first_breach:
            # This row establishes the first breach; a separate following full
            # window is still mandatory. Complete rows elsewhere close on the
            # tier *after* the breach through the ordinary clean-evidence path.
            decision = {"action": "continue", "conc": _next_conc(analysis),
                        "attempt": 0, "cooldown_s": plan["cooldown"],
                        "pending_next_tier_after_first_slo_breach": True,
                        "first_breach_conc": conc,
                        "transport_failures_preserved": True}
        else:
            decision = _candidate_action(plan, analysis)
    else:
        replacement = previous and previous[-1]["concurrency"] == conc
        if replacement:
            if attempt != 1 or previous[-1].get("attempt", 0) != 0:
                raise RuntimeError("only the isolated reverify may replace an original analysis row")
            analysis = previous[:-1] + [candidate]
        else:
            if attempt != 0:
                raise RuntimeError("a reverify must replace its held original, not add another concurrency")
            analysis = previous + [candidate]
        decision = _candidate_action(plan, analysis)
    row["decision"] = decision
    state["observations"].append(row)
    state["decision"] = decision
    state["stage"] = ("running" if decision["action"] == "continue" else decision["action"])
    if decision["action"] == "continue":
        state["pending_conc"], state["pending_attempt"] = decision["conc"], 0
    elif decision["action"] == "hold_diagnose":
        state["pending_conc"], state["pending_attempt"] = conc, 1
    return decision


def authorize_reverify(plan: dict, state: dict) -> dict:
    if plan.get("transport_reverify_per_tier") is False:
        raise RuntimeError("this measured transport boundary cannot consume a reverify")
    if state.get("stage") != "hold_diagnose" or state.get("pending_attempt") != 1:
        raise RuntimeError("only a recorded original anomaly may be reverified once")
    conc = state["pending_conc"]
    originals = [row for row in state["observations"]
                 if row["concurrency"] == conc and row.get("attempt", 0) == 0]
    if len(originals) != 1 or any(row["concurrency"] == conc and row.get("attempt") == 1
                                   for row in state["observations"]):
        raise RuntimeError("reverify original identity is ambiguous or has already been consumed")
    return {"action": "continue", "conc": conc, "attempt": 1,
            "same_load_plan_sha256": plan_sha256(plan),
            "reason": "explicit authorization: one new complete-window, same-load, isolated reverify"}


def reverify_result_path(plan: dict, conc: int, filename: str) -> Path:
    return Path(plan["outputs_dir"]) / f"reverification_c{conc}" / plan["sid"] / filename


def _complete_peak(rows: list[dict], metric: str, stop: dict | None = None) -> dict | None:
    """Report the measured peak in the prefix of its own completed track."""
    candidates = [row for row in rows if row.get("sample_observation_eligible")
                  and isinstance(row.get(metric), (int, float))
                  and not isinstance(row.get(metric), bool)]
    if stop is not None:
        candidates = [row for row in candidates if row["concurrency"] <= stop["base_conc"]]
    peak = max(candidates, key=lambda row: row[metric], default=None)
    if peak is None:
        return None
    return {"concurrency": peak["concurrency"],
            "input_tpm": peak["input_tpm"], "output_tpm": peak["output_tpm"],
            "total_tpm": peak["total_tpm"], "goodput_input_tpm": peak["goodput_input_tpm"],
            "goodput_output_tpm": peak["goodput_output_tpm"],
            "goodput_total_tpm": peak["goodput_total_tpm"],
            "measurement_window_s": peak["measurement_window_s"],
            "sample_confidence": peak["sample_confidence"],
            "requests": peak["requests"], "technical_success": peak["technical_success"],
            "cache": peak.get("cache"), "confirmed_by": stop,
            "high_sample_certified": bool(peak.get("decision_eligible"))}


def _agent_summary(plan: dict, rows: list[dict], decision: dict) -> dict:
    closed = dict(decision.get("closed_tracks")
                  or decision.get("closed_tracks_pending_other_measurements") or {})
    slo = get_slo(plan["slo_profile"])
    breaches = [row["concurrency"] for row in rows if row.get("decision_eligible")
                and (row.get("slo_violations") or row.get("task_slo_violations")
                     or row.get("error_rate", 0) > slo["error_rate_pct"])]
    compliant = [row["concurrency"] for row in rows if row.get("decision_eligible")
                 and row.get("slo_compliant") and not row.get("task_slo_violations")
                 and row.get("error_rate", 0) <= slo["error_rate_pct"]]
    track = decision.get("track")
    metric = {"raw_total_tpm": "total_tpm"}.get(track, track)
    if (decision.get("action") == "capacity_plateau"
            and metric in {"total_tpm", "goodput_total_tpm", "goodput"}
            and decision.get("base_conc") is not None):
        closed[metric] = {key: value for key, value in decision.items()
                          if key in {"track", "base_conc", "conc", "confidence", "sample_gaps"}}
    task_peak = max((row for row in rows if row.get("goodput") is not None
                     and (closed.get("goodput") is None
                          or row["concurrency"] <= closed["goodput"]["base_conc"])),
                    key=lambda row: row["goodput"], default=None)
    goodput_summary = None
    if task_peak is not None:
        goodput_summary = {"concurrency": task_peak["concurrency"],
            "goodput_tasks_per_min": task_peak["goodput"],
            "goodput_tasks": task_peak.get("goodput_detail", {}).get("goodput_tasks"),
            "natural_terminal_tasks": task_peak.get("natural_terminal_tasks"),
            "measurement_window_s": task_peak["measurement_window_s"],
            "sample_confidence": task_peak.get("sample_confidence"),
            "confirmed_by": closed.get("goodput"),
            "high_sample_certified": bool(task_peak.get("decision_eligible"))}
    return {
        "schema": "agent-three-independent-measurements-v1",
        "capacity_selection_track": (decision.get("rule", "first_eligible_completed_tier_slo_breach")
                                     if decision.get("action") == "slo_wall"
                                     else "independent_three_tracks"),
        "first_slo_breach_tier": (decision.get("first_breach_conc", rows[-1]["concurrency"])
                                  if decision.get("action") == "slo_wall"
                                  else breaches[0] if breaches else None),
        "last_slo_compliant_tier": (decision.get("last_slo_compliant_conc")
                                    if decision.get("action") == "slo_wall" else
                                    (max(conc for conc in compliant if conc < breaches[0])
                                     if breaches and any(conc < breaches[0] for conc in compliant) else None)),
        "slo_boundary_is_not_raw_capacity": True,
        "raw_total_tpm": _complete_peak(rows, "total_tpm", closed.get("total_tpm")),
        "goodput_total_tpm": _complete_peak(rows, "goodput_total_tpm", closed.get("goodput_total_tpm")),
        "goodput_tasks": goodput_summary,
        "closed_tracks": closed,
        "stop_decision": decision,
        "tasks_are_not_token_tpm": True,
        "tool_execution_verified": False,
        "note": "Each peak is from independent fixed-window measurements; no task count or other track substitutes for per-request server-usage Token TPM. Fixed-window observations are not a long-term SLA or real-tool SLA."}


def summary(plan: dict, observations: list[dict], decision: dict | None = None) -> dict:
    decision = decision if decision is not None else evaluate(plan, observations)
    rows = effective_rows(observations)
    if plan["form"] == "agent":
        return _agent_summary(plan, rows, decision)
    candidates = [row for row in rows if row.get("goodput") is not None]
    best = max(candidates, key=lambda row: row["goodput"], default=None)
    certified_best = None
    track = decision.get("track", "goodput")
    if track not in {"goodput", "raw_total_tpm", "total_tpm", "goodput_total_tpm"}:
        track = "goodput"
    raw_rows = [row for row in rows if isinstance(row.get("total_tpm"), (int, float))
                and not isinstance(row.get("total_tpm"), bool)]
    raw_best = max(raw_rows, key=lambda row: row["total_tpm"], default=None)
    formal_rows = _certifiable_rows(rows)
    formal_raw_best = max(formal_rows, key=lambda row: row["total_tpm"], default=None)
    raw_certified = None
    if decision.get("action") == "capacity_plateau":
        floor = decision.get("base_conc", -1)
        domain = [row for row in rows
                  if row["concurrency"] <= floor
                  and (not row.get("cache", {}).get("certification_required")
                       or row.get("cache", {}).get("status") == "warm_verified")
                  and row.get("decision_eligible") and row.get("slo_compliant")
                  and isinstance(row.get("goodput"), (int, float))
                  and not isinstance(row.get("goodput"), bool)
                  and row.get("goodput", 0) > 0
                  and not _blocking(row, get_slo(plan["slo_profile"]))]
        closing_rows = [row for row in rows if row["concurrency"] <= decision["conc"]]
        plateau = _plateau(plan, closing_rows, "goodput")
        if plateau and plateau["conc"] == decision["conc"]:
            peak = max(domain, key=lambda row: row["goodput"])
            certified_best = {"concurrency": peak["concurrency"], "goodput": peak["goodput"],
                              "confirmed_by": plateau, "cache_status": peak["cache"]["status"],
                              "cache_target_is_not_a_raw_peak_gate": True}
    for left, right in zip(rows, rows[1:]):
        if (left.get("sample_decision_eligible") and right.get("sample_decision_eligible")
                and right["concurrency"] != _next_conc([left])):
            raise LookupError("C_knee cannot cross an unmeasured or nonconsecutive tier")
    eligible = [row for row in rows if row.get("sample_decision_eligible") and row.get("ttft_p95_ms") is not None]
    baseline = min((row["ttft_p95_ms"] for row in eligible), default=None)
    knee = None
    for left, right in zip(eligible, eligible[1:]):
        if right["concurrency"] != _next_conc([left]):
            raise LookupError("C_knee must use consecutive sample-eligible tiers; cache is a separate certification dimension")
        if (right.get("decision_eligible") and right.get("ttft_p95_ms") is not None
                and baseline is not None and baseline > 0
                and left["ttft_p95_ms"] > 3 * baseline
                and right["ttft_p95_ms"] > 3 * baseline):
            knee = left["concurrency"]
            break
    slo = get_slo(plan["slo_profile"])
    slo_boundary = _pressure_boundary(rows) if plan["form"] == "dataset" else None
    goodput_plateau = _first_closed_plateau(plan, rows) if plan["form"] == "dataset" else None
    safe_candidates = [row for row in rows if row.get("decision_eligible")
                       and row.get("slo_compliant")
                       and row.get("technical_success_rate_pct", -1) >= 100 - slo["error_rate_pct"]
                       and not _blocking(row, slo)]
    safe = []
    for row in safe_candidates:
        if _safe_gaps(plan, row):
            continue
        safe.append(row["concurrency"])
    gaps = {}
    for row in rows:
        reasons = []
        if not row.get("decision_eligible"):
            reasons.append("sample/cache decision gate")
        if not row.get("slo_compliant"):
            reasons.append("SLO not fully compliant")
        reasons.extend(_safe_gaps(plan, row))
        gaps[f"c{row['concurrency']}"] = sorted(set(reasons))
    formal_plateau = _first_closed_plateau(plan, formal_rows, "total_tpm")
    if (track == "raw_total_tpm" and decision.get("action") == "capacity_plateau"
            and formal_plateau is not None and formal_plateau["conc"] == decision["conc"]
            and formal_plateau["base_conc"] == decision["base_conc"]):
        domain = [row for row in rows if row["concurrency"] <= decision["base_conc"]
                  and row.get("decision_eligible") and isinstance(row.get("total_tpm"), (int, float))
                  and not isinstance(row.get("total_tpm"), bool) and not _blocking(row, get_slo(plan["slo_profile"]))]
        raw_peak = max(domain, key=lambda row: row["total_tpm"], default=None)
        if raw_peak is not None:
            raw_certified = {"concurrency": raw_peak["concurrency"],
                             "total_tpm": raw_peak["total_tpm"], "confirmed_by": decision,
                             "technical_success_only_not_slo_goodput": True}
    return {
        "C_raw_total_tpm_candidate": ({"concurrency": raw_best["concurrency"],
                                      "total_tpm": raw_best["total_tpm"], "certified": False}
                                     if raw_best else None),
        "C_raw_total_tpm": raw_certified,
        "C_raw_total_tpm_high_sample_candidate": ({"concurrency": formal_raw_best["concurrency"],
                                                 "total_tpm": formal_raw_best["total_tpm"],
                                                 "platform_closure_required": True}
                                                if formal_raw_best else None),
        "C_goodput_total_tpm_candidate": ({"concurrency": best["concurrency"], "goodput_total_tpm": best["goodput_total_tpm"]}
                                         if best else None),
        "C_best_tput_candidate": ({"concurrency": best["concurrency"],
                                   "goodput": best["goodput"],                                   "certified": False} if best else None),
        "C_best_tput": certified_best,
        "C_max_safe_candidate": (max(row["concurrency"] for row in safe_candidates)
                                 if safe_candidates else None),
        "C_max_safe": max(safe) if safe else None,
        "observed_slo_boundary": slo_boundary,
        "observed_goodput_plateau": goodput_plateau,
        "capacity_selection_track": track,
        "C_knee": knee, "ttft_p95_baseline_ms": baseline,
        "certification_gaps": gaps,
        "note": "This is a fixed 1800s intensity scan, not a 24-hour/long-duration SLA. C_max_safe remains a fixed-window candidate subject to independent service-resource evidence, not a long-run service guarantee. SOAK is deliberately excluded.",
    }


def _safe_gaps(plan: dict, row: dict) -> list[str]:
    gaps = list(row.get("decision_gaps") or [])
    evidence = row.get("service_evidence") or {}
    if not evidence.get("independent_model_resources_observed"):
        gaps.append("independent model/same-capacity-unit resource evidence unavailable")
    cache = row.get("cache") or {}
    if cache.get("certification_required") and cache.get("status") != "warm_verified":
        gaps.append("explicit warm-cache certification is incomplete")
    if cache.get("hit_pct") is None:
        gaps.append("raw cache ratio is unknown; no zero or warm domain is inferred")
    if row.get("measurement_window_s", 0) < plan["measure_s"]:
        gaps.append("complete 1800s measurement window is missing")
    if plan["form"] == "agent" and row.get("tool_execution_verified") is not True:
        gaps.append("synthetic Agent context is not real-tool end-to-end SLA verification")
    return gaps
