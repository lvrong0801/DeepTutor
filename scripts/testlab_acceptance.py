#!/usr/bin/env python3
"""Record real model, worker and browser evidence apart from HTTP health.

The verbose/raw stream is already redacted by the worker collector. This wrapper
keeps bounded, structured outcomes and attempts only the current run's explicit
interrupt when a timeout is raised. It never borrows user tabs or changes the
extension's confirmation settings.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from typing import Any
import urllib.request

# A direct script invocation can receive a host-supplied PYTHONPATH containing
# only scripts/. Resolve source imports from this file before any application
# bootstrap import; configured venv packages are loaded in the child runtime.
_BOOTSTRAP_ROOT = Path(__file__).resolve().parent.parent
if str(_BOOTSTRAP_ROOT) not in sys.path:
    sys.path.insert(0, str(_BOOTSTRAP_ROOT))


def _reexec_in_project_runtime() -> None:
    """Match the API's interpreter when this script is run with system Python."""
    from deeptutor.runtime.source_python import (
        configure_source_runtime, source_python_command,
    )

    project_root = Path(__file__).resolve().parent.parent
    if os.environ.get("DEEPTUTOR_TESTLAB_ACCEPTANCE_READY") == "1":
        return
    env = dict(os.environ)
    configure_source_runtime(env, project_root)
    env["DEEPTUTOR_TESTLAB_ACCEPTANCE_READY"] = "1"
    command = source_python_command(
        project_root, [str(Path(__file__).resolve()), *sys.argv[1:]],
    )
    raise SystemExit(subprocess.run(
        command, cwd=project_root, env=env, check=False,
    ).returncode)



if __name__ == "__main__":
    _reexec_in_project_runtime()

try:
    from scripts import accept_browser_worker
except ModuleNotFoundError:
    # Direct execution imports the same source file under its script name.
    # All cancellation and worker state then live in this one module object.
    import accept_browser_worker

ROOT = Path(__file__).resolve().parent.parent
EVIDENCE = ROOT / "data" / "runtime-acceptance" / "latest.json"
VERSION = "testlab-runtime-acceptance/v1"


def health_checks() -> dict[str, bool]:
    checks = {}
    for name, port, path in (
        ("backend", 8200, "/health"), ("web", 3782, "/testlab/projects"),
        ("langgraph", 2026, "/ok"), ("worker_1", 2027, "/ok"), ("worker_2", 2028, "/ok"),
    ):
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(f"http://127.0.0.1:{port}{path}", timeout=5) as response:
                checks[name] = 200 <= response.status < 300
        except Exception:
            checks[name] = False
    return checks


