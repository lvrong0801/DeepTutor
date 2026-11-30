"""Local acceptance for source-loaded browser MCPs; never replaces a running worker.

Run with the project venv and explicit TEMP/TMP. No credentials, form submission,
external navigation, daemon restart, or platform Worker restart is performed.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import (
    REPO_ROOT,
    _bound_browserskill_server,
    _isolated_playwright_server,
)
from deeptutor.testlab_backend.agents.web_mcp.shared_browser import (
    browser_allocation,
    probe_managed_chrome,
)


async def main() -> None:
    allocation = browser_allocation()
    playwright = _isolated_playwright_server({
        "name": "playwright", "transport": "streamable_http",
        "command": shutil.which("npx.cmd") or shutil.which("npx"),
        "args": ["-y", "@playwright/mcp@latest", "--port", "8931", "--headless", "--ignore-roots"],
        "url": "http://127.0.0.1:8931/mcp",
    }, headed=True, runtime_context={
        "project_identifier": "PR-1", "web_execution_mode": "headful",
    })
    inherited = {key: os.environ[key] for key in {
        "SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "COMSPEC", "USERPROFILE",
        "HOME", "BSK_HOME", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP",
        "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
    } if os.environ.get(key)}
    environment = playwright.pop("_runtime_env")
    environment.update(inherited)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    expected = allocation["TESTLAB_WEB_BSK_INSTANCE_ID"]
    print("EXPECTED_INSTANCE", expected, flush=True)
    parameters = StdioServerParameters(
        command=playwright["command"], args=playwright["args"],
        cwd=str(REPO_ROOT), env=environment,
    )
    async with stdio_client(parameters) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await asyncio.wait_for(session.initialize(), timeout=30)
            listed = await asyncio.wait_for(session.list_tools(), timeout=30)
            print("METADATA_TOOLS", len(listed.tools), flush=True)
            try:
                probe_managed_chrome()
            except RuntimeError as error:
                print("NO_CHROME_AFTER_METADATA", str(error), flush=True)
            else:
                raise AssertionError("MCP metadata unexpectedly obtained a live Chrome lease")
            result = await asyncio.wait_for(session.call_tool(
                "browser_navigate", {"url": "http://127.0.0.1:8200/health"},
            ), timeout=75)
            print("NAVIGATE_IS_ERROR", result.isError, flush=True)
            if result.isError:
                raise RuntimeError(json.dumps([
                    item.text for item in result.content if item.type == "text"
                ], ensure_ascii=False))
            print("MANAGED_CHROME", probe_managed_chrome(), flush=True)
            from deeptutor.testlab_backend.api.v2.bsk_daemon import read_browserskill_status
            status = await read_browserskill_status()
            matches = [item for item in status.browsers
                       if not item.unresponsive and item.instance_id == expected]
            print("REGISTERED_INSTANCE_COUNT", len(matches),
                  "DAEMON_ALIVE", status.alive, flush=True)
            assert len(matches) == 1
            snapshot = await asyncio.wait_for(session.call_tool(
                "browser_snapshot", {},
            ), timeout=30)
            print("SNAPSHOT_IS_ERROR", snapshot.isError, flush=True)
    print("PLAYWRIGHT_MCP_SESSION_CLOSED", flush=True)

    bsk = _bound_browserskill_server({
        "name": "browserskill", "transport": "stdio",
        "command": shutil.which("bsk.exe") or shutil.which("bsk"),
        "args": ["mcp"], "env": {},
    })
    environment = bsk["_runtime_env"]
    environment.update(inherited)
    parameters = StdioServerParameters(
        command=bsk["command"], args=bsk["args"], cwd=str(REPO_ROOT),
        env=environment,
    )
    async with stdio_client(parameters) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await asyncio.wait_for(session.initialize(), timeout=30)
            listed = await asyncio.wait_for(session.list_tools(), timeout=30)
            print("BSK_METADATA_TOOLS", len(listed.tools), flush=True)
            try:
                probe_managed_chrome()
            except RuntimeError as error:
                print("BSK_METADATA_KEEPS_CHROME_CLOSED", str(error), flush=True)
            else:
                raise AssertionError("BrowserSkill metadata acquired a live Chrome lease")
            result = await asyncio.wait_for(session.call_tool("bsk_session", {
                "action": "start",
            }), timeout=75)
            print("BSK_SESSION_IS_ERROR", result.isError, flush=True)
            if result.isError:
                raise RuntimeError(json.dumps([
                    item.text for item in result.content if item.type == "text"
                ], ensure_ascii=False))
            print("BSK_SESSION_STARTED_WITH_MANAGED_PROFILE", flush=True)
    print("BSK_MCP_SESSION_CLOSED", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
