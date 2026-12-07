#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""京东20场景自治总入口：持久状态、隔离attempt、恢复、停止和终态报告。"""
from __future__ import annotations

import argparse
try:
    import fcntl
except ImportError:  # Windows仅运行无网络合成回归；正式Linux队列必须有fcntl锁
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
STATE_PATH = HERE / "run_state.json"
STOP_PATH = HERE / "STOP"
LOCK_PATH = HERE / ".queue.lock"


def now():
    return datetime.now(timezone.utc).isoformat()


def atomic_json(path: Path, data):
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def write_state(data):
    data["heartbeat_at"] = now()
    atomic_json(STATE_PATH, data)


def terminate_process(proc):
    if proc and proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def verify_completed(analysis_path: Path):
    if not analysis_path.exists():
        return False
    try:
        data = json.loads(analysis_path.read_text(encoding="utf-8"))
        if data.get("analysis_status") != "completed":
            return False
        from jd_baseline import sha256_file
        evidence = data["evidence"]
        return (sha256_file(evidence["result_json"]) == evidence["result_json_sha256"] and
                sha256_file(evidence["sqlite"]) == evidence["sqlite_sha256"])
    except Exception:
        return False


def generate_report():
    result = subprocess.run([sys.executable, str(HERE / "lib" / "report.py"), "--root", str(HERE)],
                            cwd=HERE, capture_output=True, text=True)
    (HERE / "logs").mkdir(exist_ok=True)
    (HERE / "logs" / "report.log").write_text(result.stdout + "\n" + result.stderr, encoding="utf-8")
    return result.returncode


def finish(state, terminal, detail=None):
    state["status"] = terminal
    state["finished_at"] = now()
    state["current_scenario"] = None
    state["child_pid"] = None
    state["child_pgid"] = None
    if detail:
        state["terminal_detail"] = str(detail)[:3000]
    write_state(state)
    report_rc = generate_report()
    atomic_json(HERE / "queue.ended.json", {"run_id": state["run_id"], "terminal_state": terminal,
                                            "finished_at": state["finished_at"], "report_rc": report_rc,
                                            "detail": state.get("terminal_detail")})


