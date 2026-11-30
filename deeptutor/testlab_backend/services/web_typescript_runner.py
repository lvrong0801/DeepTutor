"""存量 Web TypeScript 套件的原子执行；公开运行由聚合服务统一登记。"""

import asyncio
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from deeptutor.testlab_backend.config.minio_client import MinIOClient
from deeptutor.testlab_backend.services import web_case_runner
from deeptutor.testlab_backend.services.allure_report import run_results_dir
from deeptutor.testlab_backend.services.webtest_workspace import webtest_root


def _cases(suites: list[dict], parent: str = "") -> list[dict[str, Any]]:
    result = []
    for suite in suites or []:
        title = " / ".join(x for x in (parent, suite.get("title")) if x)
        for spec in suite.get("specs") or []:
            tests = spec.get("tests") or []
            outcomes = [r.get("status") for t in tests for r in t.get("results") or []]
            status = ("failed" if any(x in ("failed", "timedOut", "interrupted") for x in outcomes)
                      else "skipped" if not outcomes or all(x == "skipped" for x in outcomes) else "passed")
            result.append({
                "name": " / ".join(x for x in (title, spec.get("title")) if x),
                "status": status,
                "duration_ms": round(sum(float(r.get("duration") or 0) for t in tests for r in t.get("results") or []) * 1000),
                "message": "\n".join(str(e.get("message") or "") for t in tests for r in t.get("results") or [] for e in r.get("errors") or [])[-2000:],
            })
        result.extend(_cases(suite.get("suites") or [], title))
    return result


async def execute_typescript(test: dict, config: dict, project_identifier: str) -> dict[str, Any]:
    from deeptutor.testlab_backend.config.settings import settings
    from deeptutor.testlab_backend.services.web_test_service import (
        WebTestService, _ensure_node_in_path, _get_npx_cmd,
    )

    started = datetime.now(timezone.utc)
    identifier = f"WTR-{started.strftime('%Y%m%d')}-{uuid4().hex[:6].upper()}"
    root = webtest_root() / "runtime" / project_identifier / identifier
    root.mkdir(parents=True, exist_ok=True)
    output = run_results_dir(project_identifier, identifier, "webtest")
    output.mkdir(parents=True, exist_ok=True)
    script_bytes = await asyncio.to_thread(MinIOClient.download_file, test["script_path"])
    (root / "web-test.spec.ts").write_bytes(script_bytes)
    stub = SimpleNamespace(base_url=config.get("base_url") or test.get("base_url"))
    config_text = WebTestService._generate_playwright_config(None, stub, config)
    config_text = config_text.replace(
        "testDir: './',", "testDir: './',\n  reporter: [['json', { outputFile: 'results.json' }], ['allure-playwright', { outputFolder: 'allure-results' }]],",
    )
    (root / "playwright.config.ts").write_text(config_text, encoding="utf-8")
    import os

    env = _ensure_node_in_path({
        **os.environ,
        "WEBTEST_BASE_URL": config.get("base_url") or test.get("base_url") or "",
        "WEBTEST_HEADLESS": "1" if config.get("headless", True) else "0",
        "WEBTEST_PLATFORM_URL": settings.platform_rest_url,
        "WEBTEST_PLATFORM_TOKEN": settings.internal_api_token or "",
        "WEBTEST_PROJECT_IDENTIFIER": project_identifier,
        "TEMP": str(root), "TMP": str(root), "TMPDIR": str(root),
        "PYTHONUNBUFFERED": "1",
    })
    import threading
    cancel = threading.Event()
    current = asyncio.current_task()
    callback = lambda _task: cancel.set()
    if current is not None:
        current.add_done_callback(callback)
    timed_out = False
    returncode = -1
    try:
        thread = asyncio.create_task(asyncio.to_thread(
            web_case_runner._run_pytest_process,
            [*_get_npx_cmd(), "playwright", "test"],
            cwd=root, env=env, temp_dir=root,
            timeout=int(config.get("timeout", web_case_runner.WEB_RUN_TIMEOUT)), cancel=cancel,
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
    generated = root / "allure-results"
    if generated.is_dir():
        for child in generated.iterdir():
            if child.is_file():
                shutil.move(str(child), output / child.name)
    result_file = root / "results.json"
    try:
        result = json.loads(result_file.read_text(encoding="utf-8")) if result_file.is_file() else {}
    except (OSError, json.JSONDecodeError):
        result = {}
    stats = result.get("stats") or {}
    cases = _cases(result.get("suites") or [])
    total = len(cases) or int(stats.get("tests") or 0)
    failed = sum(c["status"] == "failed" for c in cases) or int(stats.get("unexpected") or 0)
    skipped = sum(c["status"] == "skipped" for c in cases) or int(stats.get("skipped") or 0)
    log = (root / "pytest-output.log").read_bytes()[-16000:] if (root / "pytest-output.log").is_file() else b""
    text = log.decode("utf-8", errors="replace")
    status = "failed" if timed_out or returncode != 0 or failed else "completed"
    return {
        "identifier": identifier, "status": status, "duration_ms": int((datetime.now(timezone.utc) - started).total_seconds() * 1000),
        "stats": {"total": total, "skipped": skipped}, "case_details": cases,
        "passed": sum(c["status"] == "passed" for c in cases), "failed": failed,
        "skipped": skipped, "returncode": returncode, "timed_out": timed_out,
        "output_text": text[-3000:], "error_message": text[-3000:] if status == "failed" else None,
        "failure_category": "timeout" if timed_out else ("unknown" if status == "failed" else None),
    }
