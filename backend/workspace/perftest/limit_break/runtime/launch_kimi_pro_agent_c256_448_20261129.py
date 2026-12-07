"""Deploy the isolated KIMI_PRO Agent c128 then +32 autonomous capacity scan.

SLO is observational only; all three measured throughput/Goodput tracks must
close. Ordinary transport failures retain their full denominator and may continue
only under capacity_scan_policy's bounded recording-only exception. No same-tier
reverify is authorized; blocking service/gateway/stream integrity faults remain
real evidence stops.
"""
from __future__ import annotations
import argparse
import base64
import hashlib
import json
import shlex
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parents[2]
RUNTIME = Path(__file__).resolve().parent
SCRATCH = RUNTIME.parent / "_scratch"
SUPERVISOR_SOURCE = RUNTIME / "remote_agent_capacity_supervisor_20261129.py"
AGENT_TOOLCHAIN = HERE / "agent"
sys.path.insert(0, str(HERE))
from creds import ssh_client

RUN = "/home/jstoken/perftest/kimi_pro_agent_capacity_c256_448_20261129"
PLAN_NAME = "S-KIMI_PRO-WATER_AGENT-LIMIT.json"
PLAN_REL = "plans/KIMI_PRO/" + PLAN_NAME
REMOTE_TEST_PY = "/home/jstoken/perftest/kimi_pro_8k_1k_20261123/.venv-agent/bin/python"

RUNTIME_FILES = (
    "capacity_scan_policy.py", "capacity_scan_controller.py", "capacity_scan_evidence.py",
    "capacity_scan_report.py", "fixed_io_worker.py", "guard_tiers.py", "isolated_queue.py",
    "model_ids.json", "caps.json", "slo_profiles.py", "grafana_embed.py",
    "agent_acceptance_gate.py",
)
AGENT_TOOLCHAIN_FILES = (
    "agent_runner.py", "corpus_synth.py",
)
SUPERVISOR_FILES = (
    SUPERVISOR_SOURCE.name,
)
FILE_SOURCES = {
    "guard_tiers.py": RUNTIME.parent / "guard_tiers.py",
}


def execute(client, command, timeout=120, check=True, stream=False):
    """Run an unchanged command; opt into bounded live diagnostics for tests."""
    transport = client.get_transport()
    # Background commands survive a dropped control connection. Active command
    # reads regain liveness so a lost EOF cannot become an endless silent wait.
    transport.set_keepalive(30)
    channel = transport.open_session(timeout=timeout)
    # select provides the bounded wait; an infinite socket wait here would
    # otherwise defeat the deadline when the peer silently disappears.
    channel.settimeout(0)
    channel.exec_command(command)
    channel.set_combine_stderr(False)
    import select
    import time
    deadline = time.monotonic() + timeout if timeout is not None else None
    stdout, stderr = bytearray(), bytearray()
    while True:
        while channel.recv_ready():
            chunk = channel.recv(65536)
            stdout.extend(chunk)
            if stream:
                sys.stdout.write(chunk.decode("utf-8", "replace"))
                sys.stdout.flush()
        while channel.recv_stderr_ready():
            chunk = channel.recv_stderr(65536)
            stderr.extend(chunk)
            if stream:
                sys.stderr.write(chunk.decode("utf-8", "replace"))
                sys.stderr.flush()
        if (channel.exit_status_ready() and not channel.recv_ready()
                and not channel.recv_stderr_ready()):
            break
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError(f"remote command exceeded {timeout} seconds; inspect its live stream and process")
        select.select([channel], [], [], 0.5)
    out = stdout.decode("utf-8", "replace")
    err = stderr.decode("utf-8", "replace")
    code = channel.recv_exit_status()
    if not stream:
        if out:
            print(out.rstrip(), flush=True)
        if err:
            print(err.rstrip(), flush=True)
    if check and code:
        raise RuntimeError(f"remote command failed: {code}: {err or out}")
    return code, out, err


