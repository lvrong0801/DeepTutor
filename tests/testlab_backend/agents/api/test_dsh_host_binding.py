"""Host-owned API candidate resolution tests; no network or production database."""
import asyncio
import json
from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from deeptutor.testlab_backend.agents.api.dsh_binding import prepare_api_scenario_binding
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.api_endpoint import APIEndpoint
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.project_member import ProjectMember
from deeptutor.testlab_backend.models.test_scenario import ScenarioStep, TestScenario
from deeptutor.testlab_backend.models.user import User


async def _exercise(tmp_path):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        user, outsider = uuid4(), uuid4()
        project_id, scenario_id, other_id = uuid4(), uuid4(), uuid4()
        async with factory() as db:
            db.add(User(id=user, email="member@local.invalid", username="member", password_hash="not-a-password"))
            db.add(User(id=outsider, email="other@local.invalid", username="other", password_hash="not-a-password"))
            project = Project(id=project_id, identifier="API-LOCAL", name="isolated", created_by=user)
            db.add(project)
            db.add(ProjectMember(project_id=project_id, user_id=user, role="member"))
            endpoint = APIEndpoint(project_id=project_id, display_name="GET /health", path="/health", method="GET")
            scenario = TestScenario(id=scenario_id, project_id=project_id, identifier="TS-LOCAL", name="health", total_steps=1)
            other_project = Project(identifier="API-OTHER", name="other", created_by=outsider)
            db.add_all([endpoint, scenario, other_project])
            await db.flush()
            db.add(ScenarioStep(scenario=scenario, endpoint_id=endpoint.id, name="health", step_order=1))
            db.add(TestScenario(id=other_id, project_id=other_project.id, identifier="TS-OTHER", name="not yours", total_steps=0))
            await db.commit()

        context = {
            "project_identifier": "API-LOCAL", "user_id": str(user),
            "api_execution_candidate": {"scenario_id": str(scenario_id), "base_url": "http://127.0.0.1:8080/"},
        }
        root = tmp_path / "positive"
        root.mkdir()
        prepared = await prepare_api_scenario_binding(
            context, existing_session_id=None, execution_root=root, session_factory=factory,
        )
        assert prepared is not None and prepared.new_session is True
        assert prepared.context["project_id"] == str(project_id)
        grant = json.loads(prepared.binding_file.read_text(encoding="utf-8"))
        assert grant["sessionId"] == prepared.session_id
        assert grant["scenarios"] == [{"scenarioId": str(scenario_id), "projectId": str(project_id)}]
        assert grant["targets"] == [{"origin": "http://127.0.0.1:8080", "pathPrefix": "/", "methods": ["GET"]}]
        assert not set(grant) & {"llm_api_key", "variables", "project_token"}

        # A missing candidate preserves the old non-plugin API path.
        assert await prepare_api_scenario_binding(
            {}, existing_session_id=None, execution_root=root, session_factory=factory,
        ) is None

        invalid = [
            ({**context, "user_id": str(outsider)}, str(scenario_id)),
            (context, str(other_id)),
            (context, str(uuid4())),
        ]
        for index, (changed_context, selected_id) in enumerate(invalid):
            denied_root = tmp_path / f"denied-{index}"
            denied_root.mkdir()
            request = {"scenario_id": selected_id, "base_url": "http://127.0.0.1:8080"}
            with pytest.raises(PermissionError):
                await prepare_api_scenario_binding(
                    {**changed_context, "api_execution_candidate": request},
                    existing_session_id=None, execution_root=denied_root, session_factory=factory,
                )
            assert not list(denied_root.iterdir()), "denied candidates must not leave a usable grant"
    finally:
        await engine.dispose()


def test_api_host_resolves_only_authenticated_project_resources(tmp_path):
    asyncio.run(_exercise(tmp_path))


def test_api_context_prefers_server_authenticated_identity_over_client_claim():
    from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import _run_context

    candidate = {"scenario_id": str(uuid4()), "base_url": "http://127.0.0.1:8080"}
    context, _override = _run_context({"configurable": {
        "project_identifier": "API-LOCAL", "user_id": "client-spoofed",
        "langgraph_auth_user_id": "server-authenticated",
        "api_execution_candidate": candidate,
    }}, "api_agent")
    assert context["user_id"] == "server-authenticated"
    assert context["api_execution_candidate"] == candidate


def test_api_prompt_discloses_only_a_host_bound_scenario_choice():
    from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import DshAgentAssets, _platform_prompt

    candidate = {"scenario_id": str(uuid4()), "base_url": "http://127.0.0.1:8080"}
    context = {"api_execution_candidate": candidate, "api_execution_bound": True}
    assets = DshAgentAssets(agent_slug="api_agent", prompt_base_file=None, prompt_loader=lambda: "API")
    prompt = _platform_prompt(assets, False, context)
    assert candidate["scenario_id"] in prompt
    assert candidate["base_url"] in prompt
    assert "不得以空 base_url" in prompt
    assert candidate["base_url"] not in _platform_prompt(assets, False, {"api_execution_candidate": candidate})


@pytest.mark.asyncio
async def test_api_one_shot_disables_goal_auto_followup(tmp_path, monkeypatch):
    """Use the actual API asset factory and normal render; no LLM/MCP/network."""
    from deeptutor.testlab_backend.agents.web_mcp import dsh_assets
    from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import _build_assets_for
    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import _load_dsh_rows

    assets = replace(_build_assets_for("api_agent"), memory_ws_root=None)
    assert assets.agent_slug == "api_agent"
    monkeypatch.setattr(dsh_assets, "RUNTIME_ROOT", tmp_path / "runtime")
    monkeypatch.setattr(
        "deeptutor.testlab_backend.services.skill_evolution_service.learning_enabled",
        AsyncMock(return_value=False),
    )
    prepared = await dsh_assets.prepare_runtime_config(
        assets, False, thread_id="api-one-shot-lifecycle",
    )
    patch_path = await dsh_assets.render_patch_yml_for_assets(
        assets, "api-one-shot-lifecycle", prepared=prepared,
    )
    rows = _load_dsh_rows(patch_path)
    disabled = [row for row in rows if row.get("id") == "goal-round-driver"]
    assert len(disabled) == 1 and disabled[0]["disabled"] is True
    assert {"goal", "tool-goal", "command-goal"}.isdisjoint(
        row.get("id") for row in rows
    )
    assert (prepared.execution_root / "agent_prompt.txt").read_text(
        encoding="utf-8",
    ).startswith("# API 自动化测试专家")
    assert any(
        row.get("insert", [{}])[0].get("config", {}).get("serverName") == "testlab_api"
        for row in rows if isinstance(row.get("insert"), list)
    )
