"""Atomic deployment/startup for the isolated 2026-11-23 KIMI_PRO dataset scan."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parents[2]
RUNTIME = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(RUNTIME))
from limit_break.make_limit_plans import plan_of
from creds import ssh_client

RUN = "/home/jstoken/perftest/kimi_pro_8k_1k_20261123"
FILE_SOURCES = {
    "guard_tiers.py": Path(__file__).resolve().parents[1] / "guard_tiers.py",
    "prod_metrics_19.py": HERE / "sweep" / "prod_metrics_19.py",
}
FILES = (
    "capacity_scan_policy.py", "capacity_scan_controller.py", "capacity_scan_evidence.py",
    "capacity_scan_report.py", "fixed_io_worker.py", "guard_tiers.py", "isolated_queue.py",
    "model_ids.json", "caps.json", "slo_profiles.py", "grafana_embed.py", "prod_metrics_19.py",
)


def execute(client, command, timeout=120, check=True):
    _, stdout, stderr = client.exec_command(command, timeout=timeout)
    out = stdout.read().decode("utf-8", "replace")
    err = stderr.read().decode("utf-8", "replace")
    code = stdout.channel.recv_exit_status()
    if out:
        print(out.rstrip(), flush=True)
    if err:
        print(err.rstrip(), flush=True)
    if check and code:
        raise RuntimeError(f"remote command failed: {code}")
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
                    f"mv '{remote}.pending' '{remote}' && rm -f '{remote}.b64.pending'&& "
                    f"sha256sum '{remote}'")
    return digest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", action="store_true")
    args = parser.parse_args()
    client = ssh_client()
    try:
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        execute(client, "test -d " + shlex.quote(RUN) + " && python3 -V")
        execute(client, "ps -eo pid,args | grep '[p]ython3' | grep -E '(fixed_io_worker|isolated_queue|agent_runner)' || true")
        digests = {}
        for name in FILES:
            source = FILE_SOURCES.get(name) or (RUNTIME / name if (RUNTIME / name).is_file() else HERE / name)
            if not source.is_file():
                raise RuntimeError(f"required deployment file missing: {source}")
            remote = RUN + "/bin/" + name
            digests[name] = push(client, source, remote, stamp)
        remote = RUN + "/plans/KIMI_PRO/S-KIMI_PRO-WATER_DS-LIMIT.json"
        execute(client, f"mkdir -p '{PurePosixPath(remote).parent}' && (test -L '{remote}' || ln -s '../S-KIMI_PRO-WATER_DS-LIMIT.json' '{remote}')")
        push(client, RUNTIME.parent / "_scratch" / "verify_kimi_pro_8k_plan.py",
             RUN + "/bin/verify_kimi_pro_8k_plan.py", stamp)
        execute(client, "cd " + shlex.quote(RUN + "/bin") + " && python3 -m py_compile " + " ".join(FILES))
        execute(client, "cd " + shlex.quote(RUN + "/bin") + " && python3 verify_kimi_pro_8k_plan.py")
        audit_code = ("import json; p=json.load(open('" + remote + "')); print(json.dumps({"
                      "'model':p['model'],'form':p['form'],'io':[p['io_in_tok'],p['io_out_tok']],"
                      "'outputs_dir':p['outputs_dir'],'asset_count':len(p['prompt_inputs']),"
                      "'manifest_sha256':p['dataset_preparation']['manifest_sha256'],"
                      "'request_sha256s':p['calibration_binding']['request_sha256s']}))")
        _, bound_raw, _ = execute(client, "python3 -c " + shlex.quote(audit_code))
        bound = json.loads(bound_raw)
        if (bound["model"] != "Kimi-K3.1-Pro" or bound["form"] != "dataset"
                or bound["io"] != [8192, 1024] or bound["asset_count"] != 8
                or bound["outputs_dir"] != RUN + "/results"
                or bound["manifest_sha256"] != "236cc1b8b56026a45939362baf37c8d0a98e96ce94e56595d5dfc0d8607ea653"
                or len(set(bound["request_sha256s"])) != 8):
            raise RuntimeError("bound remote plan readback differs from the approved isolated workload")
        print("BOUND_PLAN_AUDIT " + json.dumps(bound), flush=True)
        if args.start:
            execute(client, "test -f " + shlex.quote(remote) + " && test ! -e " + shlex.quote(
                RUN + "/results/S-KIMI_PRO-WATER_DS-LIMIT/c8.json"))
            execute(client, "test -z \"$(pgrep -f '^python3 .*/isolated_queue.py KIMI_PRO ' || true)\"")
            pidfile = shlex.quote(RUN + "/dataset_queue.pid")
            execute(client, f"test ! -s {pidfile} || ! kill -0 \"$(cat {pidfile})\" 2>/dev/null")
            execute(client, "test ! -e " + shlex.quote(
                RUN + "/results/S-KIMI_PRO-WATER_DS-LIMIT/audit_dataset/agent_c8_fixed_io.db"))
            units = [RUN + "/bin/isolated_queue.py", "KIMI_PRO", RUN + "/bin", RUN + "/plans", RUN + "/results"]
            command = "mkdir -p " + shlex.quote(RUN + "/results") + " && "
            command += "pidfile=" + shlex.quote(RUN + "/dataset_queue.pid") + "; "
            command += "if test -s \"$pidfile\" && kill -0 \"$(cat \"$pidfile\")\"; then exit 73; fi; "
            command += "LIMIT_FORMS=dataset setsid python3 " + " ".join(shlex.quote(unit) for unit in units[:-1])
            command += " " + shlex.quote(units[-1]) + " > " + shlex.quote(RUN + "/dataset_queue.out") + " 2>&1 < /dev/null & "
            command += "pid=$!; printf %s \"$pid\" > \"$pidfile\"; printf 'STARTED pid=%s\\n' \"$pid\""
            # Use the SSH subsystem directly for the asynchronous process; do not
            # wait for the command channel or launch a second queue after a timeout.
            transport = client.get_transport()
            session = transport.open_session()
            session.exec_command(command)
            print("asynchronous command channel submitted; now verify PID/file/log", flush=True)
    finally:
        client.close()
    for name in FILES:
        source = FILE_SOURCES.get(name) or (RUNTIME / name if (RUNTIME / name).is_file() else HERE / name)
        subprocess.run([sys.executable, "-m", "py_compile", str(source)], check=True)
    print("ISOLATED_DATASET_DEPLOYMENT_COMPLETE", flush=True)
    if args.start:
        time.sleep(5)
        verify = ssh_client()
        try:
            command = ("set -e; pidfile=" + shlex.quote(RUN + "/dataset_queue.pid") + "; "
                       "pid=$(cat \"$pidfile\"); kill -0 \"$pid\"; "
                       "ps -p \"$pid\" -o pid=,args=; "
                       "tr '\\0' '\\n' < /proc/\"$pid\"/environ | grep '^LIMIT_FORMS=dataset$'; "
                       "tail -n 15 " + shlex.quote(RUN + "/dataset_queue.out") + "; "
                       "if test -f " + shlex.quote(RUN + "/results/S-KIMI_PRO-WATER_DS-LIMIT/audit_dataset/agent_c8_fixed_io.db")
                       + "; then python3 -c " + shlex.quote(
                           "import sqlite3; p='" + RUN + "/results/S-KIMI_PRO-WATER_DS-LIMIT/audit_dataset/agent_c8_fixed_io.db'; "
                           "print('C8_SQLITE_ROWS',sqlite3.connect('file:'+p+'?mode=ro',uri=True).execute('select count(*) from evidence').fetchone()[0])")
                       + "; fi")
            execute(verify, command)
        finally:
            verify.close()
        print("C8_START_INDEPENDENT_READBACK_COMPLETE", flush=True)


if __name__ == "__main__":
    main()
