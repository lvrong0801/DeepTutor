"""Preserve only the approved interrupted DS c512 by verified same-device renames.

No SQLite is deleted, copied, hard-linked or rewritten. The inactive worker and
its own execution log are moved atomically; the multi-tier queue log remains at
its original path with its SHA recorded, and only its exact tier excerpt enters
the archive. A separate, owner-provided kernel journal fragment is required.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path, PurePosixPath

SID = "S-DS-WATER_DS-LIMIT"
SCHEMA = "interrupted-tier-evidence-rename-v1"
CHECK = "sha256-stat-readback-v1"
QUEUE_RC = 247
REQUIRED_WINDOW = 1980
ROOT = Path("/root/perftest/all_v2/results_limit_break_20261117")


def sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def identity(path: Path) -> dict:
    st = path.stat()
    return {"bytes": st.st_size, "inode": st.st_ino, "device": st.st_dev}


def validate_archive(manifest_path: Path, expected_sid: str = SID,
                     expected_conc: int = 512, allow_fixture: bool = False) -> bool:
    """Re-read every retained identity; no acceptance from a manifest flag alone."""
    path = manifest_path.resolve()
    if (path.name != "archive_manifest.json"
            or expected_sid != SID or expected_conc != 512):
        return False
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if (manifest.get("schema") != SCHEMA
            or manifest.get("verification") != CHECK
            or manifest.get("sid") != SID
            or manifest.get("concurrency") != 512
            or manifest.get("original_result_status") != "interrupted_not_completed"
            or manifest.get("missing_original_worker_provenance") is not True
            or manifest.get("replacement_requires_full_window_seconds") != REQUIRED_WINDOW
            or manifest.get("queue_returncode") != QUEUE_RC
            or not manifest.get("original_files")
            or not manifest.get("oom_kernel_evidence")
            or Path(manifest.get("root", "")) != path.parents[2]
            or path.parent.parent.name != "evidence_archive"):
        return False
    for key in ("execution_log", "progress_log", "oom_kernel_evidence"):
        row = manifest.get(key) or {}
        archived = path.parent / str(row.get("archived_path", ""))
        if (archived.parent != path.parent or not archived.is_file()
                or identity(archived) != row.get("archive_stat")
                or sha(archived) != row.get("sha256")):
            return False
    progress_source = Path(str(manifest["progress_log"].get("source_path", "")))
    # Once archived, the immutable progress excerpt is the evidence. The shared
    # live log must remain free for later tiers, so its mutability cannot make
    # a previously verified archive invalid (nor can a path on another host).
    if (progress_source.parent != path.parents[2]
            or progress_source.name != "_takeover_progress_DS.log"
            or manifest["progress_log"].get("excerpt_only") is not True
            or manifest["progress_log"].get("tier_lines") != 3):
        return False
    if not allow_fixture and (
            path.parents[2] != ROOT
            or manifest.get("missing_original_worker_provenance") is not True):
        return False
    # Executed log is a file in the archive, not a re-resolved source glob.
    if manifest["execution_log"]["archived_path"] != "original-execution_log.log":
        return False
    for row in manifest["original_files"]:
        original = PurePosixPath(str(row.get("original_path", "")))
        archived_relative = PurePosixPath(str(row.get("archived_path", "")))
        archived = path.parent.joinpath(*archived_relative.parts)
        if (original.is_absolute() or ".." in original.parts
                or archived_relative.is_absolute() or ".." in archived_relative.parts
                or not archived.is_file()
                or identity(archived) != row.get("original_stat")
                or sha(archived) != row.get("sha256")):
            return False
    # 精确校验 worker-relative POSIX 两段路径，避免依赖平台相关的 glob 语义。
    db_rows = []
    for row in manifest["original_files"]:
        relative = PurePosixPath(row["original_path"])
        if (len(relative.parts) == 2
                and relative.parts[0].startswith("parallel_")
                and relative.parts[1] == "benchmark_data.db"):
            db_rows.append(row)
    return len(db_rows) == 1


def tier_log(root: Path, name: str) -> Path:
    return root / "evidence_archive" / f"{SID}_c512_20261118_rc{QUEUE_RC}" / name


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--sid", required=True)
    parser.add_argument("--conc", type=int, required=True)
    parser.add_argument("--kernel-evidence", type=Path, required=True)
    args = parser.parse_args()
    if os.name != "posix" or os.geteuid() != 0:
        raise RuntimeError("本档归档必须由 Linux root 经核验执行")
    if args.sid != SID or args.conc != 512:
        raise RuntimeError("只保留获核准的 DS 数据集 c512，禁止扩展到其他档")
    root = args.root.resolve()
    if root != ROOT:
        raise RuntimeError("归档器只允许既定 DS 结果根；隔离夹具应使用独立测试实现")
    tier = (root / args.sid).resolve()
    archive = root / "evidence_archive" / f"{args.sid}_c{args.conc}_20261118_rc{QUEUE_RC}"
    if archive.exists() or not tier.is_dir() or not (tier / "logs").is_dir():
        raise RuntimeError("归档存在或原结果/日志缺失，拒绝覆盖")
    kernel_path = args.kernel_evidence.resolve()
    if not kernel_path.is_file() or kernel_path.is_relative_to(root):
        raise RuntimeError("须独立于结果根保存实际的 kernel/journal 原始证据片段")
    kernel = kernel_path.read_bytes()
    if (b"Out of memory: Killed process 2284627 (python)" not in kernel
            or b"anon-rss:7029664kB" not in kernel
            or not re.search(rb"2026-11-19T03:33:49(?:[.,]\d+)?\+0800", kernel)):
        raise RuntimeError("kernel 原证据缺原 OOM、时间或 anon-rss，拒绝归档")
    with (root / ".queue.DS.lock").open("a+") as queue_lock:
        fcntl.flock(queue_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                cmd = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
            except OSError:
                continue
            # Does not match these Python strings; only an actual process argv.
            if any(re.search(pattern, cmd) for pattern in
                   (r"(^|/)run_tier\.py( |$)", r"(^|/)tier_runner\.py( |$)",
                    r"(^|/)limit_break_run\.sh( |$)")):
                raise RuntimeError("仍活动中的原始分发、worker 或外层，拒绝归档")
        execution_logs = sorted((tier / "logs").glob("c512_*.log"))
        sources = {
            "worker": tier / "evalscope" / f"{args.sid}-c{args.conc}.k0",
            "execution_log": execution_logs[0] if len(execution_logs) == 1 else None,
        }
        if (sources["execution_log"] is None or not sources["worker"].is_dir()
                or len(list(sources["worker"].glob("parallel_*/benchmark_data.db"))) != 1):
            raise RuntimeError("原 worker、唯一执行日志或原 SQLite 未确认")
        progress_path = root / "_takeover_progress_DS.log"
        progress = progress_path.read_text(encoding="utf-8", errors="strict")
        prefix = r"\[(?:\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] "
        matches = {
            "start": re.findall(rf"^{prefix}run {args.sid} c512 start$", progress, re.M),
            "done": re.findall(rf"^{prefix}run {args.sid} c512 done rc={QUEUE_RC} wall=15829s$", progress, re.M),
            "stop": re.findall(rf"^{prefix}STOP {args.sid} c512 rc={QUEUE_RC}.*$", progress, re.M),
        }
        if any(len(found) != 1 for found in matches.values()):
            raise RuntimeError("共享原队列日志内本档 rc247 记录不唯一")
        progress_excerpt = "\n".join(row for found in matches.values() for row in found) + "\n"
        raw_log = sources["execution_log"].read_text(encoding="utf-8", errors="strict")
        if ("conc=512 number=3041280 duration=1980s" not in raw_log
                or "[tier-context] event=start " in raw_log
                or "raw_sqlite=" in raw_log):
            raise RuntimeError("原执行参数或历史 worker 证据状态与预期不符")
        archive.mkdir(parents=True)
        oom_path = archive / "oom-kernel-evidence.txt"
        oom_path.write_bytes(kernel)
        oom_path.chmod(0o444)
        progress_archive = archive / "original-progress_log.log"
        progress_archive.write_text(progress_excerpt, encoding="utf-8")
        progress_archive.chmod(0o444)
        manifest = {
            "schema": SCHEMA, "verification": CHECK,
            "root": str(root), "sid": args.sid, "concurrency": args.conc,
            "original_result_status": "interrupted_not_completed",
            "missing_original_worker_provenance": True,
            "replacement_requires_full_window_seconds": REQUIRED_WINDOW,
            "queue_returncode": QUEUE_RC,
            # Never persist a local log path: validation is of archived bytes,
            # not a spuriously reachable same-named file on another machine.
            "kernel_evidence_source_name": kernel_path.name,
            "oom_kernel_evidence": {
                "archived_path": oom_path.name,
                "sha256": sha(oom_path), "archive_stat": identity(oom_path),
                "source_sha256": sha(kernel_path), "source_size": kernel_path.stat().st_size,
            },
            "progress_log": {
                "source_path": str(progress_path), "source_sha256": sha(progress_path),
                "source_size": progress_path.stat().st_size,
                "excerpt_only": True, "tier_lines": len(progress_excerpt.splitlines()),
                "archived_path": progress_archive.name,
                "sha256": sha(progress_archive), "archive_stat": identity(progress_archive),
            },
            "original_files": [], "execution_log": None,
        }
        for key, source in sources.items():
            archive_path = archive / ("original-worker" if key == "worker" else "original-execution_log.log")
            files = sorted(p for p in source.rglob("*") if p.is_file()) if source.is_dir() else [source]
            rows = [{"original_path": str(f.relative_to(source)),
                     "original_stat": identity(f), "sha256": sha(f),
                     "archived_path": str((archive_path / f.relative_to(source)).relative_to(archive))}
                    for f in files]
            if source.stat().st_dev != archive.stat().st_dev:
                raise RuntimeError("归档必须与原现场同一设备，禁止为复制避开空间预算")
            os.rename(source, archive_path)
            for row in rows:
                retained = archive / row["archived_path"]
                if identity(retained) != row["original_stat"] or sha(retained) != row["sha256"]:
                    raise RuntimeError(f"原子改名后内容 SHA/stat 不一致: {retained}")
                retained.chmod(0o444)
            if key == "worker":
                manifest["original_files"] = rows
                manifest["original_worker_path"] = str(source)
            else:
                manifest[key] = {
                    "source_path": str(source), "source_sha256": rows[0]["sha256"],
                    "archived_path": archive_path.name,
                    "sha256": sha(archive_path), "archive_stat": identity(archive_path),
                }
        path = archive / "archive_manifest.json"
        temp = archive / ".archive_manifest.pending"
        temp.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(temp, path)
        if not validate_archive(path):
            raise RuntimeError("归档清单落盘回读失败，保留全部文件，不得重跑")
        for parent in archive.joinpath("original-worker").rglob("*"):
            if parent.is_dir():
                parent.chmod(0o555)
        print(json.dumps({"archive": str(path), "verified": True,
                          "result_status": "interrupted_not_completed"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
