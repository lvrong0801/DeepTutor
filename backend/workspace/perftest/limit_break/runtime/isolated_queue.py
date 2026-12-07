"""One model, dataset then Agent; no legacy results or 24h soak are consumed."""
import fcntl
import hashlib
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from capacity_scan_policy import initial_state, load_state, evaluate, atomic_save
import capacity_scan_policy as policy
from capacity_scan_controller import capture, checked_paths, source_result
from capacity_scan_policy import summary


def retained_queue_lock(path):
    """Reuse the controller's held flock, never acquire the same file twice.

    The handoff proxy passes this owned descriptor through the fork and exec.
    No inherited descriptor means the ordinary standalone queue acquires and
    retains its own lock as before.
    """
    inherited = os.environ.get("FIRST_SLO_QUEUE_LOCK_FD")
    if inherited is None:
        if any(os.environ.get(key) is not None for key in (
                "FIRST_SLO_QUEUE_LOCK_INODE", "FIRST_SLO_QUEUE_LOCK_DEVICE")):
            raise RuntimeError("partial inherited queue lock identity is not accepted")
        return open(path, "w", encoding="utf-8"), False
    try:
        descriptor = int(inherited)
    except ValueError as error:
        raise RuntimeError("inherited queue lock descriptor is not an integer") from error
    if (inherited != str(descriptor) or descriptor < 3
            or os.environ.get("FIRST_SLO_QUEUE_LOCK_INODE") != str(path.stat().st_ino)
            or os.environ.get("FIRST_SLO_QUEUE_LOCK_DEVICE") != str(path.stat().st_dev)):
        raise RuntimeError("inherited queue lock identity does not bind the isolated result root")
    descriptor = int(inherited)
    try:
        actual = os.fstat(descriptor)
    except OSError as error:
        raise RuntimeError("inherited queue lock descriptor is not valid") from error
    expected = path.stat()
    access_mode = fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_ACCMODE
    if access_mode == os.O_RDONLY or (actual.st_dev, actual.st_ino) != (expected.st_dev, expected.st_ino):
        raise RuntimeError("inherited queue lock descriptor is for a different file")
    # A descriptor not inherited across exec must never be silently accepted.
    os.set_inheritable(descriptor, True)
    return os.fdopen(descriptor, "a+b", closefd=False), True


# A measured anomaly is a normal policy terminal, not an executor crash. Its
# distinct exit lets a batch-specific supervisor archive it without claiming
# an SLO/capacity success or treating it as a reason to repeat the load.
TERMINAL_EVIDENCE_EXIT = 22
TERMINAL_EVIDENCE_STAGES = frozenset({
    "transport_observation_anomaly", "service_fault", "stream_integrity_error",
    "gateway_admin_limit",
})
import time
import os


