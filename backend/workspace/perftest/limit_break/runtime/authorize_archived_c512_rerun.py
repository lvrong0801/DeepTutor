#!/usr/bin/env python3
"""Bind the user's exact c512 rerun authorization to its verified archive.

This authorizer never launches a model load. The outer queue calls it only after
its precheck has passed, under the DS queue lock. It retains the complete plan
and replaces only the single-tier rerun authorization with a fresh queue-issued
identity, the verified manifest identity and a dispatcher-specific token.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from archive_interrupted_exact_tier import ROOT, SID, validate_archive


def live_ds_queue(root: Path) -> dict:
    """只接受直接持有本根 DS 锁的父 limit_break_run.sh；PID 文本不是凭证。"""
    if os.name != "posix":
        raise RuntimeError("真实外层队列核验仅允许 Linux")
    queue_pid = os.environ.get("TIER_QUEUE_PID", "")
    if not queue_pid.isdigit() or int(queue_pid) != os.getppid() or int(queue_pid) <= 0:
        raise RuntimeError("授权/分发必须由持有锁的直接父外层队列调用")
    proc = Path("/proc") / queue_pid
    argv = proc.joinpath("cmdline").read_bytes().split(b"\0")
    args = [part.decode("utf-8", "strict") for part in argv if part]
    script = root.parent / "bin" / "limit_break_run.sh"
    plan_root = Path(os.environ["LIMIT_PLANS_ROOT"]).resolve()
    configured_root = Path(os.environ["LIMIT_RESULTS_ROOT"]).resolve()
    marker = os.environ.get("TIER_DISPATCH_RECEIPT", "")
    expected_marker = root / SID / ".c512.dispatcher.ready"
    if (len(args) < 3 or Path(args[1]).resolve() != script.resolve()
            or args[2] != "DS" or not script.is_file()
            or configured_root != root
            or not marker or Path(marker).resolve() != expected_marker):
        raise RuntimeError("父进程不是本结果根的 DS 极限测试队列")
    fields = proc.joinpath("stat").read_text(encoding="ascii").rsplit(") ", 1)[1].split()
    lock = root / ".queue.DS.lock"
    import fcntl
    with lock.open("a+") as probe:
        try:
            fcntl.flock(probe.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            pass
        else:
            fcntl.flock(probe.fileno(), fcntl.LOCK_UN)
            raise RuntimeError("父队列未实际持有 DS 队列锁，拒绝签发")
    return {"queue_pid": int(queue_pid), "queue_ppid": int(fields[1]),
            "queue_start_ticks": int(fields[19]),
            "queue_root_realpath": str(root),
            "queue_plan_path": str(plan_root / "DS" / (SID + ".json")),
            "queue_env_marker": str(expected_marker),
            "queue_script_sha256": hashlib.sha256(script.read_bytes()).hexdigest()}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("plan", type=Path)
    parser.add_argument("root", type=Path)
    parser.add_argument("--issue-queue-plan", action="store_true")
    args = parser.parse_args()
    if not args.issue_queue_plan:
        parser.error("--issue-queue-plan is required")
    root = args.root.resolve()
    if root != ROOT:
        raise RuntimeError("真实归档重跑授权仅允许既定 DS 结果根")
    queue = live_ds_queue(root)
    path = args.plan.resolve()
    plan = json.loads(path.read_text(encoding="utf-8"))
    assert plan["sid"] == SID and plan.get("runner") == "sweep"
    assert plan.get("form") == "dataset" and plan.get("model") == "Deepseek-V4.1-Flash"
    assert plan.get("tiers") == [16, 64, 256, 384, 512, 640, 768, 896, 1024]
    assert plan.get("duration") == 1980 and plan.get("discard_s") == 180 and plan.get("measure_s") == 1800
    assert Path(plan["outputs_dir"]).resolve() == root
    before = plan.get("rerun_evidence")
    assert before and before.get("authorized_by_user") is True
    assert before.get("scope") == "this_exact_tier_only"
    assert before.get("authorization_scope") == "this_exact_tier_only"
    assert before.get("authorized_target_sid") == SID and before.get("authorized_dataset") == SID
    assert before.get("authorized_concurrency") == 512 and before.get("duration") == 1980
    assert before.get("prior_sqlite_archived_verified") is True
    relative = str(before.get("manifest") or "")
    manifest = root / relative
    if (not relative.startswith("evidence_archive/") or ".." in Path(relative).parts
            or not validate_archive(manifest)):
        raise RuntimeError("签发前真实归档清单必须是已验收的 c512 原件")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    for key, manifest_key in (("manifest_path", "manifest"),
                              ("manifest_sha256", None), ("archive_artifact_sha256", None),
                              ("manifest_sid", "sid"),
                              ("manifest_concurrency", "concurrency"),
                              ("manifest_queue_returncode", "queue_returncode")):
        expected = digest if manifest_key is None else (relative if key == "manifest_path" else data[manifest_key])
        if before.get(key) != expected:
            raise RuntimeError("预检授权未绑定当前真实归档清单，拒绝更换依据")
    # 计划只能位于外层脚本声明的计划库；禁止对其它文件执行授权改写。
    expected_plan = Path(queue["queue_plan_path"]).resolve()
    if path.parent.resolve() != expected_plan.parent or path.name != SID + ".json":
        raise RuntimeError(f"授权仅可签署外层 DS 入库计划: actual={path}, "
                           f"expected={expected_plan}, parent={path.parent.resolve()}")
    before.pop("execution_token", None)
    if before.get("authorization_basis") != "user_explicit_rerun_2026-11-19":
        raise RuntimeError("缺保留的用户明确重跑 basis，不能由中间签发记录代替")
    for key, value in queue.items():
        if key in before and before[key] != value:
            raise RuntimeError("外层队列身份与本次持锁进程不一致")
    registry = root / SID / "c512.dispatch_rerun.json"
    if registry.is_file():
        raise RuntimeError("已有重跑分发登记，禁止签发重复负载；先独立验收其真实结果")
    previous = root / SID / "c512.dispatch.json"
    if previous.is_file():
        raise RuntimeError("已有本档执行登记，不能靠重新签发覆盖异常残留")
    # 微秒 UTC 提供可回读的高精度 run_id，不用秒级时间伪替代父队列身份。
    now = datetime.now(timezone.utc)
    run_id = ("ds-c512-rerun-" + now.strftime("%Y%m%dT%H%M%S")
              + f"{now.microsecond:06d}-{os.getpid()}-{queue['queue_start_ticks']}")
    if re.fullmatch(r"ds-c512-rerun-[0-9]{8}T[0-9]{12}-[0-9]+-[0-9]+", run_id) is None:
        raise RuntimeError("签发器生成的 run_id 不符合日期/秒微秒/PID/队列代次合同")
    token = f"archive-rerun-v1:512:{SID}:{run_id}:{digest}"
    issued = dict(before, manifest_sha256=digest, manifest_path=relative,
                  archive_artifact_sha256=digest, manifest_sid=data["sid"],
                  manifest_concurrency=data["concurrency"],
                  manifest_queue_returncode=data["queue_returncode"],
                  authorized_by_user=True, scope="this_exact_tier_only",
                  authorization_scope="this_exact_tier_only",
                  authorized_target_sid=SID, authorized_dataset=SID,
                  authorized_concurrency=512, duration=1980,
                  prior_sqlite_archived_verified=True, manifest=relative,
                  **queue, execution_token=token)
    plan["run_id"] = run_id
    plan["rerun_evidence"] = issued
    pending = path.with_name(path.name + ".pending")
    if pending.exists():
        raise RuntimeError("计划待定文件已存在，拒绝覆盖未知版本")
    pending.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(pending, path)
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["tiers"] == plan["tiers"] and stored["outputs_dir"] == plan["outputs_dir"]
    assert stored["rerun_evidence"] == issued and stored["run_id"] == run_id
    print(json.dumps({"issued": True, "plan": str(path), "run_id": run_id,
                      "sid": SID, "concurrency": 512, "manifest": relative,
                      "manifest_sha256": digest, "tiers_preserved": plan["tiers"],
                      "model_launched": False}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