def persist(payload: dict[str, Any]) -> None:
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    temporary = EVIDENCE.with_name(f".{EVIDENCE.name}.{threading.get_ident()}.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(EVIDENCE)


def acceptance_stage(exc: BaseException, has_run: bool) -> str:
    if not has_run:
        return "thread_or_run_creation"
    if isinstance(exc, AssertionError):
        return "worker_acceptance_contract"
    return "worker_execution"


def acceptance_error_message(outline: dict | None, exc: BaseException) -> str:
    """Expose a bounded browser-tool failure without changing the ready contract."""
    message = "真实浏览器业务契约未通过：" + str(
        (outline or {}).get("reason") or "请查看结构化失败证据",
    )
    errors = (outline or {}).get("errors")
    if isinstance(errors, list):
        tool_errors = [
            f"{item.get('tool_name') or 'browser tool'}: "
            f"{item.get('result') or item.get('error') or item.get('status') or 'unknown error'}"
            for item in errors[:2] if isinstance(item, dict)
        ]
        if tool_errors:
            message += "；底层错误：" + "；".join(tool_errors)
    if not isinstance(exc, AssertionError):
        return f"{type(exc).__name__}: {exc}"[:1500]
    return message[:1500]


def error_outline(exc: BaseException) -> dict | None:
    """Preserve the first real assertion, without copying all tool/event payloads."""
    if not isinstance(exc, AssertionError) or not exc.args:
        return None
    details = exc.args[0]
    if not isinstance(details, dict):
        return {"reason": str(exc)[:1000]}
    allowed = (
        "reason", "started", "stopped", "thread_id", "run_id", "execution_id",
        "run_status", "run_error", "dsh_error", "browser_acceptance_channel",
        "owner_exists_after", "cdp_port_after", "captured_tool_events", "errors",
    )
    return {key: details.get(key) for key in allowed if key in details}


def cancel_current_run(payload: dict[str, Any]) -> dict[str, Any]:
    tid, rid = payload.get("thread_id"), payload.get("run_id")
    if not tid or not rid:
        return {"requested": False, "status": "run_id_unavailable"}
    try:
        return accept_browser_worker.cancel_run(tid, rid)
    except Exception as exc:
        return {"requested": True, "status": "not_confirmed", "error": f"{type(exc).__name__}: {exc}"[:800]}


def main() -> int:
    global EVIDENCE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["dual"], default="dual")
    parser.add_argument(
        "--evidence-file", type=Path, default=None,
        help="独立证据文件；路径必须位于项目 data/runtime-acceptance 内，默认保留现有 latest.json 契约",
    )
    args = parser.parse_args()
    # New runs can retain an immutable original failure instead of replacing it.
    # The UI continues to read its established latest.json unless explicitly changed.
    evidence_root = (ROOT / "data" / "runtime-acceptance").resolve()
    destination = (
        ROOT / "data" / "runtime-acceptance" / "latest.json"
        if args.evidence_file is None else args.evidence_file
    )
    if destination.is_absolute():
        evidence_file = destination.resolve()
    else:
        evidence_file = (ROOT / destination).resolve()
    if not evidence_file.is_relative_to(evidence_root):
        parser.error("--evidence-file 必须位于项目 data/runtime-acceptance 目录内")
    # Bind the destination before creating any worker thread/run, including failures.
    EVIDENCE = evidence_file
    payload = {
        "schema_version": VERSION, "status": "running",
        "started_at": datetime.now(timezone.utc).isoformat(), "health": health_checks(),
        "model": accept_browser_worker.MODEL, "project_identifier": "PR-1",
        "browser_contract": "BrowserSkill primary; Playwright only for a real channel failure",
        "scope": "new LangGraph thread/run; Agent-owned tabs only; no user-tab borrowing",
        "interaction": "retain extension Automation confirmation; not modified",
        "cleanup": "stop only this run's BrowserSkill session and owned Chrome; retain redacted evidence",
    }
    persist(payload)
    original_post = accept_browser_worker.post
    original_persist = accept_browser_worker.persist_acceptance

    def record_ids(path: str, request: dict, timeout: int = 300) -> dict:
        response = original_post(path, request, timeout)
        if path == "/threads":
            payload["thread_id"] = response.get("thread_id")
        elif path.startswith("/threads/") and path.endswith("/runs"):
            payload["run_id"] = response.get("run_id")
        persist(payload)
        return response

    def record_evidence(safe: dict, mode: str, results: list[dict]) -> None:
        # Failure capture can arrive between allocating the run and its first
        # summary checkpoint. Preserve that same identity in both artifacts.
        for key in ("thread_id", "run_id"):
            if key in safe:
                payload[key] = safe[key]
        for key in (
            "execution_id", "dsh_session_id", "run_status", "run_error", "answer",
            "dsh_error", "dsh_terminal_reason", "dsh_diagnostics",
            "tool_calls", "tool_events", "captured_tool_events", "evidence_collection",
            "chrome_observations", "owner_exists_after", "cdp_port_after",
            "preexisting_chrome", "lazy_launch_verified", "browser_acceptance_channel",
            "browser_acceptance_note", "observation_stage_error",
            "evidence_collection_failure", "browser_contract_failure",
            "acceptance_assertion_failure", "observer_errors",
        ):
            if key in safe:
                payload[key] = safe[key]
        persist(payload)
        original_persist(safe, mode, results)
        payload["worker_evidence_file"] = safe.get("evidence_file", "")
        payload["browser_cleanup"] = {
            "owner_exists_after": safe.get("owner_exists_after"),
            "cdp_port_after": safe.get("cdp_port_after"),
            "owned_browser_released": not safe.get("owner_exists_after"),
        }

    accept_browser_worker.post = record_ids
    accept_browser_worker.persist_acceptance = record_evidence
    timed_out = False
    try:
        accept_browser_worker.run(args.mode)
    except BaseException as exc:
        timed_out = isinstance(exc, (TimeoutError,)) or "timed out" in str(exc).lower() or "超过" in str(exc)
        if timed_out:
            payload["cancellation"] = {
                **cancel_current_run(payload),
                "thread_id": payload.get("thread_id", ""),
                "run_id": payload.get("run_id", ""),
            }
        payload["status"] = "failed"
        payload["failure_stage"] = acceptance_stage(
            exc, bool(payload.get("run_id") or payload.get("thread_id")),
        )
        message = str(exc)
        outline = error_outline(exc)
        payload["error"] = acceptance_error_message(outline, exc)
        payload["failure"] = outline if outline is not None else {
            "type": type(exc).__name__, "message": message[:1500],
        }
        if timed_out:
            payload["cleanup"] = "已请求本次 run 中断；浏览器代理仅精确停止自己创建的会话，未停止共享 daemon"
    else:
        payload.update(status="passed", error="")
        for key in ("failure", "failure_stage", "error_detail"):
            payload.pop(key, None)
    finally:
        accept_browser_worker.post = original_post
        accept_browser_worker.persist_acceptance = original_persist
        payload["finished_at"] = datetime.now(timezone.utc).isoformat()
        persist(payload)
    print(f"RUNTIME_ACCEPTANCE {payload['status']}: {EVIDENCE}", flush=True)
    if payload["status"] == "failed":
        print(f"FAILURE {payload.get('failure_stage')}: {payload.get('error')}", flush=True)
    return 0 if payload["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