def bind_user_resume(plan, out, conc, decision):
    """Validate both allocation branches; only an incomplete tier consumes once."""
    auth_path = out.parent / "user_resume_authorization.json"
    if not auth_path.exists() and not auth_path.is_symlink():
        return []
    if auth_path.is_symlink() or not auth_path.is_file():
        raise RuntimeError("user-stop authorization is missing or unsafe")
    auth = json.loads(auth_path.read_text(encoding="utf-8"))
    if auth.get("conc") != conc:
        return []
    retained_name = auth.get("retained_audit_file")
    if (auth.get("schema") != "agent-user-stop-resume-v1"
            or auth.get("original_pending_conc") != conc
            or decision.get("attempt", 0) != 0
            or auth.get("plan_sha256") != policy.plan_sha256(plan)
            or not isinstance(retained_name, str)
            or retained_name != "agent_c" + str(conc) + ".db"
            or auth.get("user_stop_receipt_sha256") != hashlib.sha256(
                (out.parent / "user_stop_receipt.json").read_bytes()).hexdigest()):
        raise RuntimeError("user-stop continuation is not the exact authorized incomplete tier")
    original_audit = out / plan["sid"] / "audit" / retained_name
    if original_audit.is_symlink() or not original_audit.is_file() \
            or hashlib.sha256(original_audit.read_bytes()).hexdigest() \
            != auth["retained_audit_sha256"]:
        raise RuntimeError("stopped original audit changed; preserve and diagnose")
    resumed_name = "agent_c" + str(conc) + "_resume_1.db"
    audit = original_audit.with_name(resumed_name)
    if auth.get("consumed") is True:
        # A subsequent open may only capture the complete result bound to this
        # audit. It must not allocate a new audit even without the launch flag.
        if (auth.get("resumed_audit_file") != resumed_name
                or audit.is_symlink() or not audit.is_file()):
            raise RuntimeError("resumed allocation is not the exact consumed one-shot identity")
        return None
    if auth.get("consumed") is not False \
            or auth.get("resumed_audit_file") not in (None, resumed_name) \
            or os.environ.get("AGENT_USER_STOP_RESUME") != "1" \
            or audit.exists() or audit.with_name(audit.name + ".pending").exists():
        raise RuntimeError("resumed full-window audit identity collides; do not repeat load")
    consumed = dict(auth, consumed=True, resumed_audit_file=resumed_name)
    pending = auth_path.with_suffix(".pending")
    if pending.exists():
        raise RuntimeError("preserve an existing interrupted authorization write")
    pending.write_text(json.dumps(consumed, ensure_ascii=False, indent=1), encoding="utf-8")
    pending.replace(auth_path)
    print(json.dumps({"event": "user_stop_incomplete_tier_retained_full_window_restarted",
                      "concurrency": conc, "retained_audit": str(original_audit),
                      "resumed_audit": str(audit), "partial_window_captured": False}), flush=True)
    return ["--audit-path", str(audit)]


