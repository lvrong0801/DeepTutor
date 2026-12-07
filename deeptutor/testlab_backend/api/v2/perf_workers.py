"""Pressure-host registry backed by the existing project-scoped SSH assets."""
from __future__ import annotations

import asyncio
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from deeptutor.testlab_backend.api.deps import CurrentUserIdDep, DbSessionDep
from deeptutor.testlab_backend.api.v2.perf_tests import _next_identifier, _resolve_project
from deeptutor.testlab_backend.models.infra_target import InfraTarget
from deeptutor.testlab_backend.services.perf_workers import (
    public_worker, require_idle_worker, resolve_worker, validate_worker_payload,
)

router = APIRouter()


class WorkerCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    host: str = Field(min_length=1, max_length=255)
    port: int | None = Field(22, ge=1, le=65535)
    username: str | None = "root"
    password: str | None = Field(None, max_length=4096)
    ssh_key_path: str | None = Field(None, max_length=500)
    description: str | None = Field(None, max_length=500)

    @model_validator(mode="after")
    def credentials_present(self):
        if not (self.password or self.ssh_key_path):
            raise ValueError("密码或私钥路径至少提供一项")
        return self


class WorkerPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(None, min_length=1, max_length=100)
    host: str | None = Field(None, min_length=1, max_length=255)
    port: int | None = Field(None, ge=1, le=65535)
    username: str | None = None
    password: str | None = Field(None, max_length=4096)
    ssh_key_path: str | None = Field(None, max_length=500)
    description: str | None = Field(None, max_length=500)


@router.get("/projects/{project_identifier}/perf-workers")
async def list_workers(project_identifier: str, current_user_id: CurrentUserIdDep, db: DbSessionDep):
    project = await _resolve_project(db, project_identifier)
    rows = (await db.execute(select(InfraTarget).where(
        InfraTarget.project_id == project.id, InfraTarget.kind == "ssh",
    ).order_by(InfraTarget.name))).scalars().all()
    return {"total": len(rows), "items": [public_worker(target) for target in rows]}


@router.post("/projects/{project_identifier}/perf-workers", status_code=201)
async def create_worker(project_identifier: str, payload: WorkerCreate,
                        current_user_id: CurrentUserIdDep, db: DbSessionDep):
    project = await _resolve_project(db, project_identifier)
    values = validate_worker_payload(**payload.model_dump())
    target = InfraTarget(
        project_id=project.id,
        identifier=await _next_identifier(db, project.id, InfraTarget, "IT"),
        **values, description=(payload.description or "").strip() or None,
    )
    try:
        db.add(target)
        await db.commit()
    except IntegrityError as error:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "该项目已存在同名压测机") from error
    await db.refresh(target)
    return public_worker(target)


@router.patch("/projects/{project_identifier}/perf-workers/{worker_id}")
async def update_worker(project_identifier: str, worker_id: UUID, payload: WorkerPatch,
                        current_user_id: CurrentUserIdDep, db: DbSessionDep):
    project = await _resolve_project(db, project_identifier)
    target = await resolve_worker(db, project, worker_id, lock=True)
    await require_idle_worker(db, target)
    values = payload.model_dump(exclude_unset=True)
    for key in ("name", "host", "username", "description"):
        if key in values:
            setattr(target, key, (values[key] or "").strip() or None)
    if "port" in values:
        target.port = values["port"]
    if "ssh_key_path" in values:
        target.ssh_key_path = (values["ssh_key_path"] or "").strip() or None
    if "password" in values and values["password"] and "..." not in values["password"] and values["password"] != "***":
        target.password = values["password"]
    if not (target.password or target.ssh_key_path):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "压测机需保留一种有效凭据，不能清空")
    validate_worker_payload(
        name=target.name, host=target.host, port=target.port, username=target.username,
        password=target.password, ssh_key_path=target.ssh_key_path,
    )
    await db.commit()
    await db.refresh(target)
    return public_worker(target)


@router.post("/projects/{project_identifier}/perf-workers/{worker_id}/test")
async def test_worker(project_identifier: str, worker_id: UUID,
                      current_user_id: CurrentUserIdDep, db: DbSessionDep):
    project = await _resolve_project(db, project_identifier)
    target = await resolve_worker(db, project, worker_id)
    from deeptutor.testlab_backend.services import perf_ssh
    result = await asyncio.wait_for(perf_ssh.test_worker_runtime(target), timeout=90)
    return {"worker": public_worker(target), **result}


@router.delete("/projects/{project_identifier}/perf-workers/{worker_id}")
async def delete_worker(project_identifier: str, worker_id: UUID,
                        current_user_id: CurrentUserIdDep, db: DbSessionDep):
    project = await _resolve_project(db, project_identifier)
    target = await resolve_worker(db, project, worker_id, lock=True)
    await require_idle_worker(db, target)
    await db.delete(target)
    await db.commit()
    return {"deleted": True}
