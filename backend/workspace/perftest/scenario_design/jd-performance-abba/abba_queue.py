#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ABBA唯一总入口：20场景双臂双轮，持久状态、恢复、停止与证据校验。"""
from __future__ import annotations

import argparse
try:
    import fcntl
except ImportError:
    fcntl = None
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent


def now():
    return datetime.now(timezone.utc).isoformat()


def atomic_json(path, data):
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def verify(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if data.get("analysis_status") != "completed":
            return False
        from jd_baseline import sha256_file
        ev = data["evidence"]
        if sha256_file(ev["result_json"]) != ev["result_json_sha256"]:
            return False
        if sha256_file(ev["sqlite"]) != ev["sqlite_sha256"]:
            return False
        if ev.get("request_evidence") and sha256_file(ev["request_evidence"]) != ev["request_evidence_sha256"]:
            return False
        return True
    except Exception:
        return False


def main():
    global HERE
    parser = argparse.ArgumentParser(); parser.add_argument("--root", default=str(HERE)); parser.add_argument("--resume", action="store_true")
    args = parser.parse_args(); HERE = Path(args.root).resolve()
    sys.path.insert(0, str(HERE / "lib"))
    state_path, stop_path, lock_path = HERE / "run_state.json", HERE / "STOP", HERE / ".queue.lock"
    contract = json.loads((HERE / "abba_contract.json").read_text(encoding="utf-8"))
    synthetic = contract.get("execution", {}).get("mode") == "synthetic"
    if synthetic:
        if os.environ.get("JD_SYNTHETIC_TEST") != "1": raise SystemExit("合成回归需JD_SYNTHETIC_TEST=1")
    elif os.environ.get("JD_RUN_REMOTE") != "1":
        raise SystemExit("正式ABBA只允许在压测机运行，需JD_RUN_REMOTE=1")
    if stop_path.exists(): raise SystemExit("STOP存在，拒绝重启")
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else None
    if state and not args.resume: raise SystemExit("已有状态，只能--resume")
    if not state and args.resume: raise SystemExit("无状态可恢复")
    if state and state.get("status") == "running" and state.get("child_pid"):
        if Path(f"/proc/{state['child_pid']}/cmdline").exists():
            raise SystemExit("遗留worker仍存在，拒绝重复发车")
    lock = open(lock_path, "a+")
    if fcntl is None and not synthetic: raise SystemExit("非Linux不能运行正式队列")
    if fcntl is not None:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("已有ABBA队列锁")
    lock.seek(0); lock.truncate(); lock.write(str(os.getpid())); lock.flush()
    current = None; stop_reason = None

    def terminate():
        if current and current.poll() is None:
            try: os.killpg(current.pid, signal.SIGTERM)
            except ProcessLookupError: pass

    def on_signal(signum, frame):
        nonlocal stop_reason
        stop_reason = f"signal_{signum}"; terminate()

    def write_state():
        state["heartbeat_at"] = now(); atomic_json(state_path, state)

    def generate_report():
        result = subprocess.run([sys.executable, str(HERE / "lib" / "abba_report.py"), "--root", str(HERE)],
                                cwd=HERE, capture_output=True, text=True)
        (HERE / "logs").mkdir(exist_ok=True)
        (HERE / "logs" / "report.log").write_text(result.stdout + "\n" + result.stderr, encoding="utf-8")
        return result.returncode

    def finish(terminal, detail=None):
        state.update({"status": terminal, "current_key": None, "child_pid": None,
                      "finished_at": now(), "terminal_detail": detail})
        write_state()
        rc = generate_report()
        atomic_json(HERE / "queue.ended.json", {"run_id": contract["run_id"], "terminal_state": terminal,
                                                "finished_at": state["finished_at"], "report_rc": rc, "detail": detail})

    signal.signal(signal.SIGTERM, on_signal); signal.signal(signal.SIGINT, on_signal)
    expected_blocks = len(contract["scenarios"]) * sum(len(x) for x in contract["schedule"].values())
    try:
        if state is None:
            state = {"schema_version": 1, "run_id": contract["run_id"], "status": "preparing",
                     "pid": os.getpid(), "started_at": now(), "completed": [], "attempt_history": []}
        state.update({"status": "preparing", "pid": os.getpid(), "finished_at": None,
                      "terminal_detail": None, "child_pid": None, "current_key": None})
        write_state()
        if synthetic:
            prepared = json.loads((HERE / "prepared.ok").read_text(encoding="utf-8"))
        else:
            result = subprocess.run([sys.executable, str(HERE / "abba_prepare.py"), "--root", str(HERE)],
                                    cwd=HERE, env=dict(os.environ, JD_RUN_REMOTE="1"))
            if result.returncode:
                finish("execution_error", f"prepare rc={result.returncode}"); return result.returncode
            prepared = json.loads((HERE / "prepared.ok").read_text(encoding="utf-8"))
        from jd_baseline import sha256_file
        if prepared.get("contract_sha256") != sha256_file(HERE / "abba_contract.json"):
            finish("evidence_error", "prepared合同SHA不一致"); return 2
        if len(prepared.get("datasets", [])) != expected_blocks:
            finish("evidence_error", "prepared数据集数量与合同不一致"); return 2
        for item in prepared["datasets"]:
            path = HERE / "scenarios" / item["scenario_id"] / "data" / f"{item['round_id']}-{item['arm']}-prompts.txt"
            if sha256_file(path) != item["sha256"]:
                finish("evidence_error", f"数据SHA漂移: {path}"); return 2
        state["status"] = "running"; write_state()
        for scene in contract["scenarios"]:
            sid = scene["scenario_id"]; scenario_dir = HERE / "scenarios" / sid
            (scenario_dir / "logs").mkdir(parents=True, exist_ok=True)
            for round_id, arms in contract["schedule"].items():
                for arm in arms:
                    key = f"{sid}:{round_id}:{arm}"; block = scenario_dir / round_id / arm
                    existing = sorted(block.glob("attempt-*/analysis.json"))
                    if any(verify(path) for path in reversed(existing)):
                        if key not in state["completed"]: state["completed"].append(key)
                        write_state(); continue
                    attempt_id = f"attempt-{len(list(block.glob('attempt-*'))) + 1:04d}"
                    log_path = scenario_dir / "logs" / f"{round_id}-{arm}-{attempt_id}.worker.log"
                    state.update({"current_key": key, "current_attempt": attempt_id, "child_pid": None})
                    state["attempt_history"].append({"key": key, "attempt_id": attempt_id, "started_at": now()})
                    write_state()
                    with open(log_path, "w", encoding="utf-8") as log:
                        current = subprocess.Popen([sys.executable, str(scenario_dir / "run.py"),
                            "--round-id", round_id, "--arm", arm, "--attempt-id", attempt_id], cwd=scenario_dir,
                            stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
                        state["child_pid"] = current.pid; write_state(); started = time.monotonic()
                        while current.poll() is None:
                            if stop_path.exists() and not stop_reason:
                                stop_reason = "STOP marker"; terminate()
                            if time.monotonic() - started > int(contract["execution"]["max_block_seconds"]):
                                stop_reason = "block hard timeout"; terminate()
                            write_state(); time.sleep(1)
                        rc = current.wait(); current = None
                        state["child_pid"] = None; write_state()
                    state["attempt_history"][-1].update({"rc": rc, "finished_at": now()})
                    if stop_reason:
                        terminal = "user_stopped" if stop_reason in ("STOP marker", "signal_15", "signal_2") else "execution_error"
                        finish(terminal, f"{key}/{attempt_id}: {stop_reason} rc={rc}"); return 143 if terminal == "user_stopped" else 1
                    if rc:
                        finish("execution_error", f"{key}/{attempt_id}: worker rc={rc}"); return rc
                    analysis_log = scenario_dir / "logs" / f"{round_id}-{arm}-{attempt_id}.analysis.log"
                    with open(analysis_log, "w", encoding="utf-8") as log:
                        analyzed = subprocess.run([sys.executable, str(HERE / "lib" / "abba_analyze.py"),
                            str(block / attempt_id)], cwd=HERE, stdout=log, stderr=subprocess.STDOUT)
                    if analyzed.returncode or not verify(block / attempt_id / "analysis.json"):
                        finish("evidence_error", f"{key}/{attempt_id}: analysis/ID/SHA校验失败: {analysis_log}"); return 2
                    state["completed"].append(key)
                    state["attempt_history"][-1]["status"] = "completed"; write_state(); generate_report()
                    for _ in range(int(contract["execution"]["cooldown_s"])):
                        if stop_path.exists(): stop_reason = "STOP marker"; break
                        time.sleep(1)
                    if stop_reason:
                        finish("user_stopped", stop_reason); return 143
        if len(set(state["completed"])) != expected_blocks:
            finish("evidence_error", "终态块数与合同不一致"); return 2
        finish("completed"); return 0
    except Exception as exc:
        terminate(); finish("execution_error", f"{type(exc).__name__}: {exc}"); raise
    finally:
        if fcntl is not None: fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


if __name__ == "__main__":
    raise SystemExit(main())
