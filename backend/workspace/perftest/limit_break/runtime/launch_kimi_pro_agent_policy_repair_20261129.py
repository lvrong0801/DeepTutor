"""Repair one diagnosed Agent queue handoff without deleting or repeating evidence.

Candidate tests and the first real Audit SQLite replay are isolated from the
production state. No model requests are issued by this deployment entrance.
The ordinary supervisor is the only process which can resume measurement.
"""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parents[2]
RUNTIME = Path(__file__).resolve().parent
SCRATCH = RUNTIME.parent / "_scratch"
sys.path.insert(0, str(HERE))
from creds import ssh_client
from launch_kimi_pro_agent_c256_448_20261129 import execute, push, RUN, REMOTE_TEST_PY, FILE_SOURCES
import launch_kimi_pro_agent_c256_448_20261129 as transport_helpers


def remote_python(client, code, timeout=600):
    return execute(client, shlex.quote(REMOTE_TEST_PY) + " -B -u -c " + shlex.quote(code),
                   timeout=timeout, stream=True)


def active_measurements(client):
    code = """import json,pathlib
found=[]
for entry in pathlib.Path('/proc').iterdir():
    if not entry.name.isdigit():
        continue
    try:
        argv=[v.decode('utf-8','replace') for v in (entry/'cmdline').read_bytes().split(bytes([0])) if v]
    except OSError:
        continue
    if any(arg.endswith(('/agent_runner.py','/fixed_io_worker.py','/isolated_queue.py',
                         '/remote_agent_capacity_supervisor_20261129.py')) for arg in argv):
        found.append({'pid':int(entry.name),'argv':argv})
print(json.dumps(found))
"""
    return json.loads(remote_python(client, code)[1])


def state_snapshot(client):
    code = "import json,pathlib;root=pathlib.Path(" + repr(RUN) + ");s=json.loads((root/'results/.capacity_scan.KIMI_PRO.WATER_AGENT.json').read_text());print(json.dumps({'stage':s.get('stage'),'pending_conc':s.get('pending_conc'),'observed':[(r['concurrency'],r.get('result_sha256')) for r in s['observations']],'decision':s.get('decision'),'ended':(root/'agent_formal_queue.ended').read_text() if (root/'agent_formal_queue.ended').is_file() else None}))"
    return json.loads(remote_python(client, code)[1])


def launch_channel_readback(channel, deadline):
    """Drain both streams within a total deadline, never wait for an open EOF."""
    import select
    stdout, stderr = bytearray(), bytearray()
    while True:
        while channel.recv_ready():
            stdout.extend(channel.recv(65536))
        while channel.recv_stderr_ready():
            stderr.extend(channel.recv_stderr(65536))
        if channel.exit_status_ready() and not channel.recv_ready() and not channel.recv_stderr_ready():
            break
        if time.monotonic() >= deadline:
            raise TimeoutError("supervisor launch readback timed out; inspect existing PID before any intervention")
        select.select([channel], [], [], 0.5)
    if channel.recv_exit_status() != 0:
        raise RuntimeError("supervisor launch channel failed: "
                           + stderr.decode("utf-8", "replace")[-3000:])
    return stdout.decode("utf-8", "replace"), stderr.decode("utf-8", "replace")


def replay_program(staging):
    """Run the reviewed supervisor's no-traffic replay in a detached worker."""
    return """import os,pathlib,subprocess,sys
staging=pathlib.Path(sys.argv[1]).resolve()
code=sys.argv[2]
root=pathlib.Path(os.environ['REPAIR_RUN'])
tag=os.environ['REPAIR_STAGING'].rsplit('_',1)[-1]
log=root/('offline_replay.'+tag+'.out')
pid_path=root/('offline_replay.'+tag+'.pid')
environment=dict(os.environ,PYTHONUNBUFFERED='1',PYTHONPATH=str(staging),REPAIR_STAGING=str(staging))
with log.open('ab') as stream:
 process=subprocess.Popen(['setsid',sys.executable,'-B','-u','-c',code,str(staging)],
     cwd=str(root),stdin=subprocess.DEVNULL,stdout=stream,stderr=subprocess.STDOUT,
     start_new_session=True,env=environment)
 temporary=root/'offline_replay.pid.pending'
 temporary.write_text(str(process.pid)+'\\n')
 os.replace(temporary,pid_path)
 print('NO_TRAFFIC_REPLAY_PID='+str(process.pid),flush=True)
"""

