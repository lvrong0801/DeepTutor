"""Accept the original Android scenario parent-run via real DSH and local Vitest."""
import asyncio
import json
import os
import socket
from pathlib import Path
from time import monotonic
from uuid import uuid4

import uvicorn
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from deeptutor.testlab_backend.models.base import Base
ROOT = Path(__file__).resolve().parents[1]
NODE = Path("D:/Node.js/node.exe")
TEST = ROOT / "deeptutor/testlab_backend/dsh_plugins/domains/android/test/scenario-agent-loop.test.ts"
SCRIPT = ROOT / "backend/workspace/android/tests/android_dsh_smoke.spec.ts"

async def main() -> None:
    work = Path(os.environ.get("TESTLAB_ANDROID_SCENARIO_WORK", str(ROOT / "data/tmp/android-scenario-acceptance" / uuid4().hex[:12])))
    work.mkdir(parents=True, exist_ok=True)
    (work / "tests").mkdir(exist_ok=True)
    (work / "tests/smoke.spec.ts").write_bytes(SCRIPT.read_bytes())
    from deeptutor.testlab_backend.config.settings import settings
    settings.android_workspace_root = str(work)
    settings.midscene_model_api_base = ""
    os.environ["PATH"] = f"{NODE.parent}{os.pathsep}{os.environ.get('PATH', '')}"
    os.environ["TESTLAB_ANDROID_PROOF"] = str(work / "actual-vitest-proof.json")
    from deeptutor.testlab_backend.models.project import Project
    from deeptutor.testlab_backend.models.android_test import AndroidTestRun, AndroidTestScenario
    # Reuse only the isolated Node dependencies; each execution owns a fresh
    # metadata database, so rerunning a proof never appends or deletes old runs.
    engine = create_async_engine(f"sqlite+aiosqlite:///{work.as_posix()}/android-scenario-{uuid4().hex[:12]}.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    from deeptutor.testlab_backend.config import database
    from deeptutor.testlab_backend.services import android_operation, test_execution_aggregation
    from deeptutor.testlab_backend.agents.android.tools import scenario_execution_tools
    database.async_session_factory = factory
    test_execution_aggregation.async_session_factory = factory
    android_operation.async_session_factory = factory
    scenario_execution_tools.async_session_factory = factory
    identifier, project_id, scenario_id = "ANDROID-PARENT-LOCAL", uuid4(), uuid4()
    async with factory() as db:
        db.add(Project(id=project_id, identifier=identifier, name="isolated", created_by=uuid4()))
        db.add(AndroidTestScenario(id=scenario_id, project_id=project_id, identifier="AS-PARENT", name="real original parent-run",
            device_id="emulator-5554", script_path="tests/smoke.spec.ts", status="ready"))
        await db.commit()
    from deeptutor.testlab_backend.agents.mcp import testlab_agent_mcp as bridge
    tools = bridge.load_agent_tools("android")
    assert "execute_android_scenario" in tools
    bridge.mcp._name = "testlab_android"
    bridge.mcp._mcp_server.name = "testlab_android"
    bridge._register_langchain_tool(tools["execute_android_scenario"], "execute_android_scenario")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(bridge.mcp.http_app(path="/mcp", transport="streamable-http"),
        host="127.0.0.1", port=port, log_level="warning", access_log=False))
    mcp_task = asyncio.create_task(server.serve())
    out = (work / "node-parent.stdout.log").open("wb")
    err = (work / "node-parent.stderr.log").open("wb")
    process: asyncio.subprocess.Process | None = None
    try:
        binding = {"protocol": "testlab.android.runtime.v1", "runId": str(uuid4()), "projectId": identifier,
            "userId": "local-android-parent", "sessionId": f"session-{uuid4()}", "executable": str(NODE),
            "auditFile": str(work / "audit.jsonl"), "deviceIds": ["emulator-5554"], "scenarioIds": [str(scenario_id)],
            "scriptWorkspace": str(work), "scriptTimeoutSeconds": 60, "timeoutMs": 3000,
            "outputMaxBytes": 4096, "maxConcurrent": 1}
        binding_file = work / "parent-binding.json"
        binding_file.write_text(json.dumps(binding), encoding="utf-8")
        evidence_file = work / "parent-evidence.json"
        deadline = monotonic() + 20
        while True:
            if mcp_task.done(): await mcp_task
            try:
                _reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.close(); await writer.wait_closed(); break
            except OSError:
                if monotonic() > deadline: raise RuntimeError("Android MCP did not start")
                await asyncio.sleep(0.1)
        environment = {**os.environ, "TESTLAB_ANDROID_SCENARIO_CONFIG": str(binding_file),
            "TESTLAB_ANDROID_MCP_URL": f"http://127.0.0.1:{port}/mcp",
            "TESTLAB_ANDROID_SCENARIO_EVIDENCE": str(evidence_file),
            "TESTLAB_ANDROID_PROOF": str(work / "actual-vitest-proof.json"),
            "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"}
        if os.environ.get("TESTLAB_ANDROID_HOST_ACCEPTANCE") == "1":
            from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import DshRunControl
            from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import _android_plugin_rows
            host_work = work / "host-runs" / uuid4().hex[:12]
            host_work.mkdir(parents=True)
            rows = _android_plugin_rows(DshRunControl(origin="isolated-test", app_binding_file=binding_file), {
                "project_identifier": identifier, "user_id": "local-android-parent",
            }, host_work)
            environment["TESTLAB_ANDROID_BINDING_ENTRY"] = rows[0]["insert"][0]["name"]
            environment["TESTLAB_ANDROID_SCENARIO_CONFIG"] = str(host_work / "android-runtime-binding.json")
            process = await asyncio.create_subprocess_exec(str(NODE), "--require", str(host_work / "android-preload.cjs"),
                "--experimental-transform-types", "--test", str(TEST), cwd=str(ROOT), env=environment, stdout=out, stderr=err)
        else:
            process = await asyncio.create_subprocess_exec(str(NODE), "--experimental-transform-types", "--test", str(TEST),
                cwd=str(ROOT), env=environment, stdout=out, stderr=err)
        await asyncio.wait_for(process.wait(), timeout=120)
        out.close(); err.close()
        logs = (work / "node-parent.stdout.log").read_text(encoding="utf-8", errors="replace") + (work / "node-parent.stderr.log").read_text(encoding="utf-8", errors="replace")
        if process.returncode: raise RuntimeError(logs[-10000:])
        evidence = json.loads(evidence_file.read_text(encoding="utf-8"))
        async with factory() as db:
            runs = (await db.execute(select(AndroidTestRun))).scalars().all()
            assert len(runs) == 1 and runs[0].scenario_id == scenario_id
            assert runs[0].status == "completed" and runs[0].failed_tests == 0 and runs[0].passed_tests == 1
            assert str(runs[0].id) == evidence["run"]["runId"]
            assert runs[0].report_path and (work / runs[0].report_path).is_file()
        print("ACTUAL_ANDROID_PARENT_DSH", json.dumps({**evidence, "databaseRunStatus": runs[0].status,
            "databaseRunId": str(runs[0].id), "reportPath": runs[0].report_path,
            "device": "simulated-id-only", "minioUsed": False, "hostCompiled": environment.get("TESTLAB_ANDROID_BINDING_ENTRY") is not None,
            "evidenceDir": str(work)}, ensure_ascii=False), flush=True)
    finally:
        out.close(); err.close()
        if process is not None and process.returncode is None:
            process.terminate(); await process.wait()
        server.should_exit = True
        await asyncio.wait_for(mcp_task, timeout=20)
        await engine.dispose()

if __name__ == "__main__":
    asyncio.run(main())
