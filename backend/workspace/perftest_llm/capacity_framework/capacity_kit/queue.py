"""One reentrant process owns measurement, policy, evidence and reports."""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import time
from pathlib import Path

from .contracts import (atomic_json, load_plan, load_state, sha_file,
                        gated_decision, initial_state)
from .evidence import Audit, aggregate, integrity
from .report import generate_reports
from .runners import HTTPStreamClient, UserStopRequested, EvidenceHoldRequired, run_tier
import threading

HEARTBEAT_LOCK = threading.Lock()
TERMINAL_PHASES = {"completed_boundary", "completed_plateau", "completed_slo_followup", "user_stopped"}


def utc():
    return dt.datetime.now(dt.timezone.utc).isoformat()


@contextlib.contextmanager
def exclusive_lock(path):
    """A held OS lock, never a stale marker or a time-based process guess."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with Path(path).open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise RuntimeError("another queue owns this exact run; no second dispatch") from exc
        else:
            import fcntl
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise RuntimeError("another queue owns this exact run; no second dispatch") from exc
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()).encode())
        handle.flush()
        try:
            yield
        finally:
            if os.name != "nt":
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def event(root, status, **details):
    entry = {"utc": utc(), "pid": os.getpid(), "status": status, **details}
    path = Path(root) / "events.jsonl"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    return entry


def heartbeat(root, state_path, payload):
    # Sampling and owner-finalization share the same short file-write boundary.
    with HEARTBEAT_LOCK:
        atomic_json(Path(root) / "heartbeat.json", payload)
        atomic_json(Path(root) / "logs" / "last_event.json", payload)


def tier_heartbeat(plan, audit_path, conc, attempt, state_path, done):
    """Read-only sampling never pauses, promotes or retries a tier."""
    import sqlite3
    from .evidence import read_only
    while not done.wait(.2):
        try:
            connection = read_only(audit_path)
            try:
                counts = connection.execute(
                    "SELECT (SELECT Count(*) FROM requests), (SELECT Count(*) FROM tasks)"
                ).fetchone()
            finally:
                connection.close()
            heartbeat(Path(plan["results_root"]), state_path, {
                "utc": utc(), "phase": "measuring", "concurrency": conc, "attempt": attempt,
                "pid": os.getpid(), "load_issued": True, "request_rows": counts[0],
                "task_rows": counts[1], "plan_sha256": plan["plan_sha256"]})
        except (OSError, ValueError, sqlite3.Error) as exc:
            event(plan["results_root"], "HEARTBEAT_SAMPLING_ERROR", error=type(exc).__name__)


def calibration_gate(plan):
    if plan["runtime"]["mode"] == "simulated":
        return
    calibration_path = Path(plan["results_root"]) / "calibration.json"
    if not calibration_path.is_file():
        raise RuntimeError("prepare production calibration before the first issuance")
    calibration = json.loads(calibration_path.read_text(encoding="utf-8"))
    required = {"schema": "load-calibration/v1", "plan_sha256": plan["plan_sha256"],
                "model_id": plan["model_id"], "source": plan["runtime"]["source"],
                "status": "verified", "requests": []}
    for key, expected in required.items():
        if key != "requests" and calibration.get(key) != expected:
            raise RuntimeError(f"calibration identity mismatch: {key}")
    requests = calibration.get("requests")
    if not isinstance(requests, list) or not requests:
        raise RuntimeError("calibration requires independently collected server usage evidence")
    for row in requests:
        if (row.get("model_id") != plan["model_id"] or row.get("terminal_observed") is not True
                or not isinstance(row.get("input_tokens"), int) or row["input_tokens"] < 0
                or not isinstance(row.get("output_tokens"), int) or row["output_tokens"] <= 0
                or not isinstance(row.get("request_sha256"), str)
                or not isinstance(row.get("raw_response_sha256"), str)):
            raise RuntimeError("calibration request evidence is incomplete")
    if plan["form"] == "dataset":
        for row in requests:
            if (row["input_tokens"] != plan["workload"]["input_tokens"]
                    or row["output_tokens"] != plan["workload"]["output_tokens"]):
                raise RuntimeError("fixed IO needs target-model server usage calibration")
    evidence_path = Path(plan["results_root"]) / "calibration_evidence"
    if not evidence_path.is_dir():
        raise RuntimeError("calibration directory must contain retained non-secret response evidence")
    for row in requests:
        name = row.get("evidence_file")
        if not name or Path(name).name != name or not (evidence_path / name).is_file():
            raise RuntimeError("calibration evidence file is missing or outside its own root")


def stop_requested(plan):
    root = Path(plan["results_root"])
    for path in (root / "request_stop.json", root / "stop-policy.json"):
        if not path.is_file():
            continue
        marker = json.loads(path.read_text(encoding="utf-8"))
        if marker.get("plan_sha256") != plan["plan_sha256"]:
            raise ValueError("stop marker identity differs from this exact plan")
        if marker.get("type") == "user_requested_stop":
            return marker
    return None


def request_stop(plan_path, reason="user requested stop"):
    plan = load_plan(plan_path)
    marker = {"type": "user_requested_stop", "plan_sha256": plan["plan_sha256"],
              "scenario_id": plan["scenario_id"], "run_id": plan["run_id"], "requested_at": utc(),
              "reason": reason, "status": "requested_not_process_exit_receipt",
          "semantic": "no next tier; bounded request/worker cleanup and incomplete evidence preservation"}
    target = Path(plan["results_root"]) / "request_stop.json"
    atomic_json(target, marker, new=True)
    return marker


def record_decision(plan, state, decision):
    phase_by_action = {"stop_boundary": "completed_boundary", "stop_plateau": "completed_plateau",
                       "stop_slo_followup": "completed_slo_followup"}
    if decision["action"] in phase_by_action:
        state["phase"] = phase_by_action[decision["action"]]
        state["pending_concurrency"] = None
        state["pending_attempt"] = 0
        state["decision"] = decision
    return state


def run_queue(plan_path, _test_runner=run_tier):
    """The sole normal traffic entry point. Return a read-only summary."""
    plan = load_plan(plan_path)
    root = Path(plan["results_root"]).resolve()
    state_path = Path(plan["state_file"]).resolve()
    if root.parent == root:
        raise ValueError("unsafe result root")
    root.mkdir(parents=True, exist_ok=True)
    with exclusive_lock(plan["queue_lock"]):
        state = load_state(plan, state_path)
        if state["phase"] in TERMINAL_PHASES:
            return {"status": "idempotent_terminal", "phase": state["phase"],
                    "new_model_requests": 0, "observations": len(state["observations"])}
        if state["phase"] == "reverify_authorized":
            child_plan = root / "reverify" / f"c{state['pending_concurrency']}" / plan[
                "scenario_id"] / plan["run_id"] / "plan.json"
            child = load_plan(child_plan)
            child_state = load_state(child, child["state_file"])
            if child_state["phase"] != "completed_boundary":
                raise RuntimeError("authorized replacement window has not completed; no automatic retry")
            with exclusive_lock(child["queue_lock"]):
                from .recovery import accept_reverify
                accept_reverify(plan, child)
            state = load_state(plan, state_path)
        if state["phase"] in {"execution_failed", "evidence_held"} and not stop_requested(plan):
            raise RuntimeError("preserved failed/partial tier requires diagnosis; no automatic retry")
        if state["phase"] == "reverify_completed":
            state["phase"] = "tier_closed"
            atomic_json(state_path, state)
        if not state_path.exists():
            atomic_json(state_path, state, new=True)
            atomic_json(root / "state_initial.json", state, new=True)
        state["pid"] = os.getpid()
        state["phase"] = "running"
        atomic_json(state_path, state)
        heartbeat(root, state_path, {"utc": utc(), "phase": "running", "pid": os.getpid(),
                                     "plan_sha256": plan["plan_sha256"], "load_issued": False})
        event(root, "QUEUE_REENTERED", plan_sha256=plan["plan_sha256"])
        try:
            while True:
                if stop_requested(plan):
                    state["phase"] = "user_stopped"
                    state["pending_concurrency"] = None
                    state["pending_attempt"] = 0
                    state["decision"] = {"action": "user_stop", "reason": "explicit user marker"}
                    atomic_json(state_path, state)
                    break
                decision = gated_decision(plan, state["observations"])
                state["decision"] = decision
                atomic_json(state_path, state)
                if decision["action"] in {"stop_boundary", "stop_plateau", "stop_slo_followup"}:
                    record_decision(plan, state, decision)
                    atomic_json(state_path, state)
                    break
                if decision["action"] in {"hold_evidence", "hold_technical"}:
                    if os.environ.get("CAPACITY_DEBUG") == "1":
                        print("HELD_GAPS", json.dumps(state["observations"][-1].get("qualification_gaps"), ensure_ascii=False), flush=True)
                        print("HELD_METRICS", json.dumps({key: state["observations"][-1]["metrics"].get(key)
                              for key in ("total_requests", "terminal_tasks", "complete_tasks", "task_success_rate_pct")}, ensure_ascii=False), flush=True)
                    state["phase"] = "evidence_held"
                    atomic_json(state_path, state)
                    event(root, "EVIDENCE_HELD", decision=decision,
                          qualification_gaps=state["observations"][-1].get("qualification_gaps"))
                    raise RuntimeError(json.dumps(decision, ensure_ascii=False))
                if decision["action"] != "run":
                    raise RuntimeError(f"unknown guarded decision: {decision}")
                conc = decision["concurrency"]
                label = f"c{conc}"
                is_reverify = plan["runtime"].get("reverify_mode") is True
                attempt = 1 if is_reverify else 0
                audit_dir = root / "tiers" / label / f"attempt_{attempt}"
                audit_path = audit_dir / f"{label}_a{attempt}.sqlite"
                result_path = audit_dir / f"{label}_a{attempt}.json"
                if audit_path.exists() or result_path.exists():
                    # Only strict state-owned complete JSON is eligible for replay.
                    if result_path.is_file() and audit_path.is_file() and not state["observations"]:
                        raise RuntimeError("unowned pre-existing tier evidence; new namespace required")
                state["pending_concurrency"] = conc
                state["pending_attempt"] = attempt
                state["phase"] = "running"
                atomic_json(state_path, state)
                # Re-check after selecting this tier but before any calibration,
                # authorization or worker dispatch. Never continue through a
                # stop marker into a new issuance.
                if stop_requested(plan):
                    continue
                if is_reverify:
                    binding = plan["runtime"]["reverify"]
                    if state["observations"] or conc != binding["concurrency"] or attempt != 1:
                        raise PermissionError("replacement plan can execute only its one exact authorized tier")
                    parent_plan = load_plan(root / "parent_plan.json")
                    with exclusive_lock(parent_plan["queue_lock"]):
                        parent_state = load_state(parent_plan, parent_plan["state_file"])
                        if parent_state["phase"] != "reverify_authorized" or parent_state["pending_concurrency"] != conc:
                            raise PermissionError("parent is not awaiting this exact replacement tier")
                        from .recovery import consume_reverify
                        consume_reverify(plan, conc)
                else:
                    calibration_gate(plan)
                stop = stop_requested(plan)
                if stop:
                    continue
                token_path = audit_dir / "authorization.json"
                authorization = {"schema": "tier-issuance/v1", "plan_sha256": plan["plan_sha256"],
                                 "scenario_id": plan["scenario_id"], "run_id": plan["run_id"],
                                 "model_id": plan["model_id"], "form": plan["form"],
                                 "concurrency": conc, "attempt": attempt, "issued_at": time.time(),
                                 "issued_at_utc": utc(), "fallback_enabled": False}
                atomic_json(token_path, authorization, new=True)
                event(root, "TIER_ISSUED", concurrency=conc, attempt=attempt,
                      authorization_file=token_path.name)
                heartbeat(root, state_path, {"utc": utc(), "phase": "loading", "concurrency": conc,
                                             "attempt": attempt, "pid": os.getpid(), "load_issued": True})
                audit = Audit(audit_path, dict(authorization, evidence_contract="requests-and-natural-tasks-v1"))
                completed = False
                interrupted = False
                try:
                    def factory():
                        if plan["runtime"]["mode"] == "simulated":
                            return None
                        return HTTPStreamClient(plan)
                    sampling_done = threading.Event()
                    sampler = threading.Thread(target=tier_heartbeat, args=(
                        plan, audit_path, conc, attempt, state_path, sampling_done),
                        name="capacity-readonly-heartbeat", daemon=True)
                    sampler.start()
                    try:
                        _test_runner(plan, audit, conc, authorization["issued_at"], factory)
                    finally:
                        sampling_done.set()
                        sampler.join(timeout=10)
                        if sampler.is_alive():
                            raise RuntimeError("read-only heartbeat did not close")
                    terminal = {"complete": True, "closed_at_utc": utc(), "request_count": None}
                    audit.close(terminal)
                    completed = True
                except BaseException as exc:
                    if isinstance(exc, UserStopRequested):
                        if not completed:
                            try:
                                audit.close({"complete": False, "closed_at_utc": utc(),
                                             "reason": "bounded stop cleanup completed or rejected"})
                            except Exception as close_exc:
                                event(root, "AUDIT_CLOSE_FAILED", error=type(close_exc).__name__)
                        if isinstance(stop_requested(plan), dict):
                            state["phase"] = "user_stopped"
                            state["pending_concurrency"] = None
                            state["pending_attempt"] = 0
                            state["decision"] = {"action": "user_stop", "reason": "executor cleanup completed"}
                            atomic_json(state_path, state)
                            interrupted = True
                        else:
                            # Close the audit before converting an unowned stop
                            # into a failed execution; otherwise Windows holds
                            # the partial SQLite open during evidence inspection.
                            raise RuntimeError(
                                "executor stop signal lacks this plan's explicit stop marker") from exc
                    if not completed:
                        try:
                            audit.close({"complete": False, "closed_at_utc": utc(),
                                         "reason": "bounded execution stopped or failed"})
                        except Exception as close_exc:
                            event(root, "AUDIT_CLOSE_FAILED", error=type(close_exc).__name__)
                    if isinstance(exc, UserStopRequested) and interrupted:
                        break
                    if isinstance(exc, EvidenceHoldRequired) and not stop_requested(plan):
                        state["phase"] = "evidence_held"
                        state["decision"] = {"action": "hold_diagnose", "concurrency": conc,
                                             "attempt": attempt, "reason": str(exc)[:600]}
                        atomic_json(state_path, state)
                        event(root, "HOLD_DIAGNOSE", concurrency=conc, attempt=attempt)
                    raise
                verify = {"audit_sha256": sha_file(audit_path), "audit_bytes": audit_path.stat().st_size,
                          "sqlite_integrity": integrity(audit_path), "audit_file": audit_path.name}
                if verify["sqlite_integrity"] != "ok":
                    raise RuntimeError("closed SQLite integrity_check is not ok")
                observation = aggregate(audit_path, plan, conc, attempt)
                for earlier in state["observations"]:
                    if (earlier["concurrency"], earlier["attempt"]) == (conc, attempt):
                        raise RuntimeError("this tier/attempt already has a committed observation; no second dispatch")
                observation.update({"issued_at": authorization["issued_at"], "captured_at": utc(),
                                    "evidence": verify, "slo_policy": plan["execution"]["slo_stop_policy"],
                                    "note": "complete terminal tasks only; interval crossing requests retained in raw audit"})
                atomic_json(result_path, observation, new=True)
                # Capture identity and hash must agree before a state commit.
                if (observation["concurrency"] != state["pending_concurrency"]
                        or observation["attempt"] != state["pending_attempt"]):
                    raise RuntimeError("current issuance and evidence identity mismatch")
                state["observations"].append(observation)
                state["phase"] = "tier_closed"
                atomic_json(state_path, state)
                event(root, "TIER_CAPTURED", concurrency=conc, attempt=attempt, **verify)
                if is_reverify:
                    state["phase"] = "completed_boundary"
                    state["decision"] = {"action": "single_reverify_completed",
                                         "concurrency": conc, "attempt": 1}
                    atomic_json(state_path, state)
                    break
                cooldown = plan["scan"]["cooldown_s"]
                if cooldown:
                    end = time.monotonic() + cooldown
                    while time.monotonic() < end:
                        if stop_requested(plan):
                            break
                        time.sleep(min(.25, end - time.monotonic()))
            output = generate_reports(plan, state)
            if state["phase"] == "user_stopped":
                atomic_json(root / "stop_receipt.json", new=True, value={
                    "schema": "llm-capacity-stop-receipt/v1", "plan_sha256": plan["plan_sha256"],
                    "phase": state["phase"], "queue_pid": os.getpid(), "queue_exiting": True,
                    "last_completed_observations": len(state["observations"]),
                    "stopped_at": utc(), "request_marker": str(root / "request_stop.json"),
                    "semantic": "owner completed bounded cleanup; no next tier issued"})
            event(root, "QUEUE_TERMINAL", phase=state["phase"], new_model_requests=0)
            return {"status": "terminal", "phase": state["phase"],
                    "observations": len(state["observations"]), "report": str(output["markdown"])}
        except BaseException as exc:
            latest = load_state(plan, state_path)
            if latest["phase"] not in TERMINAL_PHASES:
                if latest["phase"] != "evidence_held":
                    latest["phase"] = "execution_failed"
                latest["decision"] = {"action": "hold_diagnose" if isinstance(exc, EvidenceHoldRequired) else "execution_failed",
                                      "error_type": type(exc).__name__,
                                      "message": str(exc)[:600], "pid": os.getpid(),
                                      "requires": "diagnose or explicit stop; no automatic retry/rebind"}
                atomic_json(state_path, latest)
            event(root, "QUEUE_FAILED", error_type=type(exc).__name__, message=str(exc)[:600])
            raise
        finally:
            current = load_state(plan, state_path)
            current["pid"] = None
            atomic_json(state_path, current)
            heartbeat(root, state_path, {"utc": utc(), "phase": current["phase"], "pid": None,
                                         "load_issued": False})


def status(plan_path):
    plan = load_plan(plan_path)
    state = load_state(plan, plan["state_file"])
    heartbeat_path = Path(plan["results_root"]) / "heartbeat.json"
    heartbeat_data = json.loads(heartbeat_path.read_text(encoding="utf-8")) if heartbeat_path.is_file() else None
    return {"schema": "llm-capacity-status/v1", "plan_sha256": plan["plan_sha256"],
            "model_id": plan["model_id"], "form": plan["form"], "phase": state["phase"],
            "pending_concurrency": state["pending_concurrency"], "pending_attempt": state["pending_attempt"],
            "completed_observations": len(state["observations"]), "decision": state.get("decision"),
            "persisted_pid": state.get("pid"), "heartbeat": heartbeat_data,
            "pid_is_identity_not_liveness_proof": True,
            "note": "Static running with no process is not an active queue. Check owner before diagnosis."}