def main():
    model, bin_dir, plan_root, out_root = sys.argv[1:]
    if model != "KIMI_PRO":
        raise RuntimeError("this worker is scoped to KIMI_PRO")
    out = Path(out_root)
    out.mkdir(parents=True, exist_ok=True)
    lock = out / ".isolated_queue.lock"
    handle, inherited = retained_queue_lock(lock)
    with handle:
        if not inherited:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        forms = os.environ.get("LIMIT_FORMS", "dataset,agent").split(",")
        if any(form not in {"dataset", "agent"} for form in forms) or len(set(forms)) != len(forms):
            raise RuntimeError("invalid or duplicate workload form")
        if forms == ["dataset"] and os.environ.get("LIMIT_DATASET_CONTINUATION_ACCEPTED") != "1":
            raise RuntimeError("autonomous Dataset tiers require their explicit supervisor authorization")
        for form in forms:
            plan_file = Path(plan_root)/model/f"S-{model}-WATER_{'AGENT' if form=='agent' else 'DS'}-LIMIT.json"
            plan = json.loads(plan_file.read_text(encoding="utf-8"))
            if Path(plan["outputs_dir"]).resolve() != out.resolve():
                raise RuntimeError("queue output root must exactly match the isolated plan")
            if plan.get("reverify_attempt"):
                raise RuntimeError("reverify must run inside its controller-issued one-shot queue path")
            if form != "dataset" and os.environ.get("LIMIT_AGENT_ACCEPTED") != "1":
                raise RuntimeError("Agent requires an authorized supervisor and verified five-turn acceptance")
            if form == "dataset":
                # Dataset reverify is not yet a terminal Dataset phase. Do not
                # require the subsequent Agent acceptance certificate here.
                pass



            elif os.environ.get("AGENT_C128_RERUN_ACCEPTED") == "1":
                # The gate is the sole owner of the production result-root
                # identity. Its explicitly test-only initializer redirects all
                # paths consistently; this queue never accepts another root.
                from continue_kimi_pro_agent_c128_rerun_20261127 import (
                    verify_for_queue as verify_acceptance)
                verify_acceptance(plan, out)


            elif (os.environ.get("AGENT_C128_CONTINUATION_ACCEPTED") == "1"
                    and (out.resolve() == Path("/home/jstoken/perftest/kimi_pro_agent_capacity_c128_20261127/results")
                         or os.environ.get("LIMIT_OFFLINE_TEST") == "1")):
                # Only synthetic Linux tests may dispatch a temporary domain
                # through the injected verifier. Production always uses the
                # exact c128 root above and its sealed historical boundary.
                from continue_kimi_pro_agent_c128_20261127 import verify_for_queue as verify_acceptance
                from continue_kimi_pro_agent_c128_20261127 import active_measurements
                if active_measurements():
                    raise RuntimeError("another measurement executor is already alive")
                verify_acceptance(plan, out)


            else:
                if forms == ["agent"] and os.environ.get("AGENT_CAPACITY_C32_ACCEPTED") == "1":
                    from continue_isolated_kimi_pro_agent_capacity_20261125 import verify_acceptance
                    from continue_isolated_kimi_pro_agent_20261125 import active_measurements
                    if active_measurements():
                        raise RuntimeError("another measurement executor is already alive")
                elif (forms == ["agent"] and os.environ.get("AGENT_RESUME_PORTABLE") == "1"
                        and out.resolve() == Path("/home/jstoken/perftest/kimi_pro_agent_resume_20261125/results")):
                    from continue_isolated_kimi_pro_agent_20261125 import verify_acceptance, active_measurements
                    if active_measurements():
                        raise RuntimeError("another measurement executor is already alive")
                else:
                    from agent_acceptance_gate import verify_acceptance
                verify_acceptance(plan, out)
            state_path = out / f".capacity_scan.{model}.WATER_{'AGENT' if form=='agent' else 'DS'}.json"
            state = load_state(plan, state_path)
            # Any batch-specific policy handoff must finish its immutable
            # evidence replay before re-entering this autonomous queue.
            while True:
                # Only the sealed four-tier migration advances the old prefix
                # to its sole pending C256. Normal running states always use
                # the immutable new stop contract without this one-time view.
                if (os.environ.get("AGENT_C128_RERUN_ACCEPTED") == "1"
                        and state.get("policy_continuation_sha256")
                        and len(state["observations"]) == 4):
                    from continue_kimi_pro_agent_c128_rerun_20261127 import (
                        authorized_continuation, policy_continuation_decision)
                    certificate = json.loads((Path(plan_root).parent /
                                             "policy_continuation.json").read_text(encoding="utf-8"))
                    previous = json.loads((Path(plan_root).parent /
                                          "run_completion.json").read_text(encoding="utf-8"))
                    if not authorized_continuation(state, certificate, previous):
                        raise RuntimeError("the sealed continuation does not authorize C256")
                    decision = policy_continuation_decision(plan, state["observations"])
                else:
                    decision = evaluate(plan, state["observations"])
                action = decision["action"]
                print(json.dumps({"event":"policy","form":form,**decision},ensure_ascii=False),flush=True)
                (out/f"decision_{form}_{datetime.now().strftime('%Y%m%dT%H%M%S')}.json").write_text(json.dumps(decision,ensure_ascii=False,indent=1),encoding="utf-8")
                if action != "continue":
                    if action == "capacity_plateau" or action == "slo_wall":
                        (out/f"summary_{form}.json").write_text(json.dumps(summary(plan,state["observations"],decision),ensure_ascii=False,indent=1),encoding="utf-8")
                        break
                    if action == "hold_diagnose":
                        if os.environ.get("AGENT_C128_RERUN_ACCEPTED") == "1":
                            raise RuntimeError("fresh c128 rerun may not consume a held old retry or issue an unverified transport retry")
                        from capacity_scan_controller import authorize_reverify, reverify_root
                        if state.get("pending_attempt") != 1:
                            raise RuntimeError("anomaly has no authorized one-shot reverify")
                        auth = authorize_reverify(plan_file, state_path)
                        remaining = [name for name in os.environ.get("LIMIT_FORMS", "dataset,agent").split(",")
                                     if name != form]
                        if remaining:
                            print(json.dumps({"event": "reverify_handoff_required", "form": form,
                                              "authorization": auth}), flush=True)
                            break
                        conc = state["pending_conc"]
                        print(json.dumps({"event": "isolated_reverify_start", "concurrency": conc,
                                          "same_load_only": True}), flush=True)
                        retry_plan = reverify_root(plan, conc) / "execution_plan.json"
                        verify_execution = json.loads(retry_plan.read_text())
                        if form != "dataset" and os.environ.get("AGENT_CAPACITY_C32_ACCEPTED") == "1":
                            from continue_isolated_kimi_pro_agent_capacity_20261125 import verify_acceptance
                            from continue_isolated_kimi_pro_agent_20261125 import active_measurements
                            if active_measurements():
                                raise RuntimeError("c32 reverify refused while a measurement executor is alive")
                            verify_acceptance(verify_execution, reverify_root(plan, conc))
                        elif (form == "dataset" and
                              os.environ.get("LIMIT_DATASET_CONTINUATION_ACCEPTED") == "1"):
                            # Dataset remains on its own already accepted plan;
                            # it never consumes an Agent acceptance certificate.
                            pass
                        elif form != "dataset" and os.environ.get("AGENT_RESUME_PORTABLE") == "1":
                            from continue_isolated_kimi_pro_agent_20261125 import verify_acceptance, active_measurements
                            if active_measurements():
                                raise RuntimeError("reverify refused while a measurement executor is alive")
                            verify_acceptance(verify_execution, reverify_root(plan, conc))
                        elif (form != "dataset" and os.environ.get("AGENT_C128_CONTINUATION_ACCEPTED") == "1"
                                and (out.resolve() == Path("/home/jstoken/perftest/kimi_pro_agent_capacity_c128_20261127/results")
                                     or os.environ.get("LIMIT_OFFLINE_TEST") == "1")):
                            from continue_kimi_pro_agent_c128_20261127 import verify_reverify_binding, active_measurements
                            if active_measurements():
                                raise RuntimeError("c128+ reverify refused while a measurement executor is alive")
                            # The one-shot queue path and worker must pass this
                            # domain's original evidence binding, never old c64's gate.
                            verify_reverify_binding(verify_execution, reverify_root(plan, conc))
                        else:
                            raise RuntimeError("this Agent contract has no authorized one-shot reverify gate")
                        existing = source_result(plan, conc, attempt=1)
                        policy_bytes = state_path.read_bytes()
                        try:
                            if existing.is_file():
                                print(json.dumps({
                                    "event": "closed_reverify_capture_recovery", "concurrency": conc,
                                    "path": str(existing), "new_model_requests": 0,
                                }), flush=True)
                            else:
                                subprocess.run([sys.executable, str(Path(bin_dir) /
                                    ("agent_runner.py" if form == "agent" else "fixed_io_worker.py")),
                                    str(retry_plan), str(conc)], check=True)
                            capture(plan, state_path, conc, attempt=1)
                        except Exception as error:
                            # Preserve the initial state after a capture failure.
                            # A future resume may inspect/replay but cannot rerun
                            # the already-issued one-shot load to try for a pass.
                            policy.atomic_save(json.loads(policy_bytes), state_path)
                            raise RuntimeError("reverify capture failed with zero new model workload; "
                                               "initial state retained for diagnosis: "
                                               f"{type(error).__name__}: {error}") from error
                        state = load_state(plan, state_path)
                        measured = state["observations"][-1]
                        (out/f"observation_{form}_c{conc}_r1.json").write_text(
                            json.dumps(measured,ensure_ascii=False,indent=1),encoding="utf-8")
                        print(json.dumps({"event": "isolated_reverify_captured", "concurrency": conc,
                                          "next": state["decision"]}), flush=True)
                        # A successful reverify is one observation, not a stop
                        # condition. The persisted policy state alone authorizes
                        # the next complete tier (c128 after c64), or a terminal
                        # anomaly; never repeat an anomalous reverify to pass.
                        continue
                    if action == "observation_low_confidence":
                        raise RuntimeError("low evidence confidence; no forced escalation or repeat-to-pass")
                    if action in TERMINAL_EVIDENCE_STAGES:
                        print(json.dumps({"event": "measured_anomaly_terminal",
                                         "form": form, "decision": decision,
                                         "new_model_requests": 0}, ensure_ascii=False), flush=True)
                        return TERMINAL_EVIDENCE_EXIT
                    raise RuntimeError("not capacity wall: " + json.dumps(decision,ensure_ascii=False))
                conc = decision["conc"]
                if (conc, decision.get("attempt", 0)) != (
                        state["pending_conc"], state["pending_attempt"]):
                    raise RuntimeError("policy and persisted state authorize different concurrency/attempt")
                result_path = source_result(plan, conc, decision.get("attempt", 0))
                if result_path.is_symlink() or (result_path.exists() and not result_path.is_file()):
                    raise RuntimeError("completed result must be an ordinary immutable file")
                result_path = source_result(plan, conc, decision.get("attempt", 0))
                if result_path.exists():
                    # This branch must validate a consumed grant rather than
                    # silently retrying a crash after its worker produced JSON.
                    if form == "agent":
                        bind_user_resume(plan, out, conc, decision)
                    print(json.dumps({"event":"recovered_uncaptured_closed_result_retained",
                                      "concurrency":conc,"path":str(result_path)}),flush=True)
                    decision = capture(plan, state_path, conc, attempt=0)
                    state = load_state(plan, state_path)
                    measured = state["observations"][-1]
                    (out/f"observation_{form}_c{conc}.json").write_text(
                        json.dumps(measured,ensure_ascii=False,indent=1),encoding="utf-8")
                    continue
                result_path.parent.mkdir(parents=True,exist_ok=True)
                recovery_args = [] if form != "agent" else bind_user_resume(plan, out, conc, decision)
                if recovery_args is None:
                    raise RuntimeError("the consumed resumed window has no immutable completion result; "
                                       "preserve its audit and diagnose; no redundant full window is admitted")
                auth_path = out.parent / "user_resume_authorization.json"
                completing_closed_recovery = form == "agent" and conc == 128 \
                    and result_path.is_file() and (out.parent / "supervisor_recovery.json").is_file() \
                    and os.environ.get("AGENT_C128_RERUN_ACCEPTED") == "1"
                if completing_closed_recovery:
                    recovery_args = []
                    print(json.dumps({"event":"closed_recovery_result_preserved_before_worker",
                                      "concurrency":conc,"audit_allocation_skipped":True}),flush=True)
                elif (form == "agent" and conc == 128
                        and (out.parent / "supervisor_recovery.json").is_file()
                        and os.environ.get("AGENT_C128_RERUN_ACCEPTED") == "1"):
                    # Retain each pre-traffic audit; the repaired executor
                    # writes a distinct fresh result and its matching DB.
                    recovery = json.loads((out.parent / "supervisor_recovery.json").read_text())
                    number = int(recovery.get("recovery_index", 0)) + 1
                    suffix = "_recovery_" + str(number)
                    audit = out / plan["sid"] / "audit" / ("agent_c128" + suffix + ".db")
                    if result_path.is_file():
                        # A completed worker result owns its bound audit. Its
                        # capture repair must never allocate a second C128 load.
                        recovery_args = []
                    elif audit.exists():
                        raise RuntimeError("recovery audit identity collides; preserve and diagnose")
                    recovery.update(recovery_index=number, repaired_audit_file=audit.name)
                    record = out.parent / "supervisor_recovery.json"
                    pending = record.with_suffix(".pending")
                    if pending.exists():
                        raise RuntimeError("retained recovery pending record")
                    pending.write_text(json.dumps(recovery, ensure_ascii=False, indent=1))
                    pending.replace(record)
                    recovery_args = ["--audit-path", str(audit)]
                    recovery_result = out / plan["sid"] / "agent_c128.json"
                    if recovery_result.exists():
                        raise RuntimeError("a completed c128 result must never be repeated")
                    print(json.dumps({"event": "zero_result_repaired_audit_allocated",
                                      "concurrency": 128, "audit_file": audit.name}), flush=True)
                result_log_path = out/f"_fixed_io_{form}_c{conc}.log"
                if result_path.exists():
                    if (form == "agent" and os.environ.get("AGENT_USER_STOP_RESUME") == "1"
                            and recovery_args):
                        raise RuntimeError("closed result must bind its original audit, never a resumed audit")
                    print(json.dumps({"event":"recovered_uncaptured_closed_result_retained",
                                      "concurrency":conc,"path":str(result_path)}),flush=True)
                else:
                    if recovery_args:
                        # Authorization is consumed strictly before the worker;
                        # a later failure can never silently dispatch a second
                        # full window. Its retained result, if complete, is
                        # recovered through the ordinary capture branch above.
                        pass
                    if decision.get("cooldown_s"):
                        print(json.dumps({"event":"cooldown_start","seconds":decision["cooldown_s"]}),flush=True)
                        time.sleep(decision["cooldown_s"])
                        print(json.dumps({"event":"cooldown_complete","pid":os.getpid()}),flush=True)
                    result_log_path.parent.mkdir(parents=True,exist_ok=True)
                    with result_log_path.open("a",encoding="utf-8") as log:
                        subprocess.run([sys.executable,str(Path(bin_dir)/( "agent_runner.py" if form=="agent" else "fixed_io_worker.py" )),str(plan_file),str(conc),*recovery_args],check=True,stdout=log,stderr=subprocess.STDOUT)
                if not result_path.is_file():
                    raise RuntimeError("no immutable completed result after worker exit")
                decision = capture(plan, state_path, conc, attempt=0)
                state = load_state(plan, state_path)
                measured = state["observations"][-1]
                (out/f"observation_{form}_c{conc}.json").write_text(json.dumps(measured,ensure_ascii=False,indent=1),encoding="utf-8")
        if set(forms) == {"dataset", "agent"}:
            (out/"LIMIT_DATASET_AGENT_DONE.json").write_text(json.dumps({
                "model":model,"status":"both_forms_completed",
                "fixed_window_not_long_term_sla": True,
                "agent_tools": "synthetic_context_only"},
                indent=1),encoding="utf-8")


def cli(args=None):
    """Run the reviewed four-argument queue with testable explicit argv."""
    if args is None:
        args = sys.argv[1:]
    if (not isinstance(args, (list, tuple)) or len(args) != 4
            or not all(isinstance(value, str) and value for value in args)):
        raise RuntimeError("queue requires exactly: model bin_dir plan_root out_root")
    previous = sys.argv
    sys.argv = [previous[0], *args]
    try:
        return main() or 0
    except Exception as error:
        # Anomaly systemd records from an old main() predate this explicit
        # terminal. Preserve their nonzero history instead of masking a crash.
        if type(error) is RuntimeError and str(error).startswith("not capacity wall: "):
            import capacity_scan_policy as policy
            payload = json.loads(str(error).split("not capacity wall: ", 1)[1])
            if payload.get("action") in TERMINAL_EVIDENCE_STAGES:
                return TERMINAL_EVIDENCE_EXIT
        raise
    finally:
        sys.argv = previous
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
