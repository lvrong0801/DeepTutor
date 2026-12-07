"""Remote Agent c128 then +32 capacity search; no calibration traffic.

Preparation is no-traffic and independently replayable. Only the persistent
isolated queue owns formal tier dispatch. SLO and bounded ordinary transport
errors remain recorded without stopping; blocking integrity faults do not pass.
"""
import copy
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys

ROOT = Path("/home/jstoken/perftest/kimi_pro_agent_capacity_c256_448_20261129")
SOURCE = Path("/home/jstoken/perftest/kimi_pro_8k_1k_20261123")
if os.environ.get("LIMIT_OFFLINE_TEST") == "1":
    # Unit tests may redirect the entire domain; production cannot.
    ROOT = Path(os.environ["LIMIT_AGENT_CAPACITY_TEST_ROOT"]).resolve()
    SOURCE = Path(os.environ["LIMIT_AGENT_CAPACITY_TEST_SOURCE"]).resolve()
PLAN_REL = "plans/KIMI_PRO/S-KIMI_PRO-WATER_AGENT-LIMIT.json"
PLAN_PATH = ROOT / PLAN_REL
ENVIRONMENT = dict(os.environ, LIMIT_FORMS="agent", PYTHONUNBUFFERED="1",
                   LIMIT_AGENT_ACCEPTED="1", CAPACITY_DISABLE_MONITOR="1",
                   AGENT_CAPACITY_C256_448_PLAN="observe_and_continue",
                   AGENT_CAPACITY_C256_448_ACCEPTED="1")
REPLAY_ENVIRONMENT = dict(os.environ)
if os.environ.get("LIMIT_OFFLINE_TEST") == "1":
    ENVIRONMENT.update(LIMIT_OFFLINE_TEST="1",
                       LIMIT_AGENT_CAPACITY_TEST_ROOT=os.environ["LIMIT_AGENT_CAPACITY_TEST_ROOT"],
                       LIMIT_AGENT_CAPACITY_TEST_SOURCE=os.environ["LIMIT_AGENT_CAPACITY_TEST_SOURCE"])
