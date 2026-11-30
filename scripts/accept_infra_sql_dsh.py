"""Accept the original infra SQL tool from DSH using only an isolated SQLite goal."""
import asyncio
import json
import os
import socket
import sqlite3
from pathlib import Path
from time import monotonic
from uuid import uuid4

import uvicorn
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from deeptutor.testlab_backend.models.base import Base

ROOT = Path(__file__).resolve().parents[1]
NODE = Path("D:/Node.js/node.exe")
TEST = ROOT / "deeptutor/testlab_backend/dsh_plugins/domains/infra/test/sql-agent-loop.test.ts"

async def main() -> None:
    work = ROOT / "data/tmp/infra-sql-acceptance" / uuid4().hex[:12]
    work.mkdir(parents=True)
    sqlite_path = work / "infrastructure.db"
    sqlite3.connect(sqlite_path).close()
    from deeptutor.testlab_backend.models.project import Project
    from deeptutor.testlab_backend.models.infra_target import InfraTarget
    from deeptutor.testlab_backend.models.project_member import ProjectMember
    from deeptutor.testlab_backend.models.user import User
    engine = create_async_engine(f"sqlite+aiosqlite:///{work.as_posix()}/metadata.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    from deeptutor.testlab_backend.config import database
    database.async_session_factory = factory
    identifier, target_id, project_id, user_id = "INFRA-LOCAL", uuid4(), uuid4(), uuid4()
    async with factory() as db:
        db.add(User(id=user_id, email="infra-acceptance@local.invalid", username="infra-acceptance", password_hash="not-a-password"))
        db.add(Project(id=project_id, identifier=identifier, name="isolated", created_by=user_id))
        db.add(ProjectMember(project_id=project_id, user_id=user_id, role="member"))
        db.add(InfraTarget(
            id=target_id, project_id=project_id, identifier="IT-LOCAL",
            name="local-sqlite", kind="sqlite", database=str(sqlite_path), allow_write=False,
        ))
        await db.commit()
    from deeptutor.testlab_backend.agents.mcp import testlab_agent_mcp as bridge
    tools = bridge.load_agent_tools("infra")
    bridge.mcp._name = "testlab_infra"
    bridge.mcp._mcp_server.name = "testlab_infra"
    bridge._register_langchain_tool(tools["run_sql_query"], "run_sql_query")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(
        bridge.mcp.http_app(path="/mcp", transport="streamable-http"),
        host="127.0.0.1", port=port, log_level="warning", access_log=False,
    ))
    task = asyncio.create_task(server.serve())
    out = (work / "node.stdout.log").open("wb")
    err = (work / "node.stderr.log").open("wb")
    node_process: asyncio.subprocess.Process | None = None
    try:
        from deeptutor.testlab_backend.agents.infra.dsh_binding import prepare_infra_sql_binding
        from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import DshRunControl
        from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import _infra_plugin_rows
        prepared = await prepare_infra_sql_binding({
            "project_identifier": identifier, "user_id": str(user_id), "infra_target_id": str(target_id),
        }, existing_session_id=None, execution_root=work, session_factory=factory)
        assert prepared is not None
        rows = _infra_plugin_rows(DshRunControl(origin="isolated-test", infra_binding_file=prepared.binding_file), prepared.context, work)
        evidence_file = work / "evidence.json"
        environment = {**os.environ,
            "TESTLAB_INFRA_CONFIG": str(work / "infra-runtime-binding.json"),
            "TESTLAB_INFRA_BINDING_ENTRY": rows[0]["insert"][0]["name"], "TESTLAB_INFRA_MCP_URL": f"http://127.0.0.1:{port}/mcp",
            "TESTLAB_INFRA_EVIDENCE": str(evidence_file),
            "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
        }
        deadline = monotonic() + 20
        while True:
            if task.done():
                await task
            try:
                _reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.close(); await writer.wait_closed(); break
            except OSError:
                if monotonic() > deadline: raise RuntimeError("isolated infra MCP did not become ready")
                await asyncio.sleep(0.1)
        node_process = await asyncio.create_subprocess_exec(
            str(NODE), "--require", str(work / "infra-preload.cjs"),
            "--experimental-transform-types", "--test", str(TEST),
            cwd=str(ROOT), env=environment, stdout=out, stderr=err,
        )
        await asyncio.wait_for(node_process.wait(), timeout=90)
        out.close(); err.close()
        if node_process.returncode:
            raise RuntimeError((work / "node.stdout.log").read_text(encoding="utf-8", errors="replace")[-8000:]
                + (work / "node.stderr.log").read_text(encoding="utf-8", errors="replace")[-4000:])
        evidence = json.loads(evidence_file.read_text(encoding="utf-8"))
        assert evidence["outcome"] == "completed" and evidence["rowCount"] == 1
        assert evidence["answer"] == 42 and evidence["guardRejected"] is True
        print("ACTUAL_INFRA_SQL_DSH", json.dumps({
            **evidence, "database": "disposable-sqlite", "externalDatabase": False,
            "evidenceDir": str(work),
        }), flush=True)
    finally:
        out.close(); err.close()
        if node_process is not None and node_process.returncode is None:
            node_process.terminate()
            await node_process.wait()
        server.should_exit = True
        await asyncio.wait_for(task, timeout=20)
        await engine.dispose()

if __name__ == "__main__":
    asyncio.run(main())