def main():
    global HERE, STATE_PATH, STOP_PATH, LOCK_PATH
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=str(HERE))
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    HERE = Path(args.root).resolve()
    sys.path.insert(0, str(HERE / "lib"))
    STATE_PATH = HERE / "run_state.json"
    STOP_PATH = HERE / "STOP"
    LOCK_PATH = HERE / ".queue.lock"
    if STOP_PATH.exists():
        raise SystemExit("STOP标记存在，拒绝重启；保留现场并由用户明确处理后续安排")
    contract = json.loads((HERE / "run_contract.json").read_text(encoding="utf-8"))
    synthetic = contract.get("execution", {}).get("mode") == "synthetic"
    if synthetic:
        if os.environ.get("JD_SYNTHETIC_TEST") != "1":
            raise SystemExit("合成隔离回归需显式JD_SYNTHETIC_TEST=1")
    elif os.environ.get("JD_RUN_REMOTE") != "1":
        raise SystemExit("正式队列只允许在压测机执行，需JD_RUN_REMOTE=1")
    state = None
    if STATE_PATH.exists():
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if state.get("run_id") != contract["run_id"]:
            raise SystemExit("run_state与合同run_id不一致")
        if not args.resume:
            raise SystemExit("运行状态已存在；仅允许通过--resume从合法恢复点续跑")
        child_pid = state.get("child_pid")
        if state.get("status") == "running" and child_pid:
            try:
                cmdline = Path(f"/proc/{child_pid}/cmdline").read_bytes().decode("utf-8", "replace")
                if cmdline:
                    raise SystemExit(f"检测到遗留worker仍存活 pid={child_pid}，拒绝重复发车: {cmdline[:200]}")
            except FileNotFoundError:
                pass
    elif args.resume:
        raise SystemExit("无既有状态，不能--resume")

    lock_file = open(LOCK_PATH, "a+")
    if fcntl is None and not synthetic:
        raise SystemExit("非Linux环境不能运行正式队列")
    if fcntl is not None:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("已有京东队列持有锁，拒绝重复启动")
    lock_file.seek(0)
    lock_file.truncate()
    lock_file.write(str(os.getpid()))
    lock_file.flush()

    current_proc = None
    stop_reason = None

    def on_signal(signum, frame):
        nonlocal stop_reason
        stop_reason = f"signal_{signum}"
        terminate_process(current_proc)

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    try:
        if state is None:
            state = {"schema_version": 1, "run_id": contract["run_id"], "status": "preparing",
                     "pid": os.getpid(), "started_at": now(), "completed": [], "attempt_history": []}
        state.update({"status": "preparing", "pid": os.getpid(), "finished_at": None,
                      "terminal_detail": None, "current_scenario": None,
                      "child_pid": None, "child_pgid": None})
        write_state(state)
        if synthetic:
            prepared = json.loads((HERE / "prepared.ok").read_text(encoding="utf-8"))
        else:
            prepare = subprocess.run([sys.executable, str(HERE / "prepare_prompts.py"), "--root", str(HERE)],
                                     cwd=HERE, env=dict(os.environ, JD_RUN_REMOTE="1"))
            if prepare.returncode != 0:
                finish(state, "execution_error", f"prepare_prompts rc={prepare.returncode}")
                return prepare.returncode or 1
            prepared = json.loads((HERE / "prepared.ok").read_text(encoding="utf-8"))
        if len(prepared.get("datasets", [])) != len(contract["scenarios"]):
            finish(state, "evidence_error", "prepared.ok数据集数量不符")
            return 2
        from jd_baseline import sha256_file
        if prepared.get("contract_sha256") != sha256_file(HERE / "run_contract.json"):
            finish(state, "evidence_error", "prepared合同SHA与当前合同不一致")
            return 2
        for item in prepared["datasets"]:
            sid = item["scenario_id"]
            prompt = HERE / "scenarios" / sid / "data" / "prompts.txt"
            if sha256_file(prompt) != item["sha256"]:
                finish(state, "evidence_error", f"数据集SHA漂移: {sid}")
                return 2

        state["status"] = "running"
        write_state(state)
        for scene in contract["scenarios"]:
            sid = scene["scenario_id"]
            scenario_dir = HERE / "scenarios" / sid
            existing = sorted(scenario_dir.glob("attempts/attempt-*/analysis.json"))
            if any(verify_completed(path) for path in reversed(existing)):
                if sid not in state["completed"]:
                    state["completed"].append(sid)
                    write_state(state)
                print(f"[queue] skip {sid}: completed evidence verified", flush=True)
                continue
            attempt_id = f"attempt-{len(list(scenario_dir.glob('attempts/attempt-*'))) + 1:04d}"
            (scenario_dir / "logs").mkdir(parents=True, exist_ok=True)
            log_path = scenario_dir / "logs" / f"{attempt_id}.worker.log"
            state.update({"current_scenario": sid, "current_attempt": attempt_id,
                          "current_started_at": now(), "child_pid": None, "child_pgid": None})
            state["attempt_history"].append({"scenario_id": sid, "attempt_id": attempt_id,
                                             "started_at": state["current_started_at"]})
            write_state(state)
            with open(log_path, "w", encoding="utf-8") as log:
                proc = subprocess.Popen([sys.executable, str(scenario_dir / "run.py"),
                                         "--attempt-id", attempt_id], cwd=scenario_dir,
                                        stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
                current_proc = proc
                state.update({"child_pid": proc.pid, "child_pgid": proc.pid})
                write_state(state)
                started = time.monotonic()
                while proc.poll() is None:
                    if STOP_PATH.exists() and stop_reason is None:
                        stop_reason = "STOP marker"
                        terminate_process(proc)
                    if time.monotonic() - started > int(contract["execution"]["max_scenario_seconds"]):
                        stop_reason = "scenario hard timeout"
                        terminate_process(proc)
                    write_state(state)
                    time.sleep(1)
                rc = proc.wait()
                current_proc = None
                state["child_pid"] = None
                state["child_pgid"] = None
                write_state(state)
            state["attempt_history"][-1].update({"rc": rc, "finished_at": now()})
            if stop_reason:
                terminal = "user_stopped" if stop_reason in ("STOP marker", "signal_15", "signal_2") else "execution_error"
                finish(state, terminal, f"{sid}/{attempt_id}: {stop_reason}, worker rc={rc}")
                return 143 if terminal == "user_stopped" else 1
            if rc != 0:
                finish(state, "execution_error", f"{sid}/{attempt_id}: worker rc={rc}; log={log_path}")
                return rc or 1
            analysis_log = scenario_dir / "logs" / f"{attempt_id}.analysis.log"
            with open(analysis_log, "w", encoding="utf-8") as log:
                analyzed = subprocess.run([sys.executable, str(HERE / "lib" / "analyze.py"),
                                           str(scenario_dir / "attempts" / attempt_id)],
                                          cwd=HERE, stdout=log, stderr=subprocess.STDOUT)
            if analyzed.returncode != 0:
                finish(state, "evidence_error", f"{sid}/{attempt_id}: analyze rc={analyzed.returncode}; log={analysis_log}")
                return 2
            analysis_path = scenario_dir / "attempts" / attempt_id / "analysis.json"
            if not verify_completed(analysis_path):
                finish(state, "evidence_error", f"{sid}/{attempt_id}: analysis/SHA验证失败")
                return 2
            state["completed"].append(sid)
            state["attempt_history"][-1]["status"] = "completed"
            write_state(state)
            generate_report()
            for _ in range(int(contract["execution"]["cooldown_s"])):
                if STOP_PATH.exists():
                    stop_reason = "STOP marker"
                    break
                time.sleep(1)
            if stop_reason:
                finish(state, "user_stopped", stop_reason)
                return 143
        if len(set(state["completed"])) != len(contract["scenarios"]):
            finish(state, "evidence_error", "终态场景数与合同不一致")
            return 2
        finish(state, "completed")
        return 0
    except Exception as exc:
        if current_proc:
            terminate_process(current_proc)
        finish(state, "execution_error", f"{type(exc).__name__}: {exc}")
        raise
    finally:
        try:
            if fcntl is not None:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        finally:
            lock_file.close()


if __name__ == "__main__":
    raise SystemExit(main())
