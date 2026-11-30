#!/usr/bin/env python3
"""Start Chrome only for an actual browser tool call, not MCP metadata/chat setup."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
from typing import Any, BinaryIO


def requires_browser(message: Any) -> bool:
    if not isinstance(message, dict) or message.get("method") != "tools/call":
        return False
    params = message.get("params")
    return isinstance(params, dict) and str(params.get("name", "")).startswith("browser_")


class LazyBrowser:
    """One per-proxy lease. Opens only after an actual tool invocation."""

    def __init__(self) -> None:
        self._lease = None
        self._loop = None
        self._release = None
        self._lease_task = None
        # No browser task is scheduled before the daemon preflight. Its whole
        # lifetime subsequently belongs to one coroutine on one private loop.
        self._lock = threading.Lock()

    def activate(self) -> None:
        with self._lock:
            if self._lease is not None:
                return
            from pathlib import Path
            repository = str(Path(__file__).resolve().parents[1])
            if repository not in sys.path:
                sys.path.insert(0, repository)
            from deeptutor.testlab_backend.agents.web_mcp.browser_execution import ensure_headful_prerequisites
            from deeptutor.testlab_backend.agents.web_mcp.shared_browser import run_browser_scope
            context = {
                "web_execution_mode": "headful",
                "project_identifier": os.environ.get("TESTLAB_PROJECT_IDENTIFIER", ""),
                "browser_auth_dataset": os.environ.get("TESTLAB_BROWSER_AUTH_DATASET", ""),
                "browser_auth_row": os.environ.get("TESTLAB_BROWSER_AUTH_ROW", "0"),
            }
            if os.environ.get("TESTLAB_TRACE_BROWSER_STARTUP") == "1":
                print(
                    f"[browser-lazy] auth_binding={bool(context['browser_auth_dataset'])} "
                    f"lock_scope={bool(context['browser_lock_scope'])}",
                    file=sys.stderr, flush=True,
                )
            loop = (asyncio.WindowsProactorEventLoopPolicy().new_event_loop()
                    if os.name == "nt" else asyncio.new_event_loop())
            try:
                asyncio.set_event_loop(loop)
                # No Chrome task exists during this daemon-only preflight. An
                # unrelated desktop extension is never used as a substitute.
                loop.run_until_complete(ensure_headful_prerequisites(
                    "web_agent", {"configurable": context}, probe=False,
                ))
                activated = loop.create_future()
                release = asyncio.Event()

                async def lease_lifetime() -> None:
                    try:
                        async with run_browser_scope(context):
                            await ensure_headful_prerequisites(
                                "web_agent", {"configurable": context},
                            )
                            if not activated.done():
                                activated.set_result(None)
                            await release.wait()
                    except BaseException as error:
                        if not activated.done():
                            activated.set_exception(error)
                        raise

                lease_task = loop.create_task(lease_lifetime())

                async def acquire() -> None:
                    # Enter, wait, and exit stay in lease_task. Do not migrate
                    # asynccontextmanager/Playwright ownership to a close task.
                    try:
                        await activated
                    except BaseException:
                        # Consume the task only once its async context cleanup
                        # has completed; no failed task outlives the loop.
                        await lease_task
                        raise

                loop.run_until_complete(acquire())
                self._lease = lease_task
                self._lease_task = lease_task
                self._release = release
                self._loop = loop
            except BaseException as error:
                if os.environ.get("TESTLAB_TRACE_BROWSER_STARTUP") == "1":
                    import traceback
                    traceback.print_exception(type(error), error, error.__traceback__, limit=12)
                self._lease = None
                self._lease_task = None
                self._release = None
                self._loop = None
                loop.close()
                raise

    def close(self) -> None:
        with self._lock:
            loop = self._loop
            release = self._release
            lease_task = self._lease_task
            self._lease = None
            self._lease_task = None
            self._release = None
            self._loop = None
            if not loop or release is None or lease_task is None:
                return
            try:
                # No event loop is running while the proxy performs a tool
                # call. Event.set wakes only the existing lifetime coroutine.
                release.set()
                loop.run_until_complete(lease_task)
            finally:
                loop.close()



def tool_error(request_id: Any, message: str) -> dict:
    return {
        "jsonrpc": "2.0", "id": request_id,
        "result": {"content": [{"type": "text", "text": message}], "isError": True},
    }


def write_json(stream: BinaryIO, value: dict, lock: threading.Lock | None = None) -> None:
    data = (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    if lock:
        with lock:
            stream.write(data)
            stream.flush()
    else:
        stream.write(data)
        stream.flush()


def forward_output(source: BinaryIO, target: BinaryIO, lock: threading.Lock, errors: list[BaseException]) -> None:
    try:
        for line in source:
            with lock:
                target.write(line)
                target.flush()
    except BaseException as error:
        errors.append(error)


def run_lazy_proxy(command: list[str]) -> None:
    """Preserve JSON-RPC request order and the real underlying MCP tools."""
    if not command:
        raise ValueError("浏览器按需转发必须提供原 MCP 命令")
    child = subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        close_fds=True, bufsize=0, env=dict(os.environ),
    )
    assert child.stdin is not None and child.stdout is not None
    lazy = LazyBrowser()
    output_lock = threading.Lock()
    errors: list[BaseException] = []
    reader = threading.Thread(
        target=forward_output, args=(child.stdout, sys.stdout.buffer, output_lock, errors), daemon=True,
    )
    reader.start()
    try:
        for line in sys.stdin.buffer:
            message = None
            try:
                message = json.loads(line)
                if requires_browser(message):
                    lazy.activate()
                write_json(child.stdin, message)
            except BaseException as error:
                if not isinstance(message, dict):
                    raise
                write_json(sys.stdout.buffer, tool_error(message.get("id"), str(error)), output_lock)
    finally:
        try:
            child.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)
        reader.join(timeout=5)
        lazy.close()
        child.stdout.close()
        if errors:
            raise errors[0]


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] != "--":
        raise SystemExit("用法: browser_lazy_mcp.py -- 原Playwright MCP命令与参数")
    run_lazy_proxy(sys.argv[2:])


if __name__ == "__main__":
    main()
