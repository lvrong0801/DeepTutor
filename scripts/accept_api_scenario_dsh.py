"""Drive the existing API scenario tool from a real DSH AgentLoop.

The fixture owns a disposable SQLite database, loopback HTTP target and an
in-process instance of the existing API MCP bridge. The isolated session factory
is installed before the original tool registry is imported; no production
service, shared database or production model is used. The model adapter only
chooses one tool call; the actual MCP, ScenarioExecutionEngine and DSH Session
projection execute their real implementations.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from uuid import uuid4

from deeptutor.testlab_backend.models.base import Base

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "data" / "tmp" / "api-real-scenarios"
NODE = Path("D:/Node.js/node.exe")
AGENT_LOOP_TEST = (
    ROOT / "deeptutor/testlab_backend/dsh_plugins/domains/api/test"
    / "scenario-agent-loop.test.ts"
)


async def stop_process(process: asyncio.subprocess.Process | None) -> None:
    if process is not None and process.returncode is None:
        process.terminate()
        await asyncio.wait_for(process.wait(), timeout=15)


async def main() -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    from time import monotonic

    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    import uvicorn

    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            data = json.dumps({"status": "ready"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args) -> None:
            return

    work = WORK / str(uuid4())
    work.mkdir(parents=True)
    http_server = ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler)
    server_thread = Thread(target=http_server.serve_forever, daemon=True)
    server_thread.start()
    origin = f"http://127.0.0.1:{http_server.server_port}"
    engine = create_async_engine(f"sqlite+aiosqlite:///{work.as_posix()}/scenario.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    isolated_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    # Install this process-local factory before the original tool registry imports
    # scenario_tools (which intentionally imports its factory at module scope).
    from deeptutor.testlab_backend.agents.api.tools import scenario_tools
    scenario_tools.async_session_factory = isolated_factory
    from deeptutor.testlab_backend.agents.mcp import testlab_agent_mcp as bridge

    biz_tools = bridge.load_agent_tools("api")
    assert scenario_tools.async_session_factory is isolated_factory
    assert "execute_scenario" in biz_tools
    bridge.mcp._name = "testlab_api"
    bridge.mcp._mcp_server.name = "testlab_api"
    bridge.mcp._instructions = "Isolated existing API scenario acceptance."
    bridge._register_langchain_tool(biz_tools["execute_scenario"], "execute_scenario")
    mcp_server = uvicorn.Server(uvicorn.Config(
        bridge.mcp.http_app(path="/mcp", transport="streamable-http"),
        host="127.0.0.1", port=8011, log_level="warning", access_log=False,
    ))
    mcp_task = asyncio.create_task(mcp_server.serve())
    node_process: asyncio.subprocess.Process | None = None
    stdout_handle = (work / "node.stdout.log").open("wb")
    stderr_handle = (work / "node.stderr.log").open("wb")
    try:
        from deeptutor.testlab_backend.models.project import Project
        from deeptutor.testlab_backend.models.api_endpoint import APIEndpoint
        from deeptutor.testlab_backend.models.test_scenario import TestScenario, ScenarioRun, ScenarioStep

        project_id, scenario_id = uuid4(), uuid4()
        async with isolated_factory() as session:
            project = Project(
                id=project_id, identifier="local-api-acceptance",
                name="isolated scenario", created_by=uuid4(),
            )
            endpoint = APIEndpoint(project_id=project_id, display_name="GET /health", path="/health", method="GET")
            scenario = TestScenario(
                id=scenario_id, project_id=project_id, identifier="LOCAL-API-SCENARIO",
                name="verify existing DSH tool response", status="active", total_steps=1,
            )
            session.add_all([project, endpoint, scenario])
            await session.flush()
            step = ScenarioStep(
                id=uuid4(), scenario=scenario, endpoint_id=endpoint.id,
                name="read health", step_order=1,
                assertions=[{"type": "status", "expected": 200, "operator": "eq"}],
            )
            session.add(step)
            await session.commit()

        deadline = monotonic() + 25
        while True:
            if mcp_task.done():
                await mcp_task
            try:
                _reader, writer = await asyncio.open_connection("127.0.0.1", 8011)
                writer.close()
                await writer.wait_closed()
                break
            except OSError:
                if monotonic() > deadline:
                    raise RuntimeError("isolated MCP did not become ready within 25s")
                await asyncio.sleep(0.1)

        session_id = f"api-scenario-{uuid4()}"
        binding_path = work / "binding.json"
        binding_path.write_text(json.dumps({
            "protocol": "testlab.api.runtime.v1", "runId": str(uuid4()),
            "projectId": str(project_id), "userId": "local-api-acceptance",
            "sessionId": session_id, "auditFile": str(work / "api-audit.jsonl"),
            "targets": [{"origin": origin, "pathPrefix": "/health", "methods": ["GET"]}],
            "scenarios": [{"scenarioId": str(scenario_id), "projectId": str(project_id)}],
            "timeoutMs": 5000, "responseMaxBytes": 2048, "maxConcurrent": 1,
        }), encoding="utf-8")
        evidence_path = work / "dsh-evidence.json"
        environment = dict(os.environ)
        environment.update({
            "TESTLAB_ENABLE_TESTLAB": "0", "TESTLAB_API_WORKSPACE_ROOT": str(work),
            "TESTLAB_API_SCENARIO_CONFIG": str(binding_path),
            "TESTLAB_API_MCP_URL": "http://127.0.0.1:8011/mcp",
            "TESTLAB_API_SCENARIO_ID": str(scenario_id),
            "TESTLAB_API_BASE_URL": origin,
            "TESTLAB_API_EVIDENCE": str(evidence_path),
            "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
        })
        node_process = await asyncio.create_subprocess_exec(
            str(NODE), "--experimental-transform-types", "--test", str(AGENT_LOOP_TEST),
            cwd=str(ROOT), env=environment,
            stdout=stdout_handle, stderr=stderr_handle,
        )
        try:
            await asyncio.wait_for(node_process.wait(), timeout=90)
        except TimeoutError:
            await stop_process(node_process)
            raise RuntimeError(f"DSH scenario acceptance exceeded its 90s bound; see {work}")
        stdout_handle.close()
        stderr_handle.close()
        combined_logs = (work / "node.stdout.log").read_text(encoding="utf-8", errors="replace") + (work / "node.stderr.log").read_text(encoding="utf-8", errors="replace")
        if node_process.returncode != 0:
            raise RuntimeError("DSH AgentLoop failed; logs: " + combined_logs[-8000:])
        evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
        async with isolated_factory() as session:
            persisted = (await session.execute(
                select(ScenarioRun).where(ScenarioRun.scenario_id == scenario_id)
            )).scalars().all()
        assert len(persisted) == 1
        assert str(persisted[0].id) == evidence["runId"]
        assert persisted[0].status == "completed"
        assert persisted[0].passed_steps == 1 and persisted[0].failed_steps == 0
        assert len(evidence["steps"]) == 1 and evidence["steps"][0]["status"] == "passed"
        assert evidence["guardRejected"] is True
        print("ACTUAL_API_SCENARIO_DSH", json.dumps({
            "scenario_id": str(scenario_id), "run_id": evidence["runId"],
            "status": evidence["status"], "steps": evidence["steps"],
            "model": "scripted-adapter", "business_tool": evidence["businessTool"],
            "database": "disposable-sqlite", "target": "loopback-only",
            "evidence_dir": str(work),
        }), flush=True)
    finally:
        stdout_handle.close()
        stderr_handle.close()
        mcp_server.should_exit = True
        await asyncio.wait_for(mcp_task, timeout=20)
        await engine.dispose()
        http_server.shutdown()
        server_thread.join(timeout=10)
        await stop_process(node_process)


if __name__ == "__main__":
    asyncio.run(main())
