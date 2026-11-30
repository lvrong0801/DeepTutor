from fastapi import FastAPI
from fastapi.testclient import TestClient

from deeptutor.api import module_routes
from deeptutor.api.router_loader import RouterLoader
from deeptutor.api.routers import settings


def test_presentation_settings_are_mounted_without_optional_modules(monkeypatch):
    app = FastAPI()
    monkeypatch.setattr(module_routes, "manifests", lambda: {})
    module_routes.mount_module_routes(app, RouterLoader(app))
    monkeypatch.setattr(settings, "load_ui_settings", lambda: {
        "theme": "light", "language": "zh", "response_language": "zh-tw",
    })
    response = TestClient(app).get("/api/settings/ui")
    assert response.status_code == 200
    assert response.json() == {"theme": "light", "language": "zh", "response_language": "zh-tw"}
    # This narrow projection contains presentation only, never model settings.
    assert set(response.json()) == {"theme", "language", "response_language"}
