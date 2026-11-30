import importlib

import pytest

from scripts import testlab_stack


def test_integrated_backend_exposes_public_auth_contracts(
    monkeypatch: pytest.MonkeyPatch,
):
    """/health or /api/v2 alone cannot prove the frontend can sign in."""
    # main:app is assembled at import time; set this before any test imports it.
    monkeypatch.setenv("DEEPTUTOR_ENABLE_TESTLAB", "1")
    module = importlib.import_module("deeptutor.api.main")
    from fastapi.testclient import TestClient

    client = TestClient(module.app)
    status = client.get("/api/auth/status")
    assert status.status_code != 404
    first_user = client.get("/api/auth/is_first_user")
    assert first_user.status_code != 404
    login = client.post(
        "/api/auth/login",
        json={"username": "__login_connectivity_probe__", "password": "intentionally-invalid"},
    )
    # This only exercises the route and its normal auth/validation policies;
    # no credential is guessed, changed, accepted or persisted.
    assert login.status_code in {200, 400, 401, 403, 422}
    paths = client.get("/openapi.json").json()["paths"]
    assert {"/api/auth/login", "/api/auth/status", "/api/auth/is_first_user"} <= paths.keys()


def test_integrated_backend_mounts_testlab_and_checks_its_health(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEEPTUTOR_ENABLE_TESTLAB", "1")
    module = importlib.import_module("deeptutor.api.main")
    from fastapi.testclient import TestClient

    response = TestClient(module.app).get("/api/v2/auth/me")
    assert response.status_code == 200, response.text
    assert isinstance(response.json()["authenticated"], bool)

    services = testlab_stack.build_services("start")
    backend = next(service for service in services if service.key == "backend_8200")
    assert backend.command[backend.command.index("uvicorn") + 1] == "deeptutor.api.main:app"
    assert backend.extra_env["DEEPTUTOR_ENABLE_TESTLAB"] == "1"
    assert backend.health_path == "/api/v2/auth/me"


@pytest.mark.asyncio
async def test_testlab_lifespan_failure_is_not_silently_healthy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEEPTUTOR_ENABLE_TESTLAB", "1")
    module = importlib.import_module("deeptutor.api.main")
    from deeptutor.testlab_backend import integration

    async def fail_start(_app):
        raise RuntimeError("TestLab startup failed")

    monkeypatch.setattr(integration, "startup_testlab_backend", fail_start)
    with pytest.raises(RuntimeError, match="TestLab startup failed"):
        async with module.app.router.lifespan_context(module.app):
            pass