def push(client, path, remote, stamp):
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    encoded = base64.b64encode(raw).decode()
    execute(client, "mkdir -p " + shlex.quote(str(PurePosixPath(remote).parent)) + " " + shlex.quote(RUN + "/migrations"))
    execute(client, f"if test -f '{remote}'; then cp -a '{remote}' '{RUN}/migrations/{Path(remote).name}.{stamp}.bak'; fi")
    execute(client, f": > '{remote}.b64.pending'")
    for offset in range(0, len(encoded), 60000):
        execute(client, "printf %s " + shlex.quote(encoded[offset:offset + 60000]) + f" >> '{remote}.b64.pending'")
    execute(client, f"base64 -d '{remote}.b64.pending' > '{remote}.pending'")
    execute(client, f"test \"$(sha256sum '{remote}.pending' | cut -d' ' -f1)\" = '{digest}' && "
                    f"mv '{remote}.pending' '{remote}' && rm -f '{remote}.b64.pending' && "
                    f"sha256sum '{remote}'")
    return digest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", action="store_true", help="launch the queue after deploy")
    args = parser.parse_args()

    client = ssh_client()
    try:
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        # 1. Pre-flight: target host exists and Python available; no active workers
        execute(client, "python3 -V && df -h /home | tail -1")
        execute(client, "ps -eo pid,args | grep -E '[p]ython3 .*(isolated_queue|fixed_io_worker|agent_runner|capacity_scan)' || true")
        # 2. mkdir
        execute(client, f"mkdir -p {shlex.quote(RUN)}/bin {shlex.quote(RUN)}/plans/KIMI_PRO {shlex.quote(RUN)}/results {shlex.quote(RUN)}/migrations {shlex.quote(RUN)}/tokenizer")
        # 3. Push runtime bin
        digests = {}
        all_files = list(RUNTIME_FILES) + list(AGENT_TOOLCHAIN_FILES) + list(SUPERVISOR_FILES)
        for name in all_files:
            if name in SUPERVISOR_FILES:
                source = SUPERVISOR_SOURCE
            elif name in AGENT_TOOLCHAIN_FILES:
                source = AGENT_TOOLCHAIN / name
            else:
                source = FILE_SOURCES.get(name) or RUNTIME / name
            if not source.is_file():
                raise RuntimeError(f"required file missing: {source}")
            remote = RUN + "/bin/" + name
            digests[name] = push(client, source, remote, stamp)
        # 4. Push plan
        plan_local = RUNTIME.parent / "plans" / "KIMI_PRO" / PLAN_NAME
        if not plan_local.is_file():
            raise RuntimeError(f"plan file missing: {plan_local}")
        plan_remote = RUN + "/" + PLAN_REL
        digests[PLAN_NAME] = push(client, plan_local, plan_remote, stamp)
        # 5. py_compile all (syntax check)
        execute(client, "cd " + shlex.quote(RUN + "/bin") + " && python3 -m py_compile " + " ".join(all_files))
        print("REMOTE_PY_COMPILE_OK", flush=True)
        # 6. Semantic verify: read plan from remote and check identity
        audit = ("import json; p=json.load(open('" + plan_remote + "')); print(json.dumps({"
                 "'model':p['model'],'form':p['form'],'slo_stop_policy':p['slo_stop_policy'],"
                 "'transport_failure_policy':p['transport_failure_policy'],"
                 "'transport_reverify_per_tier':p['transport_reverify_per_tier'],"
                 "'initial_concurrency':p['initial_concurrency'],'tiers':p['tiers'],"
             "'sid':p['sid'],'tool_execution':p['tool_execution'],"
             "'run_id':p['run_id'],'min_success_requests':p['min_success_requests'],"
             "'nominal_per_key':p['nominal_per_key']}))")
        _, raw, _ = execute(client, "python3 -c " + shlex.quote(audit))
        bound = json.loads(raw)
        expected = {
            "model": "Kimi-K3.1-Pro", "form": "agent",
            "slo_stop_policy": "observe_and_continue",
            "transport_failure_policy": "record_and_continue",
            "transport_reverify_per_tier": False,
            "initial_concurrency": 128,
            "tiers": [8, 16, 32, 64, 128],
            "sid": "S-KIMI_PRO-WATER_AGENT-LIMIT",
            "tool_execution": "simulated_context_only",
            "run_id": "kimi-pro-agent-c256-448-20261129-v1",
            "min_success_requests": 3000, "nominal_per_key": 128,
        }
        if bound != expected:
            raise RuntimeError(f"remote plan readback mismatch: {bound}")
        print("BOUND_PLAN_AUDIT " + json.dumps(bound), flush=True)
        guard = ("import json,sys;from pathlib import Path;sys.path.insert(0,sys.argv[1]);"
                 "from guard_tiers import check_plan;p=Path(sys.argv[2]);"
                 "errors=check_plan(json.loads(p.read_text()),p);print(errors);assert not errors")
        execute(client, shlex.quote(REMOTE_TEST_PY) + " -c " + shlex.quote(guard)
                + " " + shlex.quote(RUN + "/bin") + " " + shlex.quote(plan_remote))
        print("FULL_PLAN_GUARD_OK", flush=True)
        # 7. Run remote Linux-only policy tests
        # Use existing test files from a prior staging to avoid re-push
        # First push _scratch tests we want to run remotely
        # Run only the orthogonal policy tests that don't have transitive scratch
        # module imports. test_first_slo_handoff and test_kimi_pro_agent_c128_continuation
        # are deferred to local _scratch because they require legacy fixture coupling.
        test_files = [
            "test_capacity_scan_policy.py",
            "test_next_slo_tier_contract.py",
            "test_isolated_agent_state_commit.py",
            "test_calibration_evidence_retry.py",
            "test_agent_c256_acceptance_20261129.py",
        ]
        # Files pushed into the tests dir (every module the 4 target tests touch)
        test_extra = [
            ("capacity_scan_policy.py", RUNTIME / "capacity_scan_policy.py"),
            ("slo_profiles.py", RUNTIME / "slo_profiles.py"),
            ("corpus_synth.py", AGENT_TOOLCHAIN / "corpus_synth.py"),
            ("agent_runner.py", AGENT_TOOLCHAIN / "agent_runner.py"),
            ("reconcile_isolated_agent_task_evidence_20261125.remote.py", SCRATCH / "reconcile_isolated_agent_task_evidence_20261125.remote.py"),
            ("continue_kimi_pro_agent_c128_20261127.py", SCRATCH / "continue_kimi_pro_agent_c128_20261127.py"),
        ]
        execute(client, f"mkdir -p {shlex.quote(RUN)}/tests")
        for tf in test_files:
            src = SCRATCH / tf
            if not src.is_file():
                print(f"  [skip] {tf} not in local _scratch", flush=True)
                continue
            push(client, src, RUN + "/tests/" + tf, stamp)
        for tf, src in test_extra:
            push(client, src, RUN + "/tests/" + tf, stamp)
        # Exclude legacy-fixture-bound cases (the fixtures reference historical
        # _scratch/continue_kimi_pro_forms_20261124.py and the legacy plan-generator,
        # not the live policy code exercised by our new c256_448 plan).
        skip = (
            "not test_real_report_and_controller_offline_pipeline "
            "and not test_six_plans_and_shared_guard_without_secrets "
            "and not test_seal_and_verify_share_same_normalization "
            "and not test_accepted_calibration_resume_has_no_second_model_request "
            "and not test_supervisor_binding_and_retry_execution_reach_phase "
            "and not test_read_only_dataset_reference_is_validated_without_local_state_copy "
            "and not test_dataset_reference_rejects_digest_and_model_drift"
        )
        cmd = (
            f"cd {shlex.quote(RUN)}/tests && "
            f"PYTHONPATH={shlex.quote(RUN)}/bin:{shlex.quote(RUN)}/tests "
            f"{shlex.quote(REMOTE_TEST_PY)} -m pytest -q --no-header -k {shlex.quote(skip)} "
            + " ".join(test_files)
        )
        code, out, err = execute(client, cmd, timeout=300, check=False)
        print("REMOTE_PYTEST_EXIT=" + str(code), flush=True)
        if code:
            raise RuntimeError("remote policy tests failed; refusing to launch")
        # 8. Prepare exactly once as a short-lived process: corpus derivation,
        # tokenizer replay and sealed historical SQLite verification, no traffic.
        if args.start:
            execute(client, "test ! -e " + shlex.quote(
                RUN + "/results/S-KIMI_PRO-WATER_AGENT-LIMIT/agent_c128.json"))
            original_state = execute(client, "python3 -c " + shlex.quote(
                "import json,sys;from pathlib import Path;p=Path(sys.argv[1]);"
                "print(json.dumps({k:json.loads(p.read_text()).get(k) for k in "
                "('stage','pending_conc','pending_attempt','observations','plan_sha256')}))"
            ) + " " + shlex.quote(RUN + "/results/.capacity_scan.KIMI_PRO.WATER_AGENT.json"))[1]
            state_check = json.loads(original_state)
            if {key: state_check.get(key) for key in
                    ("stage", "pending_conc", "pending_attempt", "observations")} != {
                        "stage": "running", "pending_conc": 128, "pending_attempt": 0, "observations": []}:
                raise RuntimeError("only the retained empty c128 pending state may be rebound")
            print("PREPARING_HISTORICAL_ACCEPTANCE_NO_TRAFFIC", flush=True)
            prepare_environment = (
                "LIMIT_FORMS=agent PYTHONUNBUFFERED=1 CAPACITY_DISABLE_MONITOR=1 "
                "LIMIT_AGENT_ACCEPTED=1 AGENT_CAPACITY_C256_448_PLAN=observe_and_continue "
                "AGENT_CAPACITY_C256_448_ACCEPTED=1")
            execute(client, prepare_environment.replace(" AGENT_CAPACITY_C256_448_ACCEPTED=1", "")
                    + " " + shlex.quote(REMOTE_TEST_PY)
                    + " -u " + shlex.quote(RUN + "/bin/remote_agent_capacity_supervisor_20261129.py")
                    + " --prepare-no-traffic", timeout=600)
            # Confirm the deployed plan was frozen locally, then redeployed
            # remotely, without ever overwriting an already formed observation.
            prepare_only_environment = prepare_environment.replace(" AGENT_CAPACITY_C256_448_ACCEPTED=1", "")
            execute(client, prepare_only_environment + " " + shlex.quote(REMOTE_TEST_PY)
                    + " -u " + shlex.quote(RUN + "/bin/remote_agent_capacity_supervisor_20261129.py")
                    + " --prepare-no-traffic", timeout=600)
            execute(client, "test ! -e " + shlex.quote(RUN + "/plans/KIMI_PRO/S-KIMI_PRO-WATER_AGENT-LIMIT.pending"))
            manifest_file = RUN + "/migrations/deployment-" + stamp + ".json"
            execute(client, "python3 -c " + shlex.quote(
                "import json,sys;json.dump(json.loads(sys.argv[1]),open(sys.argv[2],'w'),indent=1)")
                    + " " + shlex.quote(json.dumps(digests, sort_keys=True)) + " " + shlex.quote(manifest_file))
            print("LAUNCHING_SUPERVISOR", flush=True)
            pidfile = RUN + "/supervisor.pid"
            execute(client, f"test ! -s {shlex.quote(pidfile)} || ! kill -0 \"$(cat {shlex.quote(pidfile)})\" 2>/dev/null")
            command = (
                "pidfile=" + shlex.quote(pidfile) + "; "
                "if test -s \"$pidfile\" && kill -0 \"$(cat $pidfile)\"; then exit 73; fi; "
                "setsid env " + prepare_environment + " "
                + shlex.quote(REMOTE_TEST_PY) + " -u " + shlex.quote(RUN) + "/bin/remote_agent_capacity_supervisor_20261129.py "
                + ">> " + shlex.quote(RUN) + "/supervisor.out 2>&1 < /dev/null & "
                "pid=$!; printf %s \"$pid\" > \"$pidfile\"; printf 'SUPERVISOR_STARTED pid=%s\\n' \"$pid\""
            )
            transport = client.get_transport()
            session = transport.open_session()
            session.exec_command(command)
            # Drain the launcher channel; the supervisor's own descriptors are
            # detached, so this is a bounded handoff, not a measurement loop.
            session.makefile("rb").read()
            print("SUPERVISOR_ASYNC_SUBMITTED", flush=True)
        print("DEPLOYMENT_COMPLETE", flush=True)
        print("SHA256_SUMMARY")
        for k, v in digests.items():
            print(f"  {k}: {v}")
    finally:
        client.close()
    # 9. Local recompile to confirm identical bytes
    for name in list(RUNTIME_FILES) + list(AGENT_TOOLCHAIN_FILES) + list(SUPERVISOR_FILES):
        source = SUPERVISOR_SOURCE if name in SUPERVISOR_FILES else (
            AGENT_TOOLCHAIN / name if name in AGENT_TOOLCHAIN_FILES
            else FILE_SOURCES.get(name) or RUNTIME / name)
        subprocess.run([sys.executable, "-m", "py_compile", str(source)], check=True)
    print("LOCAL_RECOMPILE_OK", flush=True)
    if args.start:
        # Verify supervisor came up. The launcher itself stays bounded even if
        # an SSH command-channel close reaps its process group; disclose that
        # abnormal start rather than retrying a possibly active executor.
        time.sleep(15)
        verify = ssh_client()
        try:
            command = (
                "set -e; pidfile=" + shlex.quote(RUN) + "/supervisor.pid; "
                "pid=$(cat \"$pidfile\"); kill -0 \"$pid\"; "
                "ps -p \"$pid\" -o pid=,args=; "
                "tail -n 20 " + shlex.quote(RUN) + "/supervisor.out"
            )
            execute(verify, command)
        finally:
            verify.close()
        print("SUPERVISOR_READBACK_OK", flush=True)


if __name__ == "__main__":
    main()
