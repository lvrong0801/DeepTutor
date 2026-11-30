"""Android Vitest/Midscene 原子执行，公开父运行由 android_operation 编排。"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from deeptutor.testlab_backend.config.minio_client import MinIOClient
from deeptutor.testlab_backend.config.settings import settings

from . import web_case_runner


SCRIPT_SUFFIXES = (".ts", ".tsx", ".js", ".mjs")


def workspace_root() -> Path:
    root = Path(settings.android_workspace_root)
    if not root.is_absolute():
        # 服务从仓库根或 backend/ 启动时必须指向同一工作区。
        root = Path(__file__).resolve().parents[3] / root
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def report_root(project_identifier: str, identifier: str) -> Path:
    return workspace_root() / "reports" / project_identifier / identifier


def resolve_report(path_value: str | None) -> Path | None:
    if not path_value:
        return None
    candidate = (workspace_root() / path_value).resolve()
    if candidate.is_relative_to(workspace_root()) and candidate.is_file():
        return candidate
    return None


def _cases(suites: list[dict], parent: str = "") -> list[dict[str, Any]]:
    """Playwright 形状与 Vitest 单 suite JSON 均保留真实逐用例结果。"""
    items = []
    for suite in suites or []:
        title = " / ".join(str(x) for x in (parent, suite.get("title")) if x)
        for test in suite.get("tests") or []:
            if not test:
                continue
            outcome = str(test.get("state") or test.get("status") or "failed").lower()
            status = "passed" if outcome in ("passed", "pass", "ok") else "skipped" if outcome in ("pending", "skipped") else "failed"
            items.append({
                "name": " / ".join(x for x in (title, test.get("name") or test.get("title")) if x),
                "status": status,
                "duration_ms": int(test.get("duration") or 0),
                "message": str(test.get("message") or ""),
            })
        items.extend(_cases(suite.get("suites") or [], title))
    return items


def _vitest_cases(payload: dict) -> list[dict[str, Any]]:
    result = []
    for suite in payload.get("testResults") or []:
        for test in suite.get("assertionResults") or suite.get("tests") or []:
            status = {"passed": "passed", "pending": "skipped", "todo": "skipped"}.get(test.get("status"), "failed")
            result.append({
                "name": test.get("fullName") or test.get("title") or test.get("name") or Path(suite.get("name", "")).name,
                "status": status,
                "duration_ms": int(test.get("duration") or 0),
                "message": "\n".join(str(x) for x in test.get("failureMessages") or []),
            })
    return result


async def execute_android_script(script_path: str, project_identifier: str, identifier: str,
                                 *, device_id: str | None = None, timeout_seconds: int = 300,
                                 store_attachment: bool = False) -> dict[str, Any]:
    """每个调用只在本次 identifier 目录读报告；完全禁止扫取其他运行最新产物。"""
    if timeout_seconds < 1:
        raise ValueError("Android 执行超时必须为正整数")
    root = workspace_root()
    source = Path(script_path)
    # 原子执行目录不是公开报告目录；父运行汇总发布后归档到其专属目录。
    output = root / "runtime" / project_identifier / identifier
    output.mkdir(parents=True, exist_ok=True)
    local_script = output / (source.name if source.suffix.lower() in SCRIPT_SUFFIXES else "scenario.spec.ts")
    if source.suffix.lower() not in SCRIPT_SUFFIXES:
        raise ValueError("Android 执行脚本仅支持 TypeScript/JavaScript")
    if script_path.startswith(("tests/", "runtime/")):
        candidate = (root / source).resolve()
        if not candidate.is_file() or not candidate.is_relative_to(root):
            raise ValueError("本地 Android 脚本必须属于工作区 tests 或 runtime 目录")
        content = candidate.read_bytes()
    else:
        if source.is_absolute():
            raise ValueError("外部绝对路径不可作为 Android 脚本")
        # 默认从场景绑定的 MinIO 附件对象读取，禁止把任意服务器文件当脚本执行。
        content = await asyncio.to_thread(MinIOClient.download_file, script_path)
    local_script.write_bytes(content)
    from deeptutor.testlab_backend.services.midscene_service import midscene_env
    from deeptutor.testlab_backend.services.web_test_service import _ensure_node_in_path, _get_npx_cmd

    env = _ensure_node_in_path({**os.environ, **midscene_env(), "CI": "1"})
    if device_id:
        env["MIDSCENE_ANDROID_DEVICE_ID"] = device_id
    env.update({
        "ANDROID_TEST_REPORT_DIR": str(output),
        "MIDSCENE_REPORT_DIR": str(output),
        "TEMP": str(output), "TMP": str(output), "TMPDIR": str(output),
        "PYTHONUNBUFFERED": "1",
    })
    cancel = threading.Event()
    current = asyncio.current_task()
    callback = lambda _task: cancel.set()
    if current is not None:
        current.add_done_callback(callback)
    started = datetime.now(timezone.utc)
    try:
        thread = asyncio.create_task(asyncio.to_thread(
            web_case_runner._run_pytest_process,
            [*_get_npx_cmd(), "vitest", "run", str(local_script.relative_to(root)),
             "--reporter=verbose", "--reporter=json", f"--outputFile={output / 'vitest-results.json'}"],
            # 从真实 Android 依赖根执行，让脚本 import @midscene/android 时按 Node 父目录查找。
            # --root 仅限定用例/依赖发现；--outputFile 和传入的 cwd 仍隔离每次结果。
            cwd=root, env=env, temp_dir=output, timeout=timeout_seconds, cancel=cancel,
        ))
        try:
            returncode, timed_out = await asyncio.shield(thread)
        except asyncio.CancelledError:
            cancel.set()
            await asyncio.shield(thread)
            raise
    finally:
        if current is not None:
            current.remove_done_callback(callback)
    file = output / "vitest-results.json"
    try:
        payload = json.loads(file.read_text(encoding="utf-8")) if file.is_file() else {}
    except (OSError, json.JSONDecodeError):
        payload = {}
    cases = _vitest_cases(payload) or _cases(payload.get("suites") or [])
    # 以实际逐用例清单为唯一计数来源。重名是合法用例，绝不能通过名称或内容去重。
    counters = len(cases)
    passed = sum(case["status"] == "passed" for case in cases)
    failed = sum(case["status"] == "failed" for case in cases)
    skipped = sum(case["status"] == "skipped" for case in cases)
    if cases and payload.get("numTotalTests") is not None:
        try:
            reporter_total = int(payload["numTotalTests"])
        except (TypeError, ValueError):
            reporter_total = -1
        if reporter_total != counters:
            diagnostic = f"Vitest 汇总数量 {reporter_total} 与用例明细 {counters} 不一致"
            for case in cases:
                if case["status"] == "passed":
                    case["status"] = "failed"
                    case["message"] = "\n".join(filter(None, [case.get("message"), diagnostic]))
            passed = sum(case["status"] == "passed" for case in cases)
            failed = sum(case["status"] == "failed" for case in cases)
            skipped = sum(case["status"] == "skipped" for case in cases)
    # 空结果、损坏 JSON 与无真实用例都必须有对应的失败明细，供 HTML/JUnit 解释。
    if not cases:
        message = "Vitest 未生成可解析的用例结果；请检查 reporter 输出和执行日志"
        cases = [{"name": identifier, "status": "failed", "duration_ms": 0, "message": message}]
        counters, passed, failed, skipped = 1, 0, 1, 0
    duration = int((datetime.now(timezone.utc) - started).total_seconds() * 1000)
    log = (output / "pytest-output.log").read_bytes()[-16000:] if (output / "pytest-output.log").is_file() else b""
    text = log.decode("utf-8", errors="replace")
    generated = sorted((p for p in output.rglob("*.html") if p.is_file()), key=lambda p: p.stat().st_mtime, reverse=True)
    attachment_path = None
    artifact_message = None
    if store_attachment and generated:
        from deeptutor.testlab_backend.agents.android.tools.artifact_tools import save_android_test_report
        artifact_message = await save_android_test_report.ainvoke({
            "project_identifier": project_identifier, "report_path": str(generated[0]),
            "file_name": generated[0].name,
        })
    status = "failed" if timed_out or returncode != 0 or failed or not cases else "completed"
    if "SKIPPED" in text.upper() and "DLL" in text.upper() or "junit" in text and "not found" in text:
        status = "failed"
    return {
        "identifier": identifier, "status": status, "duration_ms": duration,
        "passed": passed, "failed": failed, "skipped": skipped, "total": counters,
        "cases": cases, "case_details": cases, "returncode": returncode, "timed_out": timed_out,
        "output_text": text[-3000:], "error_message": (
            text[-3000:] or next((c["message"] for c in cases if c.get("message")), "Android 用例执行失败")
            if status == "failed" else None
        ),
        "report_path": generated[0].relative_to(root).as_posix() if generated else None,
        "attachment_path": artifact_message,
        "_report_dir": str(output),
    }
