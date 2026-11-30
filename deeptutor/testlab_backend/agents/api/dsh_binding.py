"""Trusted per-run binding for the existing API scenario execution domain.

A client candidate is a request, never a grant. Authenticate the user, verify
project membership, then resolve exact database-owned scenario/endpoint values.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from deeptutor.testlab_backend.models.api_endpoint import APIEndpoint
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.test_scenario import ScenarioStep, TestScenario
from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.security.permissions import can_edit_project

PROTOCOL = "testlab.api.runtime.v1"
METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})


@dataclass(frozen=True)
class PreparedApiBinding:
    binding_file: Path
    session_id: str
    new_session: bool
    context: dict[str, object]


def _origin(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PermissionError("API execution requires an explicit target origin")
    target = urlsplit(value.strip())
    if (target.scheme not in {"http", "https"} or not target.hostname
            or target.username or target.password or target.query or target.fragment
            or target.path not in {"", "/"}):
        raise PermissionError("API execution target must be a credential-free HTTP origin")
    return f"{target.scheme}://{target.netloc}"


def _authorized_method(step: ScenarioStep, endpoint: APIEndpoint | None) -> str:
    override = step.request_override or {}
    value = override.get("method") or (endpoint.method if endpoint else "")
    method = str(value).upper()
    if method not in METHODS:
        raise PermissionError("scenario has no bound executable HTTP method")
    return method


async def prepare_api_scenario_binding(
    context: dict[str, object], *, existing_session_id: str | None,
    execution_root: Path, session_factory: async_sessionmaker[AsyncSession],
) -> PreparedApiBinding | None:
    """Materialize a run grant only for a structured selection; otherwise opt out."""
    candidate = context.get("api_execution_candidate")
    if candidate is None:
        return None
    if not isinstance(candidate, dict) or set(candidate) != {"scenario_id", "base_url"}:
        raise PermissionError("API execution candidate must select exactly one scenario and origin")
    try:
        scenario_id = UUID(str(candidate["scenario_id"]))
        user_id = UUID(str(context.get("user_id") or ""))
        origin = _origin(candidate["base_url"])
    except (ValueError, TypeError, KeyError) as error:
        raise PermissionError("API execution candidate is malformed") from error
    session_id = existing_session_id or f"session-{uuid4()}"
    new_session = existing_session_id is None
    async with session_factory() as db:
        user = await db.get(User, user_id)
        if user is None or not user.is_active:
            raise PermissionError("authenticated API execution user is unavailable")
        project: Project | None = None
        supplied_project_id = str(context.get("project_id") or "")
        if supplied_project_id:
            try:
                project = await db.get(Project, UUID(supplied_project_id))
            except ValueError as error:
                raise PermissionError("canonical API project binding is invalid") from error
        else:
            project = (await db.execute(select(Project).where(
                Project.identifier == str(context.get("project_identifier") or ""),
            ))).scalar_one_or_none()
        if (project is None or project.identifier != str(context.get("project_identifier") or project.identifier)
                or not await can_edit_project(db, user, project.id)):
            raise PermissionError("API execution project is outside the authenticated user's scope")
        scenario = (await db.execute(select(TestScenario).where(
            TestScenario.id == scenario_id,
        ).options(selectinload(TestScenario.steps)))).scalar_one_or_none()
        if scenario is None or scenario.project_id != project.id:
            raise PermissionError("selected scenario does not belong to the authorized project")
        endpoint_ids = [step.endpoint_id for step in scenario.steps if step.endpoint_id is not None]
        endpoints = {
            endpoint.id: endpoint
            for endpoint in (await db.execute(select(APIEndpoint).where(
                APIEndpoint.id.in_(endpoint_ids), APIEndpoint.project_id == project.id,
            ))).scalars().all()
        } if endpoint_ids else {}
        methods: set[str] = set()
        for step in scenario.steps:
            endpoint = endpoints.get(step.endpoint_id) if step.endpoint_id is not None else None
            # A virtual endpoint may supply its own full request override. An
            # endpoint reference from a different/missing project fails closed.
            if step.endpoint_id is not None and endpoint is None:
                raise PermissionError("scenario contains an endpoint outside the authorized project")
            methods.add(_authorized_method(step, endpoint))
        if not methods:
            raise PermissionError("an empty scenario cannot authorize execution")
        binding = {
            "protocol": PROTOCOL, "runId": str(uuid4()), "projectId": str(project.id),
            "userId": str(user.id), "sessionId": session_id,
            "auditFile": str(execution_root / "api-audit.jsonl"),
            "targets": [{"origin": origin, "pathPrefix": "/", "methods": sorted(methods)}],
            "scenarios": [{"scenarioId": str(scenario.id), "projectId": str(project.id)}],
            "timeoutMs": min(max(int(scenario.timeout_seconds or 300), 1), 30) * 1000,
            "responseMaxBytes": 65_536, "maxConcurrent": 1,
        }
    binding_file = execution_root / "api-host-selected-binding.json"
    binding_file.write_text(json.dumps(binding, ensure_ascii=False, indent=2), encoding="utf-8")
    return PreparedApiBinding(
        binding_file=binding_file, session_id=session_id, new_session=new_session,
        context={**context, "project_id": str(project.id), "user_id": str(user.id),
                "api_execution_bound": True,
                "api_execution_candidate": {"scenario_id": str(scenario.id), "base_url": origin}},
    )
