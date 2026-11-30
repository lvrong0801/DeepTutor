from __future__ import annotations

from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from deeptutor.api.routers import testlab
from deeptutor.api.routers import auth
from deeptutor.api.routers.auth import TokenPayload, require_auth, require_admin
from deeptutor.testlab_backend.services import skill_evolution_revisions as revisions
from deeptutor.testlab_backend.services import skill_evolution_service as policy_service


def _app(role: str) -> FastAPI:
    app = FastAPI()
    app.include_router(testlab.router, prefix="/api/testlab")
    app.dependency_overrides[require_auth] = lambda: TokenPayload(
        user_id="user-1", username="tester", role=role,
    )
    return app


def test_all_evolution_routes_inherit_admin_gate(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    assert require_admin in {
        dependency.dependency for dependency in testlab.skill_evolution_router.dependencies
    }
    assert len(testlab.skill_evolution_router.routes) >= 8


def test_non_admin_cannot_read_or_write(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    client = TestClient(_app("member"))
    assert client.get("/api/testlab/skill-evolution/agents").status_code == 403
    assert client.put(
        "/api/testlab/skill-evolution/agents/api_agent/learning",
        json={"enabled": False, "expected_revision": 0},
    ).status_code == 403


def test_learning_change_uses_policy_revision_not_deployment_revision(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    captured = []

    async def update(agent, enabled, expected_revision):
        captured.append((agent, enabled, expected_revision))
        return {"agent": agent, "enabled": enabled, "revision": expected_revision}

    monkeypatch.setattr(policy_service, "set_learning_enabled", update)
    response = TestClient(_app("admin")).put(
        "/api/testlab/skill-evolution/agents/api_agent/learning",
        json={"enabled": False, "expected_revision": 3},
    )
    assert response.status_code == 200
    assert captured == [("api_agent", False, 3)]


def test_candidate_adopt_checks_agent_and_deployment_revision(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    revision_id = str(uuid4())
    calls = []

    async def details(_id):
        return {"agent": "api_agent"}

    async def adopt(_id, expected_revision):
        calls.append((_id, expected_revision))
        return {"id": _id, "status": "adopted"}

    monkeypatch.setattr(revisions, "revision_details", details)
    monkeypatch.setattr(revisions, "adopt_revision", adopt)
    client = TestClient(_app("admin"))
    response = client.post(
        f"/api/testlab/skill-evolution/agents/api_agent/candidates/{revision_id}/adopt",
        json={"expected_deployment_revision": 2},
    )
    assert response.status_code == 200
    assert calls == [(revision_id, 2)]

    response = client.post(
        f"/api/testlab/skill-evolution/agents/perf_agent/candidates/{revision_id}/adopt",
        json={"expected_deployment_revision": 2},
    )
    assert response.status_code == 404


def test_evaluation_rejects_unknown_fields(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    response = TestClient(_app("admin")).post(
        f"/api/testlab/skill-evolution/agents/api_agent/candidates/{uuid4()}/evaluate",
        json={"unexpected": True},
    )
    assert response.status_code == 422
