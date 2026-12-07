"""Fail-closed verification of one real-five-turn Agent acceptance certificate."""
from __future__ import annotations
import copy
import hashlib
import json
from pathlib import Path
from contextlib import closing
import sqlite3


def payload_sha256(value: dict) -> str:
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def verified_dataset_evidence(plan: dict, root: Path) -> dict:
    root = Path(root).resolve()
    path = root / ".capacity_scan.KIMI_PRO.WATER_DS.json"
    if path.is_file():
        if path.is_symlink():
            raise RuntimeError("Dataset evidence must be an ordinary file")
        dataset = json.loads(path.read_text(encoding="utf-8"))
    else:
        reference = json.loads((root / "dataset_evidence_reference.json").read_text(encoding="utf-8"))
        source = Path(reference["path"])
        if (reference.get("schema") != "accepted-read-only-dataset-evidence-v1"
                or reference.get("read_only") is not True
                or source.is_symlink() or not source.is_file()):
            raise RuntimeError("external Dataset evidence must be an explicitly bound read-only ordinary file")
        if (reference.get("sha256") != hashlib.sha256(source.read_bytes()).hexdigest()
                or reference.get("model") != plan.get("model")
                or reference.get("results_root") != str(root)):
            raise RuntimeError("Dataset reference identity or integrity differs from this Agent root")
        dataset = json.loads(source.read_text(encoding="utf-8"))
        if (dataset.get("sid") != "S-KIMI_PRO-WATER_DS-LIMIT"
                or dataset.get("model") != plan.get("model")
                or dataset.get("form") != "dataset"
                or not dataset.get("observations")):
            raise RuntimeError("external Dataset evidence is not this model's complete formal scan")
    if dataset.get("stage") not in {"capacity_plateau", "slo_wall"}:
        raise RuntimeError("Dataset formal scan must reach its evidence-based terminal state first")
    return dataset


def comparable_workload(plan: dict) -> dict:
    """Remove isolation metadata, never a real request or task-load field.

    A namespaced corpus has its own byte/token calibration. The common prompt
    template and tool-output token counts remain part of this comparison.
    """
    excluded = {"outputs_dir", "tokenizer_path", "results_tag", "run_id", "seed",
                "initial_concurrency", "slo_stop_policy", "transport_failure_policy",
                "transport_reverify_per_tier", "notes", "title", "agent_corpus_manifest",
                "old_evidence_policy", "concurrency", "reverify_attempt"}
    result = {key: copy.deepcopy(value) for key, value in plan.items() if key not in excluded}
    for field in ("tokenizer_path", "corpus_sha256", "first_request_prompt_tokens"):
        (result.get("context_calibration") or {}).pop(field, None)
    return result


def comparable_calibration_load(plan: dict, calibration_plan: dict,
                                accepted: dict) -> None:
    """Restore only the six declared calibration overrides before comparison.

    The original plan was calibrated before run-scoped prompt namespaces. Its
    concurrency-unit annotation and legacy stuck diagnostic are not a load
    change; the current Agent SLO/template still independently guards those.
    Everything else, including time budgets, topology and timeout, must match.
    """
    overrides = accepted.get("calibration_overrides")
    allowed = {"duration", "discard_s", "measure_s", "max_natural_tasks",
               "think_time", "sid"}
    if not isinstance(overrides, dict) or set(overrides) != allowed:
        raise RuntimeError("five-turn calibration overrides must exactly declare their six-field whitelist")
    # The certificate describes formal -> calibration. Reverse that exact
    # mapping: absent formal fields stay absent; no invented default is added.
    current_formal = comparable_workload(plan)
    restored = {key: copy.deepcopy(value) for key, value in calibration_plan.items()
                if key not in overrides}
    for key in overrides:
        if key in current_formal:
            restored[key] = copy.deepcopy(current_formal[key])
    current = current_formal
    original = comparable_workload(restored)
    # api_keys_all is an optional gateway fallback-list annotation. It is
    # expressly disabled by both plans; keep the actual primary api_key and
    # api_keys count in the comparison. Never accept a fallback credential or
    # multi-key capacity hidden in that historical convenience field.
    if (plan.get("fallback", {}).get("enabled") is not False
            or restored.get("fallback", {}).get("enabled") is not False):
        raise RuntimeError("calibration equivalence permits no fallback/key switching")
    if (original.get("api_key") != current.get("api_key")
            or original.get("api_keys") != current.get("api_keys")
            or len(current.get("api_keys") or []) != 1):
        raise RuntimeError("calibration must retain its exact single primary-key dispatch set")
    original["api_keys_all"] = current.get("api_keys_all")
    if (plan.get("capacity_unit") != "concurrent_sessions"
            or original.get("capacity_unit") != "concurrent_requests"):
        raise RuntimeError("historical calibration has an unexpected Agent concurrency annotation")
    original["capacity_unit"] = current["capacity_unit"]
    # This is the historical diagnostic-only threshold, unchanged in the
    # original formal template. The current Agent task/SLO limits are separate
    # and must remain exactly equal (they are not excluded).
    original["stuck_rule"] = current["stuck_rule"]
    current.pop("max_natural_tasks", None)
    original.pop("max_natural_tasks", None)
    if current != original:
        differences = {key: (current.get(key), original.get(key))
                       for key in current.keys() | original.keys()
                       if current.get(key) != original.get(key)}
        raise RuntimeError("real five-turn acceptance belongs to a different actual Agent load: "
                           + repr(sorted(differences)))