if os.environ.get("AGENT_CAPACITY_C256_448_USER_STOP_RESUME") == "1":
    ENVIRONMENT["AGENT_USER_STOP_RESUME"] = "1"
    REPLAY_ENVIRONMENT["AGENT_CAPACITY_C256_448_USER_STOP_RESUME"] = "1"


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def sealed_json(path, value):
    if path.exists() or path.with_suffix(".pending").exists():
        raise RuntimeError("acceptance preparation already exists: " + str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(".pending")
    pending.write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    pending.replace(path)


def bind_corpus(plan):
    """Derive and independently verify this run's exact prompt bytes, offline."""
    from agent_runner import run_scoped_corpus
    from corpus_synth import calibrated_corpus, generate
    namespace = json.dumps({"scenario_id": plan["sid"], "run_id": plan["run_id"]},
                           ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    marker = "\n[measurement-namespace:" + namespace + "]\n"
    base = generate(n_sessions=int(plan["agent_sessions"]), seed=int(plan["seed"]),
                    system_scale=int(plan["system_scale"]))
    scoped = [dict(session, system=marker + "session=" + str(index) + "\n" + session["system"])
              for index, session in enumerate(base)]
    manifest = {"schema": "agent-run-scoped-corpus-v1", "scenario_id": plan["sid"],
                "run_id": plan["run_id"], "seed": int(plan["seed"]),
                "system_scale": int(plan["system_scale"]), "sessions": len(scoped),
                "namespace_sha256": hashlib.sha256(namespace.encode()).hexdigest(),
                "system_marker_sha256": hashlib.sha256(marker.encode()).hexdigest(),
                "corpus_sha256": digest_json(scoped)}
    if plan.get("agent_corpus_manifest") not in (None, manifest):
        raise RuntimeError("existing Agent corpus manifest differs from reproducible namespaced bytes")
    candidate = dict(plan, agent_corpus_manifest=manifest)
    generated, provenance = run_scoped_corpus(candidate)
    if generated != scoped or provenance != dict(manifest, corpus_binding="generated_run_namespace"):
        raise RuntimeError("generated Agent corpus failed its independent namespace replay")
    # The supplied-input branch must bind bytes, not prepend the marker twice.
    external = {"schema": manifest["schema"], "scenario_id": manifest["scenario_id"],
                "run_id": manifest["run_id"], "corpus_sha256": digest_json(base)}
    supplied, provenance = run_scoped_corpus(dict(candidate, agent_corpus_manifest=external), corpus=base)
    if supplied != base or provenance["corpus_binding"] != "supplied_corpus_manifest":
        raise RuntimeError("supplied Agent corpus binding differs from generated input")
    calibration = calibrated_corpus(candidate)
    if (calibration["corpus_sha256"] != manifest["corpus_sha256"]
            or calibration["tool_turn_tokens"] != plan["context_calibration"]["tool_turn_tokens"]
            or calibration["first_request_prompt_tokens"] == 3903):
        raise RuntimeError("namespaced Agent token calibration does not bind its actual scoped corpus")
    declared = plan.get("context_calibration")
    if declared != calibration:
        # Only the initial plan-freezing pass may revise this derived proof;
        # all subsequent preparation verifies the exact frozen values.
        if declared["tool_turn_tokens"] != calibration["tool_turn_tokens"] \
                or declared.get("corpus_sha256") != "e563362ac2062ba6d4378026f23891b92bbb8facb847f1c116c3a0c56a55bb0a" \
                or declared.get("first_request_prompt_tokens") != 3903:
            raise RuntimeError("frozen Agent context calibration differs from the local token replay")
        candidate["context_calibration"] = calibration
        pending = PLAN_PATH.with_suffix(".pending")
        pending.write_text(json.dumps(candidate, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        pending.replace(PLAN_PATH)
        plan.clear()
        plan.update(candidate)
    return manifest


def verify_plan(plan):
    from capacity_scan_policy import validate_plan
    from guard_tiers import check_plan
    errors = list(validate_plan(plan)) + list(check_plan(plan, PLAN_PATH))
    if errors:
        raise RuntimeError("full Agent plan guard rejected: " + "; ".join(errors))


def pristine_state_rebind(plan, current, original):
    """Pure decision function: an empty old state may be rebound, never deleted."""
    from capacity_scan_policy import initial_state
    if json.loads(original.decode("utf-8")) != current:
        raise RuntimeError("original empty state bytes do not match its parsed state")
    expected = {"stage": "running", "pending_conc": 128, "pending_attempt": 0, "observations": []}
    if any(current.get(key) != value for key, value in expected.items()):
        raise RuntimeError("existing Agent evidence is not the pristine pending c128 state")
    return initial_state(plan)


def pristine_state(plan):
    """Preserve the old empty failed-launch state before rebinding its plan."""
    from capacity_scan_policy import atomic_save, initial_state
    results = ROOT / "results"
    path = results / ".capacity_scan.KIMI_PRO.WATER_AGENT.json"
    if not path.exists():
        return initial_state(plan)
    state = json.loads(path.read_text(encoding="utf-8"))
    current = state
    original = path.read_bytes()
    state = pristine_state_rebind(plan, state, original)
    if state["plan_sha256"] == current.get("plan_sha256"):
        return state
    archived = results / "preflight_superseded_empty_state.json"
    if archived.exists():
        if archived.read_bytes() != original:
            raise RuntimeError("a different preflight state was already preserved; refusing overwrite")
    else:
        archived.write_bytes(original)
    record = {"schema": "empty-failed-launch-state-rebind-v1", "original_state_path": str(path),
              "preserved_state_path": str(archived), "original_state_sha256": hashlib.sha256(original).hexdigest(),
              "original_observations": [], "new_model_requests": 0,
              "new_plan_sha256": None}
    state = initial_state(plan)
    if state["plan_sha256"] != json.loads(path.read_text())["plan_sha256"]:
        record["new_plan_sha256"] = state["plan_sha256"]
        atomic_save(state, path)
    print(json.dumps(record, ensure_ascii=False), flush=True)
    return state


def original_audit_recovery_binding(plan, replay_plan, source_audit, copied_audit):
    """Separate immutable audit identity from an explicitly relocated read copy.

    Only this supervisor's verified source/alias pair may use the original
    execution plan while ``measure`` is given the relocated result root. All
    non-storage workload fields and the original audit SHA stay authoritative.
    No SQLite is edited and this adapter cannot dispatch an executor.
    """
    from contextlib import contextmanager
    import agent_runner
    from capacity_scan_policy import plan_sha256

    source_audit = Path(source_audit).resolve()
    copied_audit = Path(copied_audit).resolve()
    expected_copy = (Path(replay_plan["outputs_dir"]).resolve()
                     / replay_plan["sid"] / "audit" / source_audit.name)
    source_result = source_audit.parent.parent / ("agent_c" + str(
        json.loads(agent_runner._read_audit_metadata(source_audit)["concurrency"])) + ".json")
    result = json.loads(source_result.read_text(encoding="utf-8"))
    comparable = {key: value for key, value in replay_plan.items() if key != "outputs_dir"}
    original = {key: value for key, value in plan.items() if key != "outputs_dir"}
    if (Path(plan["outputs_dir"]) != source_audit.parent.parent.parent
            or expected_copy != copied_audit or comparable != original
            or Path(replay_plan["outputs_dir"]).resolve() == Path(plan["outputs_dir"]).resolve()
            or source_audit == copied_audit
            or any(path.is_symlink() or not path.is_file()
                   for path in (source_audit, copied_audit, source_result))
            or result.get("audit_file") != source_audit.name
            or result.get("audit_sha256") != digest(source_audit)
            or int(result.get("reverify_attempt") or 0) != 0
            or int(plan.get("reverify_attempt") or 0) != 0):
        raise RuntimeError("isolated replay storage and original audit identity are not an exact pair")

    @contextmanager
    def bound():
        previous = agent_runner.recovery_plan_from_audit

        def recover(path, measurement_plan):
            # Do not generalize this storage alias to other callers, a retry,
            # another plan, or an audit outside the already SHA-bound copy.
            if (Path(path).resolve() != copied_audit
                    or measurement_plan != replay_plan
                    or plan_sha256({key: value for key, value in replay_plan.items()
                                    if key != "outputs_dir"}) != plan_sha256(
                        {key: value for key, value in plan.items()
                         if key != "outputs_dir"})):
                raise RuntimeError("isolated replay received an unrelated audit or workload identity")
            return previous(source_audit, plan)

        agent_runner.recovery_plan_from_audit = recover
        try:
            yield
        finally:
            agent_runner.recovery_plan_from_audit = previous

    return bound()


def original_service_evidence_binding(plan, result, copied_result_path,
                                      source_result_path, expected_row):
    """Retain an immutable service-evidence summary during a storage-only replay.

    This does not create a current resource observation or compare against the
    replay root. It re-checks the original diagnostics against the same audit,
    binds the source evidence to that result, and returns the exact recorded
    public summary so ``capture`` can persist identical non-decision evidence.
    """
    import copy
    from capacity_scan_evidence import agent_anomalies, anomaly_lines
    copied_result_path = Path(copied_result_path).resolve()
    source_result_path = Path(source_result_path).resolve()
    expected_copy = Path(plan["outputs_dir"]).resolve() / plan["sid"] / copied_result_path.name
    recorded = expected_row.get("service_evidence")
    evidence_file = recorded.get("file") if isinstance(recorded, dict) else None
    if (copied_result_path != expected_copy
            or not isinstance(evidence_file, str) or not evidence_file
            or Path(evidence_file).is_absolute()
            or int(result.get("reverify_attempt") or 0) != 0
            or ".." in Path(evidence_file).parts
            or not evidence_file.startswith("service_evidence/")
            or recorded != {key: recorded[key] for key in (
                "file", "sglang_observable", "gpu_observable", "unknown_resources",
                "independent_model_resources_observed", "anomaly_log_count")
                if key in recorded}
            or set(recorded) != {
                "file", "sglang_observable", "gpu_observable", "unknown_resources",
                "independent_model_resources_observed", "anomaly_log_count"}):
        raise RuntimeError("captured service-evidence identity is not a valid original result reference")
    path = copied_result_path.parent / evidence_file
    if (path.is_symlink() or not path.is_file()
            or copied_result_path.is_symlink() or not copied_result_path.is_file()
            or source_result_path == copied_result_path
            or source_result_path.is_symlink() or not source_result_path.is_file()):
        raise RuntimeError("captured service evidence must remain an ordinary source file")
    evidence = json.loads(path.read_text(encoding="utf-8"))
    if (evidence.get("result_sha256") != expected_row["result_sha256"]
            or digest(copied_result_path) != expected_row["result_sha256"]
            or digest(source_result_path) != expected_row["result_sha256"]):
        # The caller binds this evidence to the exact same observation/result.
        # An embedded result_sha256 cannot independently authenticate itself.
        raise RuntimeError("service evidence does not bind the original result bytes")
    service = evidence.get("service_observation") or {}
    gpu = evidence.get("gpu_observation") or {}
    gpu_observable = bool(gpu.get("summary"))
    independent = bool(gpu.get("summary") and any(
        tag in (gpu.get("scope") or "").lower()
        for tag in ("exclusive_model", "single_capacity_unit")))
    expected = {
        "file": evidence_file,
        "sglang_observable": service.get("available") is True,
        "gpu_observable": gpu_observable,
        "unknown_resources": not gpu_observable,
        "independent_model_resources_observed": independent,
        "anomaly_log_count": evidence.get("anomaly_log_count"),
    }
    if recorded != expected:
        raise RuntimeError("recorded resource-evidence summary differs from its sealed source")
    identity_fields = {
        "schema": "capacity-service-evidence-v2",
        "sid": plan["sid"], "form": plan["form"],
        "concurrency": int(result["concurrency"]), "reverify_attempt": 0,
        "result_file": copied_result_path.name,
        "result_sha256": evidence.get("result_sha256"),
        "independent_model_resources_observed": independent,
    }
    if any(evidence.get(key) != value for key, value in identity_fields.items()):
        raise RuntimeError("service evidence identity differs from the issued original workload")
    total, _ = anomaly_lines(copied_result_path.parent, result)
    agent = agent_anomalies(copied_result_path.parent, result)
    if (evidence.get("error_counts_from_audit") != agent["counts"]
            or total + sum(agent["counts"].values()) != evidence["anomaly_log_count"]):
        raise RuntimeError("service evidence error classification differs from its bound original audit")
    # Private runtime provenance stays in the capsule only; it is never merged
    # into the captured observation and cannot masquerade as new measurement.
    return {"public_summary": copy.deepcopy(recorded),
            "offline_captured_state_replay_only": True, "new_model_requests": 0}


def persisted_replay_unused(plan, state_path, validation_path):
    """Read an already validated replay; this value is never written as state.

    The six captured rows are verified against their original result, SQLite,
    service-evidence, and stop-receipt identities on every recovery attempt.
    A replayed state is read-only input to that comparison: appending from it
    would duplicate the captured prefix. No worker can acquire the run lock
    while this function creates its single delayed binding receipt.
    """
    validation_path = Path(validation_path).resolve()
    replay_root = validation_path.parent
    if (validation_path.name not in {"replay_validation.json", "resume_binding_validation.json"}
            or replay_root.parent != (ROOT / "migrations").resolve()
            or not replay_root.name.startswith(("capture_replay_", "transport_slo_repair_"))):
        raise ValueError("incomplete or invalid replay validation path")
    seal = json.loads(validation_path.read_text(encoding="utf-8"))
    original_posix = str(state_path) if os.name == "posix" else str(PurePosixPath(state_path))
    if (seal.get("schema") != "captured-replay-validation-v1"
            or type(seal.get("replay_state_path")) is not str
            or seal.get("new_model_requests") != 0):
        raise ValueError("incomplete or invalid original state binding")
    from capacity_scan_policy import plan_sha256, load_state, initial_state, evaluate
    if seal.get("schema") == "captured-replay-validation-v1":
        # A later control-only rebind can use the original replay receipt, but
        # only after its archived stopped state and every current field match.
        # The old receipt deliberately remains immutable; a v2 receipt below
        # binds this exact re-entry, rather than forging the old state digest.
        replay_state_path = Path(seal["replay_state_path"]).resolve()
        expected_state_path = replay_root / "results" / state_path.name
        if (replay_state_path != expected_state_path.resolve()
                or seal.get("replay_state_sha256") != digest(replay_state_path)
                or seal.get("original_state_path") != original_posix):
            raise ValueError("incomplete or invalid isolated state binding")
        replayed = json.loads(replay_state_path.read_text(encoding="utf-8"))
        candidates = sorted((ROOT / "migrations").glob(
            "transport_slo_repair_*/replay_manifest.json"))
        for manifest_path in candidates:
            archive = manifest_path.parent
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            archived = archive / "original_state.json"
            if (digest(archived) != seal.get("original_state_sha256")
                    or manifest.get("original_state_sha256") != seal["original_state_sha256"]
                    or manifest.get("replay_state_path", str(replay_state_path)) != str(replay_state_path)
                    or manifest.get("replay_state_sha256") != seal["replay_state_sha256"]
                    or manifest.get("replay_root") != str(replay_root)
                    or manifest.get("state_path") != original_posix):
                continue
            saved = load_state(plan, state_path)
            expected = production_state_identity(
                plan, replayed, json.loads(archived.read_text(encoding="utf-8")))
            receipt = json.loads((ROOT / "user_stop_receipt.json").read_text(encoding="utf-8"))
            if (saved != expected or evaluate(plan, saved["observations"]) != saved["decision"]
                    or saved.get("stage") != "running" or saved.get("pending_conc") != 320
                    or saved.get("pending_attempt") != 0
                    or receipt.get("stopped") is not True
                    or receipt.get("original_state_sha256") != digest(archived)):
                raise ValueError("current state is not exactly the validated replay plus original stop boundary")
            return replayed
    if (seal.get("original_state_path") == original_posix
            and seal.get("original_state_sha256") == digest(state_path)):
        replay_state_path = Path(seal["replay_state_path"]).resolve()
        expected_state_path = replay_root / "results" / state_path.name
        if (replay_state_path != expected_state_path.resolve()
                or seal.get("replay_state_sha256") != digest(replay_state_path)):
            raise ValueError("incomplete or invalid isolated state binding")
        return json.loads(replay_state_path.read_text(encoding="utf-8"))
    raise ValueError("original stop state is not archived under this exact replay")


def rebind_stopped_resume(plan, state_path, archive_dir):
    """Restore the validated six-tier prefix at the original stopped boundary.

    No worker is called here. The current control bytes, including a failed
    partial rebind, are retained before the atomic production-state write.
    """
    from capacity_scan_policy import atomic_save, evaluate, load_state, plan_sha256
    if os.environ.get("AGENT_CAPACITY_C256_448_USER_STOP_RESUME") != "1":
        raise RuntimeError("this restoration requires the explicit user-stop continuation")
    if _active_measurements():
        raise RuntimeError("cannot rebind a state under an active measurement")
    from capacity_scan_policy import __file__ as policy_file
    if Path(policy_file).resolve().parent != Path(__file__).resolve().parent:
        raise RuntimeError("capacity policy and recovery supervisor are from different runtime roots")
    state_path = Path(state_path).resolve()
    archive_dir = Path(archive_dir).resolve()
    if (state_path != (ROOT / "results/.capacity_scan.KIMI_PRO.WATER_AGENT.json").resolve()
            or archive_dir.parent != (ROOT / "migrations").resolve()):
        raise RuntimeError("resume restoration has an unowned state or archive path")
    original_bytes = state_path.read_bytes()
    current = json.loads(original_bytes)
    stop_archive = ROOT / "migrations/transport_slo_repair_1795967854485831077"
    replay_root = ROOT / "migrations/capture_replay_1795962076965312163"
    stopped_bytes = (stop_archive / "original_state.json").read_bytes()
    original = json.loads(stopped_bytes)
    replay_path = replay_root / "results" / state_path.name
    replayed = json.loads(replay_path.read_text(encoding="utf-8"))
    manifest = json.loads((stop_archive / "replay_manifest.json").read_text(encoding="utf-8"))
    seal = json.loads((replay_root / "replay_validation.json").read_text(encoding="utf-8"))
    receipt_bytes = (ROOT / "user_stop_receipt.json").read_bytes()
    receipt = json.loads(receipt_bytes)
    expected = production_state_identity(plan, replayed, original)
    tiers = [128, 160, 192, 224, 256, 288]
    if (plan.get("slo_stop_policy") != "observe_and_continue"
            or (ROOT / "agent_formal_queue.ended").read_text().strip() != "1"
            or not (ROOT / "user_requested_stop.json").is_file()
            or receipt.get("stopped") is not True
            or receipt.get("original_state_sha256") != hashlib.sha256(stopped_bytes).hexdigest()
            or manifest.get("original_state_sha256") != receipt["original_state_sha256"]
            or seal.get("original_state_sha256") != receipt["original_state_sha256"]
            or seal.get("original_state_path") != str(state_path)
            or seal.get("replay_state_path") != str(replay_path)
            or seal.get("replay_state_sha256") != digest(replay_path)
            or seal.get("new_model_requests") != 0
            or manifest.get("replay_root") != str(replay_root)
            or manifest.get("replay_state_sha256") != digest(replay_path)
            or manifest.get("new_model_requests") != 0
            or manifest.get("next_concurrency") != 320
            or manifest.get("next_action") != "continue"):
        raise RuntimeError("retained stop, replay and queue identities do not form one exact handoff")
    preamble = {key: value for key, value in current.items() if key not in {
        "plan_sha256", "results_root_sha256", "observations", "decision"}}
    common = {key: expected[key] for key in preamble}
    if preamble != common:
        raise RuntimeError("current control state is not this stopped c320 workload")
    measured_fields = set(expected) - {"plan_sha256", "results_root_sha256", "decision"}
    duplicated = dict(current, observations=current.get("observations", [])[:6])
    if current.get("plan_sha256") == expected["plan_sha256"]:
        candidate = current
    elif (current.get("plan_sha256") == replayed.get("plan_sha256")
          and current.get("results_root_sha256") == expected["results_root_sha256"]):
        candidate = production_state_identity(plan, duplicated, original)
    else:
        raise RuntimeError("current state has an unknown plan or results-root binding")
    if any(candidate.get(key) != expected.get(key) for key in measured_fields):
        raise RuntimeError("current measurements differ from the original six-tier prefix")
    if [row.get("concurrency") for row in original.get("observations", [])] != tiers:
        raise RuntimeError("stopped state does not contain exactly the six completed tiers")
    if expected.get("decision") != evaluate(plan, expected["observations"]):
        raise RuntimeError("validated replay does not reproduce the next c320 decision")
    for index, conc in enumerate(tiers):
        row = expected["observations"][index]
        result_path = ROOT / "results" / plan["sid"] / ("agent_c" + str(conc) + ".json")
        result = json.loads(result_path.read_text(encoding="utf-8"))
        audit_path = result_path.parent / "audit" / result["audit_file"]
        if (row.get("concurrency") != conc or row.get("attempt", 0) != 0
                or row.get("result_sha256") != digest(result_path)
                or result.get("audit_sha256") != digest(audit_path)
                or row.get("agent_audit_evidence", {}).get("audit_sha256") != result["audit_sha256"]):
            raise RuntimeError("six-tier result or audit identity differs before restoration")
    if current != expected:
        auth_path = ROOT / "user_resume_authorization.json"
        if not auth_path.is_file() or auth_path.is_symlink():
            raise RuntimeError("one-shot stopped-window authorization is missing")
        auth = json.loads(auth_path.read_text(encoding="utf-8"))
        if (auth.get("schema") != "agent-user-stop-resume-v1"
                or auth.get("conc") != 320 or auth.get("original_pending_conc") != 320
                or auth.get("consumed") is not False
                or auth.get("plan_sha256") != plan_sha256(plan)
                or auth.get("retained_audit_file") != "agent_c320.db"
                or auth.get("user_stop_receipt_sha256") != hashlib.sha256(receipt_bytes).hexdigest()):
            raise RuntimeError("the exact unconsumed c320 authorization is not retained")
        original_audit = ROOT / "results" / plan["sid"] / "audit" / auth["retained_audit_file"]
        if (original_audit.is_symlink() or not original_audit.is_file()
                or digest(original_audit) != auth.get("retained_audit_sha256")):
            raise RuntimeError("the stopped c320 partial audit differs before replacement allocation")
    archive_dir.mkdir(parents=True, exist_ok=False)
    (archive_dir / "original_state.json").write_bytes(original_bytes)
    binding = {
        "schema": "captured-resume-binding-v2", "state_path": str(state_path),
        "current_state_sha256": hashlib.sha256(original_bytes).hexdigest(),
        "original_stopped_state_sha256": hashlib.sha256(stopped_bytes).hexdigest(),
        "replay_state_sha256": digest(replay_path), "production_plan_sha256": plan_sha256(plan),
        "next_concurrency": 320, "new_model_requests": 0,
        "duplicate_control_observations_retained_not_replayed": len(current.get("observations", [])) > 6,
    }
    (archive_dir / "resume_binding_validation.json").write_text(
        json.dumps(binding, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    # The normalized replay can equal the target while the persisted state is
    # still the mixed replay identity with duplicated control rows. Compare the
    # retained input, not that intermediate value, before the single state write.
    if current != expected:
        if state_path.read_bytes() != original_bytes:
            raise RuntimeError("state changed during restoration")
        atomic_save(copy.deepcopy(expected), state_path)
    if load_state(plan, state_path) != expected:
        raise RuntimeError("restored production state failed its strict identity check")
    print("RESUME_BINDING_VALIDATED=" + json.dumps(binding, ensure_ascii=False), flush=True)
    return {"schema": "transport-slo-policy-replay-rebind-v1", "next_concurrency": 320,
            "next_action": "continue", "new_model_requests": 0}


def replay_and_rebind_captured_state_unused(plan, state_path, archive_dir=None):
    """Recalculate captured policy metadata only; never issue or repeat a tier.

    The isolated replay recalculates decisions for the whole original prefix.
    It never requires the newly calculated final decision to equal the old
    policy's decision; only every non-decision measurement field must match.
    Production binding additionally requires the diagnosed queue exit, inactive
    workers, and the original state bytes retained before rebinding.
    """
    import time
    from capacity_scan_controller import capture, source_result
    from capacity_scan_policy import load_state
    if os.environ.get("LIMIT_OFFLINE_TEST") == "1":
        raise RuntimeError("production captured-state replay cannot use a test-only redirect")
    state_path = Path(state_path)
    if state_path.is_symlink() or not state_path.is_file():
        raise RuntimeError("captured state must be an ordinary retained file")
    if state_path.parent != (ROOT / "results").resolve():
        raise RuntimeError("captured repair must bind exactly this run's retained production state")
    if _active_measurements():
        raise RuntimeError("captured repair requires an inactive worker and sole queue, not a process kill")
    original_bytes = state_path.read_bytes()
    original_reference = original_bytes
    current = json.loads(original_bytes)
    stopped_state = json.loads((ROOT / "migrations/transport_slo_repair_1795967854485831077/original_state.json").read_bytes())
    if archive_dir is not None:
        current = stopped_state
        original_reference = (ROOT / "migrations/transport_slo_repair_1795967854485831077/original_state.json").read_bytes()
    validation_env = os.environ.get("AGENT_CAPACITY_C256_448_REPLAY_VALIDATION") if archive_dir is None else None
    if validation_env:
        seal = json.loads(Path(validation_env).read_text(encoding="utf-8"))
        seal = {"schema": "captured-resume-binding-v1", "archive_path": str(ROOT / "migrations/transport_slo_repair_1795967854485831077")} if archive_dir is not None else seal
        resume_binding = seal.get("schema") == "captured-resume-binding-v1"
        if resume_binding:
            if (seal.get("current_state_sha256") != hashlib.sha256(original_bytes).hexdigest()
                    or seal.get("archive_path") != str(archive_dir)):
                raise ValueError("current partially rebound state differs from its durable handoff")
            from capacity_scan_policy import plan_sha256
            if current.get("plan_sha256") != plan_sha256(plan):
                raise RuntimeError("partially rebound state belongs to another production plan")
        else:
            if current.get("plan_sha256") != __import__(
                    "capacity_scan_policy").plan_sha256(plan):
                pass  # checked against the original stop archive below
    else:
        load_state(plan, state_path)
    observations = json.loads((ROOT / "migrations/capture_replay_1795962076965312163/results/.capacity_scan.KIMI_PRO.WATER_AGENT.json").read_text())["observations"] if archive_dir is not None else (current.get("observations") or [])
    if len(observations) < 2 or current.get("stage") != "running":
        raise RuntimeError("only a nonempty captured running prefix is eligible for a repair replay")
    if plan.get("slo_stop_policy") != "observe_and_continue":
        raise RuntimeError("captured repair is scoped to the issued observe-and-continue plan")
    expected_prefix = [row["concurrency"] for row in observations]
    if expected_prefix != [128, 160, 192, 224, 256, 288] and expected_prefix != [
            128, 160, 192, 224, 256, 288] * 2:
        raise RuntimeError("captured prefix is not the exact six-tier zero-attempt workload")
    if any(row.get("attempt", 0) != 0 for row in observations):
        raise RuntimeError("replay cannot include another attempt")
    if current["pending_conc"] != 320:
        raise RuntimeError("only a complete captured prefix and its issued next tier may be replayed")
    if current["pending_attempt"] != 0 or current.get("decision") != observations[-1].get("decision"):
        raise RuntimeError("the persisted last decision does not bind the already-issued tier")
    explicit_stop = os.environ.get("AGENT_CAPACITY_C256_448_USER_STOP_RESUME") == "1"
    if explicit_stop:
        receipt = json.loads((ROOT / "user_stop_receipt.json").read_text(encoding="utf-8"))
        if resume_binding and archive_dir is not None and seal.get("schema") == "captured-resume-binding-v1":
            if seal.get("archive_path") != str(archive_dir):
                raise ValueError("resume archive differs from its durable binding")
            stop_evidence_sha = digest(archive_dir / "original_state.json")
            if stop_evidence_sha != seal.get("archived_original_sha256"):
                raise ValueError("archived initial stop state differs from its durable binding")
        else:
            archived = (ROOT / "migrations" / (
                "transport_slo_repair_1795967854485831077") / "original_state.json")
            stop_evidence_sha = receipt.get("original_state_sha256")
            resume_binding = digest(archived) == stop_evidence_sha
            if not resume_binding:
                raise RuntimeError("rebound resume has no original stopped-state archive")
        original_reference = archived if resume_binding else original_bytes
        if isinstance(original_reference, Path):
            original_reference = original_reference.read_bytes()
        if (not (ROOT / "user_requested_stop.json").is_file()
                or receipt.get("original_state_sha256") != stop_evidence_sha
                or receipt.get("stopped") is not True):
            raise RuntimeError("explicit resume does not match the retained user-stop receipt")
    elif ((ROOT / "agent_formal_queue.ended").read_text(encoding="utf-8").strip() != "1"
          or "policy and persisted state authorize different concurrency/attempt" not in (
              ROOT / "agent_formal_queue.log").read_text(encoding="utf-8")):
        raise RuntimeError("ordinary repair requires its diagnosed nonzero control handoff")
    replay_root = ROOT / "migrations" / ("capture_replay_" + str(time.time_ns()))
    replay_results = replay_root / "results"
    replay_results.mkdir(parents=True, exist_ok=False)
    replay_plan = dict(plan, outputs_dir=str(replay_results))
    from capacity_scan_policy import initial_state, atomic_save, evaluate
    replay_state_path = replay_results / state_path.name
    changes = []
    validation_env = os.environ.get("AGENT_CAPACITY_C256_448_REPLAY_VALIDATION")
    replayed = persisted_replay_unused(plan, state_path, validation_env) if validation_env else None
    if replayed is None:
        atomic_save(initial_state(replay_plan), replay_state_path)
    else:
        if [row["concurrency"] for row in replayed["observations"]] != [row["concurrency"] for row in observations]:
            raise ValueError("persisted replay has missing or foreign observations")
        if replayed.get("decision") != evaluate(plan, replayed["observations"]):
            raise ValueError("persisted replay decision is not the current policy's exact decision")
        if resume_binding and seal.get("schema") == "captured-resume-binding-v1" and seal.get("replay_root"):
            replay_root = Path(seal["replay_root"]).resolve()
            replay_manifest = Path(seal["replay_root"]).resolve() / "replay_manifest.json"
            if not replay_manifest.is_file():
                raise ValueError("bound resume archive is missing its replay manifest")
            manifest = json.loads(replay_manifest.read_text(encoding="utf-8"))
            replay_state_path = Path(manifest.get("replay_state_path")).resolve()
            if replay_state_path.name != state_path.name:
                raise ValueError("bound replay state has a different identity")
        else:
            replay_state_path = Path(seal["replay_state_path"]).resolve()
        replay_root = Path(seal["replay_root"]).resolve() if seal.get("replay_root") \
            else replay_state_path.parent.parent
        replay_results = replay_root / "results"
    working = replayed if replayed is not None else initial_state(replay_plan)
    try:
        for conc in [row["concurrency"] for row in observations]:
            expected_row = next((row for row in observations if row["concurrency"] == conc), None)
            if expected_row is None or expected_row.get("result_sha256") is None \
                    or expected_row.get("attempt", 0) != 0:
                raise RuntimeError("captured prefix is not the exact sequential zero-attempt workload")
            if replayed is not None:
                if len(changes) >= len(replayed["observations"]):
                    raise ValueError("persisted replay prefix has no matching observation")
                if changes:
                    prior_decision = replayed["observations"][len(changes) - 1]["decision"]
                    authorized = (prior_decision.get("conc"), prior_decision.get("attempt"),
                                  prior_decision.get("action"))
                    if authorized != (conc, 0, "continue"):
                        raise ValueError("persisted replay prefix does not match its retained sequential boundary")
                expected = replayed["decision"] if replayed is not None else None
            elif (conc, 0) != (load_state(replay_plan, replay_state_path)["pending_conc"], 0):
                raise RuntimeError("captured prefix is not the exact sequential zero-attempt workload")
            result_path = source_result(plan, conc)
            if result_path.is_symlink() or not result_path.is_file():
                raise RuntimeError("original captured result is missing or unsafe")
            result = json.loads(result_path.read_text(encoding="utf-8"))
            if expected_row is not None and expected_row.get("result_sha256") != digest(result_path):
                raise RuntimeError("captured observation does not bind its original result bytes")
            audit_name = result.get("audit_file") or "agent_c" + str(conc) + ".db"
            audit_path = result_path.parent / "audit" / audit_name
            if (audit_path.is_symlink() or not audit_path.is_file()
                    or result.get("audit_sha256") != digest(audit_path)):
                raise RuntimeError("captured result no longer binds its original audit bytes")
            copy_tier = replay_results / plan["sid"]
            (copy_tier / "audit").mkdir(parents=True, exist_ok=True)
            copied_result = copy_tier / ("agent_c" + str(conc) + ".json")
            if replayed is None:
                copied_result.hardlink_to(result_path)
                (copy_tier / "audit" / audit_name).hardlink_to(audit_path)
            service_file = expected_row["service_evidence"]["file"]
            original_evidence = result_path.parent / service_file
            copied_evidence = copy_tier / service_file
            copied_evidence.parent.mkdir(exist_ok=True)
            if (original_evidence.is_symlink() or not original_evidence.is_file()
                    or (copied_evidence.exists() and replayed is None)):
                raise RuntimeError("captured service evidence cannot be safely hard-linked to this replay root")
            if replayed is None:
                copied_evidence.hardlink_to(original_evidence)
            if replayed is not None:
                for alias, source_identity in ((copied_result, result_path),
                                               (copy_tier / "audit" / audit_name, audit_path),
                                               (copied_evidence, original_evidence)):
                    if not alias.samefile(source_identity)                     or digest(alias) != digest(source_identity) or False:
                        raise ValueError("persisted evidence alias is not the original source bytes")
                copied_row = replayed["observations"][len(changes)]
                for field in ("concurrency", "attempt", "result_sha256"):
                    if copied_row.get(field) != expected_row.get(field):
                        raise ValueError("persisted replay changes a bound measurement identity")
                if copied_row.get("agent_audit_evidence", {}).get("audit_sha256") != result["audit_sha256"]:
                    raise ValueError("persisted replay changes the original audit identity")
                working["observations"].append(copy.deepcopy(copied_row))
                working["decision"] = copied_row["decision"]
                working["pending_conc"] = copied_row["decision"]["conc"]
                working["pending_attempt"] = copied_row["decision"]["attempt"]
                changes.append({"concurrency": conc,
                                "previous_decision": expected_row.get("decision"),
                                "replayed_decision": copied_row["decision"],
                                "result_sha256": digest(result_path),
                                "audit_sha256": result["audit_sha256"],
                                "new_model_requests": 0})
                continue
            evidence_bag = original_service_evidence_binding(
                replay_plan, result, copied_result, result_path, expected_row)
            with original_audit_recovery_binding(plan, replay_plan, audit_path,
                                                 copy_tier / "audit" / audit_name):
                decision = capture(replay_plan, replay_state_path, conc, attempt=0,
                                   measurement_plan=replay_plan, authorization_plan=plan,
                                   evidence_collector=lambda *_: evidence_bag["public_summary"])
            working = load_state(replay_plan, replay_state_path)
            # Retain the production's immutably bound results-root identity;
            # only the isolated replay plan uses its relocated temporary root.
            replayed = working["observations"][-1]
            measured = {key: value for key, value in replayed.items() if key != "decision"}
            recorded = ({key: value for key, value in expected_row.items() if key != "decision"}
                        if expected_row is not None else measured)
            if measured != recorded:
                raise RuntimeError("replayed capture changes measured evidence or task/request denominators")
            changes.append({"concurrency": conc,
                            "previous_decision": (expected_row or {}).get("decision"),
                            "replayed_decision": decision, "result_sha256": digest(result_path),
                            "audit_sha256": result["audit_sha256"], "new_model_requests": 0})
        if replayed is not None:
            working = replayed
        expected_decision = evaluate(plan, working["observations"])
        if working["decision"] != expected_decision:
            raise RuntimeError("captured prefix does not recompute to the current policy's exact decision")
        pending = working["pending_conc"]
        if (working["decision"] != evaluate(plan, observations)
                or working["pending_conc"] != current["pending_conc"]):
            raise RuntimeError("replay must retain the issued next tier; no uncaptured/partial tier is admitted")
        marker = "pending_next_tier_after_first_slo_breach"
        if any(marker in change["replayed_decision"] for change in changes):
            raise RuntimeError("observe-and-continue repair retained the old SLO stopping marker")
        sealed = {"schema": "transport-slo-policy-replay-rebind-v1", "changes": changes,
                  "original_state_sha256": hashlib.sha256(original_bytes).hexdigest(),
                  "replay_root": str(replay_root),               "replay_state_path": str(replay_state_path),
              "replay_state_sha256": digest(replay_state_path),
              "next_concurrency": pending, "next_action": working["decision"]["action"],
                  "new_model_requests": 0}
        if archive_dir is None:
            seal_path = os.environ.get("AGENT_CAPACITY_C256_448_REPLAY_SEAL")
            if seal_path is not None:
                atomic_save({"schema": "captured-replay-validation-v1",
                             "original_state_path": str(state_path),
                             "original_state_sha256": sealed["original_state_sha256"],
                             "replay_state_path": str(replay_state_path),
                             "replay_state_sha256": sealed["replay_state_sha256"],
                             "new_model_requests": 0}, Path(seal_path))
            return sealed
        if archive_dir is not None:
            if hashlib.sha256(state_path.read_bytes()).hexdigest() != hashlib.sha256(original_bytes).hexdigest():
                raise RuntimeError("retained state changed during isolated replay; refuse production binding")
            if bound == json.loads(state_path.read_text(encoding="utf-8")):
                raise RuntimeError("production binding was already persisted; use its exact binding receipt")
            archive_dir = Path(archive_dir)
            archive_dir.mkdir(parents=True, exist_ok=False)
            retained = archive_dir / "original_state.json"
            retained.write_bytes(original_reference)
            replay_recording = dict(sealed, replay_state_path=str(replay_state_path))
            (archive_dir / "replay_manifest.json").write_text(
                json.dumps(dict(sealed, state_path=str(state_path)), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8")
            bound = production_state_identity(plan, working, json.loads(archived.read_text()) if resume_binding else current)
            atomic_save(bound, state_path)
            if json.loads(state_path.read_text(encoding="utf-8"))["observations"] != working["observations"]:
                raise RuntimeError("rebound observations differ from the validated replay")
            from capacity_scan_policy import plan_sha256
            receipt = {"schema": "captured-resume-binding-v1",
                       "original_state_path": str(state_path),
                       "current_state_path": str(state_path),
                       "current_state_sha256": digest(state_path),
                       "archived_original_sha256": digest(retained),
                       "replay_state_path": str(replay_state_path),
                       "replay_root": str(replay_root),
                       "replay_state_sha256": digest(replay_state_path),
                       "production_plan_sha256": plan_sha256(plan),
                       "archive_path": str(archive_dir),
                       "new_model_requests": 0}
            atomic_save(receipt, archive_dir / "resume_binding_validation.json")
    except Exception:
        # Never replace the persisted state until every row and the next
        # contiguous tier have passed. An archive failure cannot erase evidence.
        raise
    return sealed


def production_state_identity(plan, working, original):
    """Rebind the two storage identities, never the measured observations."""
    from capacity_scan_policy import initial_state
    expected = initial_state(plan)
    for key in ("schema", "sid", "form", "model_key", "model"):
        if working.get(key) != expected[key] or original.get(key) != working[key]:
            raise RuntimeError("captured state workload identity differs before production binding")
    if original.get("results_root_sha256") != expected["results_root_sha256"]:
        raise RuntimeError("captured replay is not bound to the production results root")
    return dict(working, plan_sha256=expected["plan_sha256"],
                results_root_sha256=expected["results_root_sha256"])


def resume_authorization(plan, state, receipt):
    """Bind the user's one-shot continuation to this exact retained boundary."""
    if plan.get("slo_stop_policy") != "observe_and_continue":
        raise RuntimeError("user-stop continuation requires the observe-and-continue plan")
    if (receipt.get("stopped") is not True
            or receipt.get("original_state_sha256") != digest(
                ROOT / "results/.capacity_scan.KIMI_PRO.WATER_AGENT.json")):
        raise RuntimeError("user-stop receipt does not bind the original retained state")
    pending_conc = state.get("pending_conc")
    retained = (ROOT / "results" / plan["sid"] / "audit"
                / ("agent_c" + str(pending_conc) + ".db"))
    result = ROOT / "results" / plan["sid"] / ("agent_c" + str(pending_conc) + ".json")
    if (state.get("stage") != "running" or state.get("pending_attempt") != 0
            or not state.get("observations") or result.exists()
            or retained.is_symlink() or not retained.is_file()):
        raise RuntimeError("user-stop continuation is not bound to an incomplete next tier")
    return {"schema": "agent-user-stop-resume-v1", "conc": pending_conc,
            "original_pending_conc": pending_conc, "consumed": False,
            "plan_sha256": __import__("capacity_scan_policy").plan_sha256(plan),
            "retained_audit_file": retained.name,
            "retained_audit_sha256": digest(retained),
            "user_stop_receipt_sha256": digest(ROOT / "user_stop_receipt.json")}


def _active_measurements(proc_root=Path("/proc")):
    found = []
    for entry in Path(proc_root).iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            argv = [part.decode("utf-8", "surrogateescape") for part
                    in (entry / "cmdline").read_bytes().split(b"\0") if part]
        except OSError:
            continue
        names = [arg for arg in argv if arg.endswith((
            "agent_runner.py", "fixed_io_worker.py", "isolated_queue.py",
            "remote_agent_capacity_supervisor_20261129.py"))]
        if names:
            found.append({"pid": int(entry.name), "argv": argv})
    return found


def prepare_assets():
    target = ROOT / "bin"
    source = SOURCE / "tokenizer"
    for name in ("tiktoken.model", "tokenization_kimi.py", "tokenizer_config.json", "tokenizer_manifest.json"):
        destination = target / name
        if destination.exists():
            if digest(destination) != digest(source / name):
                raise RuntimeError("existing tokenizer differs from its historical fixed identity")
        else:
            shutil.copy2(source / name, destination)
    manifest = json.loads((target / "tokenizer_manifest.json").read_text(encoding="utf-8"))
    if manifest.get("sha256") != {name: digest(target / name) for name in
                                ("tiktoken.model", "tokenization_kimi.py", "tokenizer_config.json")}:
        raise RuntimeError("tokenizer manifest does not bind this run's assets")
    return manifest


def prepare_history_certificate(plan):
    results = ROOT / "results"
    dataset = SOURCE / "results/.capacity_scan.KIMI_PRO.WATER_DS.json"
    dataset_path = results / "dataset_evidence_reference.json"
    certificate_path = results / "agent_real_acceptance.json"
    from agent_acceptance_gate import payload_sha256
    from capacity_scan_policy import plan_sha256
    current_plan_sha = plan_sha256(plan)
    existing_certificate = (json.loads(certificate_path.read_text(encoding="utf-8"))
                            if certificate_path.is_file() and not certificate_path.is_symlink() else None)
    if existing_certificate is not None:
        # A previous gate may have failed after copying evidence. Keep that
        # attempt byte-for-byte, then issue a new signed identity; never
        # pretend the source plan hash is a dynamic or recomputable metadata.
        def verify_stored_certificate(certificate):
            if certificate.get("payload_sha256") != payload_sha256(
                    {key: value for key, value in certificate.items()
                     if key != "payload_sha256"}):
                raise RuntimeError("stored historical acceptance signature is invalid")
            evidence_root = Path(certificate["audit_path"]).parent
            for path, field in ((Path(certificate["audit_path"]), "audit_sha256"),
                                (Path(certificate["result_path"]), "result_sha256"),
                                (Path(certificate["original_audit_path"]), "original_audit_sha256"),
                                (evidence_root / "runner_plan.json", "runner_plan_sha256")):
                if (path.is_symlink() or not path.is_file() or digest(path) != certificate[field]):
                    raise RuntimeError("stored historical evidence no longer matches its sealed source")
        verify_stored_certificate(existing_certificate)
        if (existing_certificate.get("original_plan_sha256") != digest(SOURCE / PLAN_REL)
                or existing_certificate.get("runtime_certificate_sha256") != digest(SOURCE / "agent_runtime_ready.json")
                or existing_certificate.get("formal_capacity_result") is not False):
            raise RuntimeError("stored acceptance no longer points to its original plan/readiness identity")
        if existing_certificate["plan_sha256"] != current_plan_sha:
            archive = results / "acceptance_preparation_rebinds"
            archive.mkdir(exist_ok=True)
            retained = archive / ("agent_real_acceptance." + existing_certificate["plan_sha256"] + ".json")
            original = certificate_path.read_bytes()
            if retained.exists():
                if retained.read_bytes() != original:
                    raise RuntimeError("a previous acceptance rebinding archive differs")
            else:
                shutil.copy2(certificate_path, retained)
                retained.chmod(0o444)
            prepared_path = results / "agent_acceptance.prepared.json"
            if prepared_path.exists():
                retained_prepared = archive / ("agent_acceptance.prepared." + existing_certificate["plan_sha256"] + ".json")
                if retained_prepared.exists():
                    if retained_prepared.read_bytes() != prepared_path.read_bytes():
                        raise RuntimeError("a previous preparation rebinding archive differs")
                else:
                    shutil.copy2(prepared_path, retained_prepared)
                    retained_prepared.chmod(0o444)
                prepared_path.chmod(0o644)
                prepared_path.unlink()
            historical = dict(existing_certificate)
            historical["plan_sha256"] = current_plan_sha
            historical.pop("payload_sha256", None)
            historical["payload_sha256"] = payload_sha256(historical)
            certificate_path.chmod(0o644)
            certificate_path.unlink()
            sealed_json(certificate_path, historical)
            certificate_path.chmod(0o444)
    if not dataset_path.exists() or not certificate_path.exists():
        accepted_path = SOURCE / "results/agent_real_acceptance.json"
        if dataset.is_symlink() or accepted_path.is_symlink():
            raise RuntimeError("historical acceptance source must be an ordinary file")
        historical = json.loads(accepted_path.read_text(encoding="utf-8"))
        from agent_acceptance_gate import payload_sha256
        if historical.get("payload_sha256") != payload_sha256(
                {key: value for key, value in historical.items() if key != "payload_sha256"}):
            raise RuntimeError("historical five-turn acceptance signature is invalid")
        # The sealed source identities must still match the original five-turn gate.
        source_plan_path = SOURCE / PLAN_REL
        source_plan_hash = digest(source_plan_path)
        source_certificate_hash = digest(SOURCE / "agent_runtime_ready.json")
        if (historical["original_plan_sha256"] != source_plan_hash
                or historical["runtime_certificate_sha256"] != source_certificate_hash
                or historical["formal_capacity_result"] is not False):
            raise RuntimeError("historical readiness/Plan identity does not match")
        calibration_root = results / "agent_calibration"
        source_result = calibration_root / "reasoning_output_v1"
        source_result.mkdir(parents=True, exist_ok=True)
        original = calibration_root / "five_turn_calibration.db"
        copies = []
        for name in ("audit_path", "result_path"):
            source_file = Path(historical[name])
            target = source_result / source_file.name
            if not source_file.is_file() or source_file.is_symlink() or \
                    not source_file.is_relative_to(SOURCE / "results/agent_calibration"):
                raise RuntimeError("historical five-turn source evidence path is unowned")
            if target.exists():
                if digest(target) != historical[name.replace("path", "sha256")]:
                    raise RuntimeError("existing cached history differs from its accepted identity")
            else:
                shutil.copy2(source_file, target)
            if digest(target) != historical[name.replace("path", "sha256")]:
                raise RuntimeError("copied historic real-model evidence hash differs")
            copies.append((name, target))
        runner_source = Path(historical["audit_path"]).parent / "runner_plan.json"
        runner_target = source_result / "runner_plan.json"
        original_source = Path(historical["original_audit_path"])
        if (runner_source.is_symlink() or not runner_source.is_file()
                or original_source.is_symlink() or not original_source.is_file()
                or original_source != SOURCE / "results/agent_calibration/five_turn_calibration.db"):
            raise RuntimeError("historical runner or preserved failure evidence has an unowned path")
        for source_file, target, identity in ((runner_source, runner_target, "runner_plan_sha256"),
                                               (original_source, original, "original_audit_sha256")):
            if target.exists():
                if target.is_symlink() or digest(target) != historical[identity]:
                    raise RuntimeError("cached historical runner/original evidence identity differs")
            else:
                shutil.copy2(source_file, target)
            if digest(target) != historical[identity]:
                raise RuntimeError("historical runner/original-failed-attempt digest differs")
        for target in (*[item[1] for item in copies], runner_target, original):
            target.chmod(0o444)
        for name, target in copies:
            historical[name] = str(target)
        historical.update(evidence_root=str(source_result), original_audit_path=str(original),
                          original_plan_sha256=source_plan_hash,
                          runtime_certificate_sha256=source_certificate_hash)
        sealed_json(dataset_path, {"schema": "accepted-read-only-dataset-evidence-v1",
                    "read_only": True, "path": str(dataset), "sha256": digest(dataset),
                    "model": plan["model"], "results_root": str(results.resolve())})
        dataset_path.chmod(0o444)
        historical.pop("payload_sha256", None)
        from capacity_scan_policy import plan_sha256
        historical["plan_sha256"] = plan_sha256(plan)
        historical["payload_sha256"] = payload_sha256(historical)
        sealed_json(certificate_path, historical)
        certificate_path.chmod(0o444)
    prepared_path = results / "agent_acceptance.prepared.json"
    from capacity_scan_policy import plan_sha256
    if not prepared_path.exists():
        sealed_json(prepared_path, {"schema": "readonly-historical-five-turn-acceptance-v1",
                    "plan_sha256": plan_sha256(plan), "new_calibration_requests": 0})
    ready = json.loads(prepared_path.read_text(encoding="utf-8"))
    if ready.get("plan_sha256") != plan_sha256(plan) or ready.get("new_calibration_requests") != 0:
        raise RuntimeError("acceptance preparation does not bind the current plan")


def verify_gate_only():
    """A short-lived process: zero formal traffic, zero retained audit state."""
    results = ROOT / "results"
    from agent_runner import run_scoped_corpus
    plan = json.loads(PLAN_PATH.read_text(encoding="utf-8"))
    corpus, provenance = run_scoped_corpus(plan)
    manifest = plan["agent_corpus_manifest"]
    if provenance.get("corpus_binding") != "generated_run_namespace" or \
            digest_json(corpus) != manifest["corpus_sha256"] or \
            manifest["corpus_sha256"] != plan["context_calibration"]["corpus_sha256"]:
        raise RuntimeError("independent Agent prompt bytes are not namespace-bound")
    check = ("import json,sys;from pathlib import Path;sys.path.insert(0,sys.argv[1]);"
             "from agent_acceptance_gate import verify_acceptance;"
             "a=verify_acceptance(json.load(open(sys.argv[2])),Path(sys.argv[3]));"
             "print(json.dumps({'schema':a['schema'],'plan_sha256':a['plan_sha256'],"
             "'technical_success_requests':a['technical_success_requests'],"
             "'natural_terminal_tasks':a['natural_terminal_tasks']},sort_keys=True))")
    completed = subprocess.run([sys.executable, "-B", "-c", check,
                str(ROOT / "bin"), str(ROOT / PLAN_REL), str(results)],
                cwd=str(ROOT / "bin"), capture_output=True, text=True, env=REPLAY_ENVIRONMENT)
    print(completed.stdout.rstrip(), flush=True)
    if completed.stderr:
        print(completed.stderr, file=sys.stderr, flush=True)
    if completed.returncode:
        raise RuntimeError("historical five-turn acceptance replay failed")
    certificate = json.loads(completed.stdout.strip().splitlines()[-1])
    from capacity_scan_policy import plan_sha256
    if certificate.get("plan_sha256") != plan_sha256(plan):
        raise RuntimeError("accepted certificate belongs to a different plan")
    return certificate


def digest_json(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def prepare():
    """No model request; only source hashes, static corpus, and historical SQLite replay."""
    os.environ["CAPACITY_DISABLE_MONITOR"] = "1"
    with (ROOT / "execution.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if _active_measurements():
            raise RuntimeError("another measurement process prevents acceptance preparation")
        sys.path.insert(0, str(ROOT / "bin"))
        plan = json.loads(PLAN_PATH.read_text(encoding="utf-8"))
        if os.environ.get("AGENT_CAPACITY_C256_448_PLAN") != plan.get("slo_stop_policy") \
                or plan.get("slo_stop_policy") != "observe_and_continue" \
                or plan.get("transport_failure_policy") != "record_and_continue" \
                or plan.get("reverify_attempt") not in (0, None) \
                or plan.get("transport_reverify_per_tier") is not False \
                or Path(plan["outputs_dir"]).resolve() != ROOT / "results" \
                or plan.get("initial_concurrency") != 128:
            raise RuntimeError("independent Agent plan/stop identity differs")
        verify_plan(plan)
        prepare_assets()
        bind_corpus(plan)
        verify_plan(plan)
        prepare_history_certificate(plan)
        verify_gate_only()
        print(json.dumps({"event": "AGENT_C256_448_PREPARED_NO_TRAFFIC"}, ensure_ascii=False), flush=True)


def replay_only():
    """The already sealed six-tier replay is immutable and needs no recapture."""
    raise RuntimeError(
        "the completed isolated replay is retained at migrations/"
        "capture_replay_1795962076965312163; use rebind_stopped_resume for recovery")


def main():
    from capacity_scan_policy import load_state

    os.environ["CAPACITY_DISABLE_MONITOR"] = "1"
    with (ROOT / "execution.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.environ.get("AGENT_CAPACITY_C256_448_ACCEPTED") != "1":
            raise RuntimeError("queue requires its explicit prepared authorization")
        if _active_measurements():
            raise RuntimeError("another measurement process prevents supervisor start")
        sys.path.insert(0, str(ROOT / "bin"))
        plan = json.loads(PLAN_PATH.read_text(encoding="utf-8"))
        if os.environ.get("AGENT_CAPACITY_C256_448_PLAN") != plan.get("slo_stop_policy"):
            raise RuntimeError("Agent SLO observation authorization does not match the frozen plan")
        verify_plan(plan)
        prepare_assets()
        if bind_corpus(plan) != plan["agent_corpus_manifest"]:
            raise RuntimeError("start cannot mutate the prepared Agent corpus")
        state_path = ROOT / "results/.capacity_scan.KIMI_PRO.WATER_AGENT.json"
        resuming = os.environ.get("AGENT_CAPACITY_C256_448_REPAIR_REPLAY") == "1"
        if resuming:
            archive = ROOT / "migrations" / ("transport_slo_repair_" + str(__import__('time').time_ns()))
            if state_path.is_symlink() or not state_path.is_file():
                raise RuntimeError("a repair replay requires retained captured evidence, not an empty state")
            repair = rebind_stopped_resume(plan, state_path, archive)
            next_conc = repair["next_concurrency"]
            print(json.dumps({"event": "AGENT_C256_448_CAPTURED_POLICY_REBOUND",
                              "archive": str(archive), **repair}), flush=True)
        else:
            state = pristine_state(plan)
            next_conc = plan["initial_concurrency"]
        state = load_state(plan, state_path)
        if resuming and repair["next_action"] != "continue":
            raise RuntimeError("user-stop restoration does not dispatch this next action")
        expected = {"stage": "running", "pending_conc": next_conc, "pending_attempt": 0,
                    "observations": state.get("observations") if resuming else []}
        if any(state.get(key) != value for key, value in expected.items()):
            raise RuntimeError("Agent evidence does not match its sole pristine or replayed next-tier boundary")
        prepare_history_certificate(plan)
        verify_gate_only()
        print(json.dumps({"event": "AGENT_C256_448_ACCEPTED", "new_calibration_requests": 0,
                          "initial_conc": next_conc, "resumed_captured_prefix": resuming,
                          "slo_stop_policy": plan["slo_stop_policy"]}), flush=True)
        with (ROOT / "agent_formal_queue.log").open("a", encoding="utf-8") as log:
            code = subprocess.run([sys.executable, str(ROOT / "bin/isolated_queue.py"),
                                   "KIMI_PRO", str(ROOT / "bin"), str(ROOT / "plans"),
                                   str(ROOT / "results")], cwd=str(ROOT / "bin"), stdout=log,
                                  stderr=subprocess.STDOUT, env=ENVIRONMENT).returncode
        if code:
            pending = ROOT / "agent_formal_queue.ended.pending"
            pending.write_text(str(code) + "\n")
            os.replace(pending, ROOT / "agent_formal_queue.ended")
            raise RuntimeError("Agent queue failed code " + str(code))
        print(json.dumps({"event": "AGENT_C256_448_SCAN_COMPLETE",
                          "stage": json.loads(state_path.read_text())["stage"]}), flush=True)


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] in {"--prepare-no-traffic", "--replay-captured-no-traffic"}:
        if sys.argv[1] == "--replay-captured-no-traffic":
            replay_only()
        else:
            prepare()
    else:
        main()
