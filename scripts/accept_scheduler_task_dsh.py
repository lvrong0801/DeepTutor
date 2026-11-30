"""Run the original scheduler and API scenario engine in a disposable DSH slice."""
import asyncio
import json
import os
import socket
from pathlib import Path
from time import monotonic
from uuid import UUID, uuid4

import uvicorn
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from deeptutor.testlab_backend.models.base import Base

ROOT = Path(__file__).resolve().parents[1]
NODE = Path("D:/Node.js/node.exe")
TEST = ROOT / "deeptutor/testlab_backend/dsh_plugins/domains/scheduler/test/task-agent-loop.test.ts"

async def main() -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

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

    work = ROOT / "data/tmp/scheduler-acceptance" / uuid4().hex[:12]
    work.mkdir(parents=True)
    target = ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler)
    thread = Thread(target=target.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{target.server_port}"
    from deeptutor.testlab_backend.models.project import Project
    from deeptutor.testlab_backend.models.api_endpoint import APIEndpoint
    from deeptutor.testlab_backend.models.test_scenario import TestScenario, ScenarioRun, ScenarioStep
    from deeptutor.testlab_backend.models.scheduled_task import ScheduledTask, ScheduledTaskRun
    engine = create_async_engine(f"sqlite+aiosqlite:///{work.as_posix()}/scheduler.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    from deeptutor.testlab_backend.config import database
    from deeptutor.testlab_backend.agents.scheduler.tools import scheduler_tools
    from deeptutor.testlab_backend.services import task_scheduler
    database.async_session_factory = factory
    scheduler_tools.async_session_factory = factory
    task_scheduler.async_session_factory = factory
    from deeptutor.testlab_backend.agents.mcp import testlab_agent_mcp as bridge
    tools = bridge.load_agent_tools("scheduler")
    bridge.mcp._name = "testlab_scheduler"
    bridge.mcp._mcp_server.name = "testlab_scheduler"
    bridge._register_langchain_tool(tools["run_task_now"], "run_task_now")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(
        bridge.mcp.http_app(path="/mcp", transport="streamable-http"),
        host="127.0.0.1", port=port, log_level="warning", access_log=False,
    ))
    mcp_task = asyncio.create_task(server.serve())
    out = (work / "node.stdout.log").open("wb")
    err = (work / "node.stderr.log").open("wb")
    process: asyncio.subprocess.Process | None = None
    try:
        project_id, scenario_id, endpoint_id = uuid4(), uuid4(), uuid4()
        task_id, other_task_id, creator_id = uuid4(), uuid4(), uuid4()
        identifier = "SCHEDULER-LOCAL"
        async with factory() as db:
            db.add(Project(id=project_id, identifier=identifier, name="isolated", created_by=creator_id))
            db.add(APIEndpoint(id=endpoint_id, project_id=project_id, display_name="GET /health", path="/health", method="GET"))
            scenario = TestScenario(id=scenario_id, project_id=project_id, identifier="SCHED-SCENARIO", name="schedule original engine", status="active", total_steps=1)
            db.add(scenario)
            await db.flush()
            db.add(ScenarioStep(id=uuid4(), scenario=scenario, endpoint_id=endpoint_id, name="health", step_order=1, assertions=[{"type": "status", "expected": 200, "operator": "eq"}]))
            common = dict(project_id=project_id, module="api", target_type="test_scenarios", trigger_type="once", trigger_config={}, max_rounds=1, rounds_done=0, status="active", created_by=creator_id)
            db.add(ScheduledTask(id=task_id, name="authorized", target_ids=[str(scenario_id)], target_config={"base_url": origin}, **common))
            db.add(ScheduledTask(id=other_task_id, name="forbidden", target_ids=[str(scenario_id)], target_config={"base_url": origin}, **common))
            await db.commit()
        deadline = monotonic() + 20
        while True:
            if mcp_task.done():
                await mcp_task
            try:
                _reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.close(); await writer.wait_closed(); break
            except OSError:
                if monotonic() > deadline: raise RuntimeError("isolated scheduler MCP did not become ready")
                await asyncio.sleep(0.1)
        binding_file = work / "binding.json"
        binding_file.write_text(json.dumps({
            "protocol": "testlab.scheduler.runtime.v1", "runId": str(uuid4()),
            "projectId": identifier, "userId": "local-scheduler-acceptance",
            "sessionId": f"session-{uuid4()}", "taskId": str(task_id), "targetType": "test_scenarios",
        }), encoding="utf-8")
        from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import DshRunControl
        from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import _scheduler_plugin_rows
        rows = _scheduler_plugin_rows(DshRunControl(origin="isolated-test", scheduler_binding_file=binding_file), {
            "project_identifier": identifier, "user_id": "local-scheduler-acceptance",
        }, work)
        plugin_entry = rows[0]["insert"][0]["name"]
        evidence_file = work / "evidence.json"
        process = await asyncio.create_subprocess_exec(
            str(NODE), "--require", str(work / "scheduler-preload.cjs"),
            "--experimental-transform-types", "--test", str(TEST), cwd=str(ROOT),
            env={**os.environ, "TESTLAB_SCHEDULER_CONFIG": str(work / "scheduler-runtime-binding.json"),
                 "TESTLAB_SCHEDULER_BINDING_ENTRY": plugin_entry,
                 "TESTLAB_SCHEDULER_MCP_URL": f"http://127.0.0.1:{port}/mcp",
                 "TESTLAB_SCHEDULER_OTHER_TASK_ID": str(other_task_id),
                 "TESTLAB_SCHEDULER_EVIDENCE": str(evidence_file),
                 "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"},
            stdout=out, stderr=err,
        )
        await asyncio.wait_for(process.wait(), timeout=60)
        out.close(); err.close()
        logs = (work / "node.stdout.log").read_text(encoding="utf-8", errors="replace") + (work / "node.stderr.log").read_text(encoding="utf-8", errors="replace")
        if process.returncode:
            raise RuntimeError(logs[-9000:])
        evidence = json.loads(evidence_file.read_text(encoding="utf-8"))
        row = None
        deadline = monotonic() + 45
        while monotonic() < deadline:
            async with factory() as db:
                row = await db.get(ScheduledTaskRun, UUID(evidence["scheduleRunId"]))
                if row is not None and row.status != "running": break
            await asyncio.sleep(0.1)
        assert row is not None and row.status == "passed", f"ScheduledTaskRun did not reach passed: {row}"
        assert row.round_no == 1 and row.finished_at is not None
        assert row.summary and row.summary[0]["status"] == "passed"
        async with factory() as db:
            assert (await db.execute(select(ScheduledTaskRun))).scalars().all().__len__() == 1
            other_runs = (await db.execute(select(ScheduledTaskRun).where(ScheduledTaskRun.task_id == other_task_id))).scalars().all()
            assert other_runs == []
            scenario_runs = (await db.execute(select(ScenarioRun))).scalars().all()
            assert len(scenario_runs) == 1 and scenario_runs[0].status == "completed"
            assert scenario_runs[0].passed_steps == 1 and scenario_runs[0].failed_steps == 0
        print("ACTUAL_SCHEDULER_DSH", json.dumps({
            **evidence, "finalStatus": row.status, "summary": row.summary,
            "scenarioRunId": str(scenario_runs[0].id), "businessRunType": "ScenarioRun",
            "database": "disposable-sqlite", "target": "loopback-only", "evidenceDir": str(work),
        }, ensure_ascii=False), flush=True)
    finally:
        out.close(); err.close()
        if process is not None and process.returncode is None:
            process.terminate(); await process.wait()
        server.should_exit = True
        await asyncio.wait_for(mcp_task, timeout=20)
        await engine.dispose()
        target.shutdown(); thread.join(timeout=10)

if __name__ == "__main__":
    asyncio.run(main())
