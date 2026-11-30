"""Assemble installed modules without changing their authentication policies."""

from fastapi import Depends, FastAPI

from deeptutor.api.router_loader import RouterLoader
from deeptutor.modules.catalog import manifests, module_enabled


def mount_module_routes(app: FastAPI, loader: RouterLoader) -> None:
    from deeptutor.api.routers.auth import require_admin, require_auth, require_learning_surface

    policies = {
        "public": [],
        "authenticated": [Depends(require_auth)],
        "learning": [Depends(require_learning_surface)],
        "admin": [Depends(require_admin)],
    }
    # Authentication is platform infrastructure, not an optional feature module.
    # Its handlers retain their own enabled/disabled, login-host and credential
    # policies; omitting this mount strands every frontend on a dead /login form.
    loader.include("deeptutor.api.routers.auth:router", prefix="/api/auth")
    # A draft parse belongs to the authenticated user's current assistant turn;
    # no test-project choice is required simply to attach an image or document.
    loader.include(
        "deeptutor.api.routers.ai_sources:router", prefix="/api/ai-sources",
        tags=["ai-sources"], dependencies=policies["authenticated"],
    )
    # The app shell and the static login/register pages need these three
    # non-sensitive presentation preferences before a session exists. This is
    # platform infrastructure, not an optional server-module feature; without
    # it every shell falls back to English while TestLab remains Chinese.
    loader.include(
        "deeptutor.api.routers.settings:public_router",
        prefix="/api/settings",
        tags=["settings"],
        dependencies=policies["public"],
    )
    routes = [
        route
        for name, module in manifests().items()
        if module_enabled(name)
        for route in module["routes"]
    ]
    unavailable = tuple(
        prefix
        for name, row in manifests().items()
        if not module_enabled(name)
        for prefix in row.get("http_paths", [])
    )
    for route in sorted(routes, key=lambda row: row["order"]):
        loader.include(
            route["reference"],
            **route["options"],
            exclude_paths=unavailable,
            dependencies=policies[route["auth"]],
        )
    loader.include(
        "deeptutor.api.routers.modules:router",
        prefix="/api/modules",
        tags=["modules"],
        dependencies=[Depends(require_auth)],
    )
