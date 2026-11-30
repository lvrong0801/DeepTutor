"""Verify a Host-authorized API scenario binding in the real DSH create-only path.

No model request, business MCP call or production database is used.
"""
import asyncio
import json
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import yaml
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from deeptutor.testlab_backend.agents.api.dsh_binding import prepare_api_scenario_binding
from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import DshRunControl
from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import _api_plugin_rows, get_assets
from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import (
    DshConfig, DshWebAgentExecutor, _load_dsh_rows,
)
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.provider.host_integration import _AuthorizationDumper, _create_only_rows

ROOT = Path(__file__).resolve().parents[1]

async def main() -> None:
    from deeptutor.testlab_backend.models.api_endpoint import APIEndpoint
    from deeptutor.testlab_backend.models.project import Project
    from deeptutor.testlab_backend.models.project_member import ProjectMember
    from deeptutor.testlab_backend.models.test_scenario import ScenarioStep, TestScenario
    from deeptutor.testlab_backend.models.user import User
    from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import render_patch_yml_for_assets, prepare_runtime_config

    # DSH nests the absolute cwd into its persistence path; keep this fixture
    # short enough for Python's Windows directory traversal as well as Node.
    work = ROOT / "data/tmp/apih" / uuid4().hex[:12]
    work.mkdir(parents=True)
    engine = create_async_engine(f"sqlite+aiosqlite:///{work.as_posix()}/fixture.db")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        user_id, project_id, scenario_id = uuid4(), uuid4(), uuid4()
        async with factory() as db:
            db.add(User(id=user_id, email="local@api.invalid", username="api-fixture", password_hash="not-a-password"))
            db.add(Project(id=project_id, identifier="API-SESSION", name="isolated", created_by=user_id))
            db.add(ProjectMember(project_id=project_id, user_id=user_id, role="member"))
            scenario = TestScenario(id=scenario_id, project_id=project_id, identifier="API-SESSION", name="bound session", total_steps=1)
            endpoint = APIEndpoint(project_id=project_id, display_name="GET /health", path="/health", method="GET")
            db.add_all([scenario, endpoint])
            await db.flush()
            db.add(ScenarioStep(scenario=scenario, endpoint_id=endpoint.id, name="health", step_order=1))
            await db.commit()
        context = {
            "project_identifier": "API-SESSION", "user_id": str(user_id),
            "api_execution_candidate": {"scenario_id": str(scenario_id), "base_url": "http://127.0.0.1:8099"},
        }
        control = DshRunControl(origin="isolated-test", learning_enabled=False, session_home=work / "dsh-home")
        thread_id = f"accept-api-{uuid4()}"
        prepared = await prepare_runtime_config(
            get_assets("api_agent"), False, context, thread_id, run_control=control,
        )
        patch = await render_patch_yml_for_assets(
            get_assets("api_agent"), thread_id=thread_id,
            project_id="API-SESSION", user_id=str(user_id), runtime_context=context,
            enable_rag=False, prepared=prepared,
        )
        binding = await prepare_api_scenario_binding(
            context, existing_session_id=None, execution_root=patch.parent, session_factory=factory,
        )
        assert binding is not None
        control = replace(control, api_binding_file=binding.binding_file)
        rows = _load_dsh_rows(patch)
        rows.extend(_api_plugin_rows(control, binding.context, patch.parent))
        session_cwd = work / "session"
        domain_row = next(
            row["insert"][0] for row in rows if row.get("insert", [{}])[0].get("id") == "testlab-domain-api"
        )
        create_patch = work / "cordis.create-only.yml"
        create_patch.write_text(yaml.dump(
            _create_only_rows(rows, plugin=domain_row, cwd=session_cwd),
            Dumper=_AuthorizationDumper, sort_keys=False, allow_unicode=True,
        ), encoding="utf-8")
        creator = DshWebAgentExecutor(DshConfig(
            dsh_home=work / "dsh-home", dsh_patch=create_patch, cwd=session_cwd,
            preload_script=prepared.execution_root / "api-preload.cjs",
            node_bin="D:/Node.js/node.exe",
        ))
        created_id, created_cwd = await creator.prepare_new_session(session_id=binding.session_id)
        assert created_id == binding.session_id and created_cwd == session_cwd.resolve()
        logs = [path for path in (work / "dsh-home" / "sessions").rglob("session.v4.jsonl.zstd")
                if path.parent.name == created_id]
        print("API_SESSION_STORAGE_CHECK", json.dumps({
            "requested": binding.session_id, "created": created_id,
            "files": [str(path) for path in (work / "dsh-home" / "sessions").rglob("session*")],
        }), flush=True)
        assert len(logs) == 1 and logs[0].is_file(), "the actual DSH create-only path must persist the Session"
        print("ACTUAL_API_HOST_SESSION", json.dumps({
            "session_id": created_id, "create_only": True, "model_requests": False,
            "business_tool_calls": False, "evidence_dir": str(work),
        }))
    finally:
        await engine.dispose()

if __name__ == "__main__":
    asyncio.run(main())