def verify_acceptance(plan: dict, root: Path) -> dict:
    """Requires the dataset phase to be complete and one accepted five-turn audit."""
    if plan.get("form") != "agent" or plan.get("tool_execution") != "simulated_context_only":
        raise RuntimeError(" Agent acceptance requires the fixed synthetic-context plan")
    dataset = verified_dataset_evidence(plan, root)
    from capacity_scan_policy import plan_sha256
    acceptance_path = root / "agent_real_acceptance.json"
    accepted = json.loads(acceptance_path.read_text(encoding="utf-8"))
    if accepted.get("payload_sha256") != payload_sha256(
            {key: value for key, value in accepted.items() if key != "payload_sha256"}):
        raise RuntimeError("Agent acceptance payload digest is invalid")
    evidence_root = Path(accepted.get("audit_path", "")).parent
    expected = {"schema": "agent-real-five-turn-accepted-v1", "model": plan.get("model"),
                "form": plan.get("form"), "turns": 5, "concurrency": 1,
                "message_lengths": [2, 5, 8, 11, 14], "formal_capacity_result": False,
                "technical_success_requests": 5, "natural_terminal_tasks": 1,
                "result_replay_independent": True, "plan_sha256": plan_sha256(plan),
                "evidence_root": str(evidence_root),
                "original_attempt_preserved": True,
                "result_path": str(evidence_root / "five_turn_calibration.json"),
                "audit_path": str(evidence_root / "five_turn_calibration.db")}
    for key, value in expected.items():
        if accepted.get(key) != value:
            raise RuntimeError("Agent acceptance field does not match this plan: " + key)
    result_path = Path(accepted["result_path"])
    audit_path = Path(accepted["audit_path"])
    if (hashlib.sha256(result_path.read_bytes()).hexdigest() != accepted.get("result_sha256")
            or hashlib.sha256(audit_path.read_bytes()).hexdigest() != accepted.get("audit_sha256")):
        raise RuntimeError("Agent acceptance evidence has been changed")
    result = json.loads(result_path.read_text(encoding="utf-8"))
    model_outputs = accepted.get("model_output_evidence") or []
    if (len(model_outputs) != 5 or any(
            not isinstance(evidence, dict)
            or evidence.get("content_chars", 0) + evidence.get("reasoning_chars", 0) <= 0
            or evidence.get("token_output_channel") not in {
                "content", "reasoning_content", "mixed_content_reasoning"}
            for evidence in model_outputs)):
        raise RuntimeError("Agent acceptance requires real model output on every turn")
    if (result.get("audit_request_rows") != 5 or result.get("audit_task_rows") != 1
            or result.get("steady", {}).get("natural_terminal_tasks") != 1):
        raise RuntimeError("real Agent calibration must contain exactly one natural complete task")
    calibration_root = (root / "agent_calibration").resolve()
    original_path = calibration_root / "five_turn_calibration.db"
    if (not evidence_root.is_relative_to(calibration_root)
            or evidence_root == calibration_root
            or not original_path.is_file()
            or accepted.get("original_audit_path") != str(original_path)
            or accepted.get("original_audit_sha256") != hashlib.sha256(original_path.read_bytes()).hexdigest()):
        raise RuntimeError("Agent acceptance must preserve and identify the original failed attempt")
    runner_path = evidence_root / "runner_plan.json"
    if (hashlib.sha256(runner_path.read_bytes()).hexdigest() != accepted.get("runner_plan_sha256")
            or accepted.get("runner_result_sid") != "CALIB-KIMI_PRO-WATER_AGENT-NOV24"
            or accepted.get("original_plan_sha256") is None
            or accepted.get("runtime_certificate_sha256") is None):
        raise RuntimeError("Agent acceptance plan/calibration identity is incomplete")
    if accepted.get("audit_bytes") != audit_path.stat().st_size:
        raise RuntimeError("Agent acceptance database size no longer matches the sealed evidence")
    with closing(sqlite3.connect("file:" + str(audit_path) + "?mode=ro", uri=True)) as connection:
        if connection.execute("pragma integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("Agent calibration SQLite integrity failed")
        lengths = list(connection.execute(
            "select trace_audit from request_trace order by worker,session_id,turn"))
        if [len(json.loads(value)["messages"]) for value, in lengths] != [2, 5, 8, 11, 14]:
            raise RuntimeError("real Agent message lengths[2,5,8,11,14] do not hold")
    import agent_runner
    calibration_plan = json.loads(runner_path.read_text(encoding="utf-8"))
    comparable_calibration_load(plan, calibration_plan, accepted)
    stats, steady = agent_runner.replay_audit(str(audit_path),
        json.loads(runner_path.read_text(encoding="utf-8")))
    if stats["n"] != steady["n"] or stats["n"] != 5 or len(steady["tasks"]) != 1:
        raise RuntimeError("real Agent calibration replay is not exactly one closed five-turn task")
    return accepted