def main():
    sources = [RUNTIME / "capacity_scan_policy.py",
               RUNTIME / "remote_agent_capacity_supervisor_20261129.py",
               RUNTIME / "isolated_queue.py",
               SCRATCH / "test_agent_c256_acceptance_20261129.py"]
    for path in sources:
        compile(path.read_text(encoding="utf-8"), str(path), "exec")
    common_source = Path(transport_helpers.__file__)
    compile(common_source.read_text(encoding="utf-8"), str(common_source), "exec")
    client = ssh_client()
    try:
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        state_before = state_snapshot(client)
        print("RETAINED_BEFORE_REPAIR=" + json.dumps(state_before, ensure_ascii=False), flush=True)
        if state_before["pending_conc"] < 224:
            raise RuntimeError("the retained evidence is older than the diagnosed c224 point")
        staging = RUN + "/candidate_transport_slo_repair_" + stamp + "_" + str(time.time_ns())
        execute(client, "mkdir -p " + shlex.quote(staging + "/tests"))
        identity = ("import pathlib,sys;sys.path.insert(0," + repr(staging) + ");"
                    "import capacity_scan_policy as p;print(p.__file__);"
                    "assert pathlib.Path(p.__file__).resolve() == pathlib.Path(" + repr(staging + '/capacity_scan_policy.py') + ")")
        from launch_kimi_pro_agent_c256_448_20261129 import RUNTIME_FILES, AGENT_TOOLCHAIN_FILES, AGENT_TOOLCHAIN
        copied = {path.name for path in sources[:2] + [RUNTIME / "slo_profiles.py"]}
        for name in RUNTIME_FILES + AGENT_TOOLCHAIN_FILES:
            if name in copied:
                continue
            source = ((AGENT_TOOLCHAIN / name) if name in AGENT_TOOLCHAIN_FILES
                      else FILE_SOURCES.get(name) or RUNTIME / name)
            push(client, source, staging + "/" + name, stamp)
        push(client, RUNTIME.parent / "guard_tiers.py", RUN + "/guard_tiers.py", stamp)
        for path in sources[:2] + [RUNTIME / "isolated_queue.py", RUNTIME / "slo_profiles.py"]:
            push(client, path, staging + "/" + path.name, stamp)
        tests = ("test_capacity_scan_policy.py", "test_next_slo_tier_contract.py",
                 "test_agent_c256_acceptance_20261129.py")
        for name in tests:
            push(client, SCRATCH / name, RUN + "/tests/" + name, stamp)
        push(client, RUNTIME / "remote_agent_capacity_supervisor_20261129.py",
             RUN + "/tests/runtime/remote_agent_capacity_supervisor_20261129.py", stamp)
        push(client, HERE / "sweep/prod_metrics_19.py", RUN + "/tests/prod_metrics_19.py", stamp)
        push(client, RUNTIME.parent / "make_limit_plans.py", RUN + "/make_limit_plans.py", stamp)
        historical = SCRATCH / "continue_isolated_kimi_pro_agent_capacity_20261125.py"
        if not historical.is_file():
            raise RuntimeError("historical queue test dependency is missing")
        push(client, historical, RUN + "/tests/continue_isolated_kimi_pro_agent_capacity_20261125.py", stamp)
        push(client, SCRATCH / "continue_isolated_kimi_pro_agent_20261125.py",
             RUN + "/tests/continue_isolated_kimi_pro_agent_20261125.py", stamp)
        for source, remote in [
                (RUNTIME / "capacity_scan_policy.py", staging + "/capacity_scan_policy.py"),
                (RUNTIME / "remote_agent_capacity_supervisor_20261129.py",
                 staging + "/remote_agent_capacity_supervisor_20261129.py"),
                (SCRATCH / "test_agent_c256_acceptance_20261129.py",
                 RUN + "/tests/test_agent_c256_acceptance_20261129.py")]:
            expected_sha = hashlib.sha256(source.read_bytes()).hexdigest()
            print("CANDIDATE_SOURCE=" + str(source) + " SHA256=" + expected_sha, flush=True)
            actual_sha = execute(client, "sha256sum " + shlex.quote(remote))[1].split()[0]
            if actual_sha != expected_sha:
                raise RuntimeError("candidate byte identity differs: " + remote)
        print("FRESH_CANDIDATE_SHA_VERIFIED=" + staging.rsplit("/", 1)[-1], flush=True)
        command = ("cd " + shlex.quote(RUN + "/tests") + " && LIMIT_REPAIR_CANDIDATE_ROOT=" + shlex.quote(staging)
                   + " PYTHONPATH=" + shlex.quote(RUN + "/tests") + ":" + shlex.quote(staging)
                   + ":" + shlex.quote(RUN + "/bin") + " PYTHONFAULTHANDLER=1 stdbuf -oL -eL "
                   + shlex.quote(REMOTE_TEST_PY) + " -u -m pytest -vv --no-header --durations=8 " + " ".join(tests))
        print("CANDIDATE_TEST_COMMAND=" + command, flush=True)
        execute(client, command, timeout=1800, stream=True)
        if os.environ.get("LIMIT_PREPARATION_TEST_ONLY") == "1":
            print("OFFLINE_ACCEPTANCE_FINISHED_NO_DEPLOYMENT", flush=True)
            return
        execute(client, shlex.quote(REMOTE_TEST_PY) + " -B -c " + shlex.quote(identity))
        if active_measurements(client):
            print("MEASUREMENT_STILL_ACTIVE; candidate tests pass but production remains untouched", flush=True)
            return

        if state_before["pending_conc"] != 320 \
                or (state_before.get("ended") or "").strip() != "1":
            raise RuntimeError("this user-stop recovery is bound to the six-tier retained c320 handoff")
        # Recalculate every completed result and its original SQLite through the
        # reviewed production routine. No auth or traffic exists at this stage.
        code = None  # the measured prefix was already replayed; reuse its immutable receipt
        identity = identity.replace("import capacity_scan_policy as p;",
            "import capacity_scan_policy as p,remote_agent_capacity_supervisor_20261129 as s;"
            "assert pathlib.Path(s.__file__).resolve() == pathlib.Path(" + repr(staging + '/remote_agent_capacity_supervisor_20261129.py') + ");")
        execute(client, shlex.quote(REMOTE_TEST_PY) + " -B -c " + shlex.quote(identity))
        replay_seal = RUN + "/migrations/capture_replay_1795962076965312163/replay_validation.json"
        for path in sources[:3]:
            push(client, path, RUN + "/bin/" + path.name, stamp)
        push(client, sources[3], RUN + "/tests/" + sources[3].name, stamp)
        print("VERIFIED_MINIMAL_POLICY_DEPLOYED; no test-only production redirect", flush=True)
        launch = ("setsid env LIMIT_FORMS=agent PYTHONUNBUFFERED=1 LIMIT_AGENT_ACCEPTED=1 "
                  "CAPACITY_DISABLE_MONITOR=1 AGENT_CAPACITY_C256_448_PLAN=observe_and_continue "
                  "AGENT_CAPACITY_C256_448_ACCEPTED=1 AGENT_CAPACITY_C256_448_REPAIR_REPLAY=1 "
                  "AGENT_CAPACITY_C256_448_USER_STOP_RESUME=1 AGENT_USER_STOP_RESUME=1 "
                  "AGENT_CAPACITY_C256_448_REPLAY_VALIDATION=" + shlex.quote(replay_seal) + " "
                  + shlex.quote(REMOTE_TEST_PY) + " -u "
                  + shlex.quote(RUN + "/bin/remote_agent_capacity_supervisor_20261129.py")
                  + " >> " + shlex.quote(RUN + "/supervisor_resume.out") + " 2>&1 < /dev/null & "
                  "pid=$!; printf %s \"$pid\" > " + shlex.quote(RUN + "/supervisor.pid")
                  + "; printf 'RECOVERED_SUPERVISOR_PID=%s\\n' \"$pid\"")
        execute(client, "df -h /home | tail -1")
        disk_code, _, _ = execute(client, "df -BG --output=avail /home | tail -1", check=False)
        if disk_code:
            raise RuntimeError("free-space check failed before resuming the retained workload")
        launch_hist = execute(client, "wc -c < " + shlex.quote(RUN + "/supervisor_resume.out"))[1]
        channel = client.get_transport().open_session(timeout=45)
        channel.settimeout(45)
        channel.exec_command(launch)
        channel.set_combine_stderr(False)
        launch_out, launch_err = launch_channel_readback(channel, deadline=time.monotonic() + 45)
        if launch_err or "RECOVERED_SUPERVISOR_PID=" not in launch_out:
            raise RuntimeError("supervisor launch channel returned no complete handoff: "
                               + launch_out[-2000:] + " " + launch_err[-2000:])
        print("SOLE_QUEUE_RECOVERY_SUBMITTED_THROUGH_REVIEWED_SUPERVISOR", flush=True)
        launch_pid = launch_out.split("RECOVERED_SUPERVISOR_PID=", 1)[1].splitlines()[0].strip()
        print("RECOVERED_SUPERVISOR_PID=" + launch_pid
              + " LOG_OFFSET=" + launch_hist.strip(), flush=True)
        import re
        supervisor_log_path = RUN + "/supervisor_resume.out"
        supervisor_before = execute(client, "tail -c 65536 " + shlex.quote(supervisor_log_path))[1]
        grant_before = json.loads(remote_python(client,
            "import json,pathlib;print((pathlib.Path(" + repr(RUN)
            + ")/'user_resume_authorization.json').read_text())")[1])
        for attempt in range(24):
            active = active_measurements(client)
            grant = json.loads(remote_python(client,
                "import json,pathlib;print((pathlib.Path(" + repr(RUN)
                + ")/'user_resume_authorization.json').read_text())")[1])
            audit = json.loads(remote_python(client,
                "import json,pathlib;p=pathlib.Path(" + repr(RUN)
                + ")/'results/S-KIMI_PRO-WATER_AGENT-LIMIT/audit/agent_c320_resume_1.db';"
                "print(json.dumps({'exists':p.is_file(),'bytes':p.stat().st_size if p.is_file() else 0}))")[1])
            queue_tail = execute(client, "tail -n 40 " + shlex.quote(RUN + "/agent_formal_queue.log"))[1]
            supervisor_tail = execute(client,
                "tail -n 80 " + shlex.quote(RUN + "/supervisor_resume.out"))[1]
            fresh = remote_python(client,
                "import pathlib;p=pathlib.Path(" + repr(supervisor_log_path)
                + ");f=p.open();f.seek(" + str(int(launch_hist.strip())) + ");print(f.read(),end='')")[1]
            current_pid = launch_pid if any(
                process["pid"] == int(launch_pid)
                and any(arg.endswith("/remote_agent_capacity_supervisor_20261129.py")
                        for arg in process["argv"]) for process in active) else None
            print("STARTUP_EVIDENCE=" + json.dumps({"attempt": attempt,
                  "supervisor_pid": current_pid, "active": active,
                  "authorization_consumed": grant.get("consumed"), "replacement_audit": audit,
                  "current_log_tail": fresh[-2500:]}, ensure_ascii=False), flush=True)
            if grant.get("consumed") is True and audit["exists"] and audit["bytes"] > 0 \
                    and any(arg.endswith("/agent_runner.py")
                            for process in active for arg in process["argv"]):
                print("C320_REPLACEMENT_WORKER_AND_AUDIT_CONFIRMED", flush=True)
                break
            if "Traceback (most recent call last)" in fresh or current_pid is None:
                raise RuntimeError("sole supervisor exited before c320 load was confirmed:\n"
                                   + fresh[-5000:] + "\n" + queue_tail[-5000:])
            if attempt < 23:
                import threading
                threading.Event().wait(5)
        else:
            raise RuntimeError("c320 did not expose worker and growing-audit evidence within the bounded startup check")
    finally:
        client.close()


if __name__ == "__main__":
    main()
