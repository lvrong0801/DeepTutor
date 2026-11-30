"""工具库(基础设施目标)路由:项目级 CRUD + 连接测试

agent 通过 list_infra_targets/run_sql_query/run_ssh_command 按 name 调用;
password 出参一律遮蔽,PATCH 传遮蔽值不覆盖。
"""

from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from deeptutor.testlab_backend.api.deps import CurrentUserIdDep, DbSessionDep
from deeptutor.testlab_backend.api.v2.perf_tests import _next_identifier, _resolve_project
from deeptutor.testlab_backend.models.infra_target import INFRA_TARGET_KINDS, InfraTarget
from deeptutor.testlab_backend.models.project import Project

router = APIRouter()


class TargetIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    kind: str
    host: Optional[str] = None
    port: Optional[int] = None
    database: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None
    ssh_key_path: Optional[str] = None
    allow_write: bool = False
    description: Optional[str] = None
    # SSH 隧道支持
    ssh_tunnel_host: Optional[str] = None
    ssh_tunnel_port: Optional[int] = None
    ssh_tunnel_username: Optional[str] = None
    ssh_tunnel_password: Optional[str] = None


class TargetPatch(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    host: Optional[str] = None
    port: Optional[int] = None
    database: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None
    ssh_key_path: Optional[str] = None
    allow_write: Optional[bool] = None
    description: Optional[str] = None
    # SSH 隧道支持
    ssh_tunnel_host: Optional[str] = None
    ssh_tunnel_port: Optional[int] = None
    ssh_tunnel_username: Optional[str] = None
    ssh_tunnel_password: Optional[str] = None


def _out(t: InfraTarget) -> dict[str, Any]:
    def mask(v: str | None) -> str:
        if not v:
            return ""
        return "***" if len(v) <= 8 else f"{v[:3]}...{v[-3:]}"

    return {
        "id": str(t.id),
        "identifier": t.identifier,
        "name": t.name,
        "kind": t.kind,
        "host": t.host,
        "port": t.port,
        "database": t.database,
        "username": t.username,
        "password": mask(t.password),
        "ssh_key_path": t.ssh_key_path,
        "allow_write": t.allow_write,
        "description": t.description,
        # SSH 隧道字段
        "ssh_tunnel_host": t.ssh_tunnel_host,
        "ssh_tunnel_port": t.ssh_tunnel_port,
        "ssh_tunnel_username": t.ssh_tunnel_username,
        "ssh_tunnel_password": mask(t.ssh_tunnel_password),
        "created_at": t.created_at.isoformat() if t.created_at else None,
        "updated_at": t.updated_at.isoformat() if t.updated_at else None,
    }


async def _get_target(db, project: Project, target_id: UUID) -> InfraTarget:
    t = await db.get(InfraTarget, target_id)
    if not t or t.project_id != project.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "目标不存在")
    return t


def _check_kind(t: TargetIn):
    if t.kind not in INFRA_TARGET_KINDS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"kind 必须为 {INFRA_TARGET_KINDS} 之一")
    if t.kind == "sqlite":
        if not (t.database or "").strip():
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "sqlite 必须填 database(文件路径)")
        return
    if not (t.host or "").strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "非 sqlite 必须填 host")
    if t.kind == "ssh" and not ((t.password or "").strip() or (t.ssh_key_path or "").strip()):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "ssh 必须给密码或私钥路径")


@router.get("/projects/{project_identifier}/infra-targets")
async def list_targets(
    project_identifier: str,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
    kind: Optional[str] = None,
):
    project = await _resolve_project(db, project_identifier)
    conds = [InfraTarget.project_id == project.id]
    if kind:
        conds.append(InfraTarget.kind == kind)
    rows = (
        await db.execute(select(InfraTarget).where(*conds).order_by(InfraTarget.identifier))
    ).scalars().all()
    return {"total": len(rows), "items": [_out(t) for t in rows]}


@router.post("/projects/{project_identifier}/infra-targets", status_code=status.HTTP_201_CREATED)
async def create_target(
    project_identifier: str,
    payload: TargetIn,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    project = await _resolve_project(db, project_identifier)
    _check_kind(payload)
    t = InfraTarget(
        project_id=project.id,
        identifier=await _next_identifier(db, project.id, InfraTarget, "IT"),
        name=payload.name.strip(),
        kind=payload.kind,
        host=(payload.host or "").strip() or None,
        port=payload.port,
        database=(payload.database or "").strip() or None,
        username=(payload.username or "").strip() or None,
        password=(payload.password or "") or None,
        ssh_key_path=(payload.ssh_key_path or "").strip() or None,
        allow_write=payload.allow_write,
        description=(payload.description or "").strip() or None,
        # SSH 隧道字段
        ssh_tunnel_host=(payload.ssh_tunnel_host or "").strip() or None,
        ssh_tunnel_port=payload.ssh_tunnel_port,
        ssh_tunnel_username=(payload.ssh_tunnel_username or "").strip() or None,
        ssh_tunnel_password=(payload.ssh_tunnel_password or "") or None,
    )
    db.add(t)
    await db.commit()
    await db.refresh(t)
    return _out(t)


@router.patch("/projects/{project_identifier}/infra-targets/{target_id}")
async def update_target(
    project_identifier: str,
    target_id: UUID,
    payload: TargetPatch,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    project = await _resolve_project(db, project_identifier)
    t = await _get_target(db, project, target_id)
    for key in ("name", "host", "database", "username", "ssh_key_path", "description"):
        v = getattr(payload, key)
        if v is not None:
            setattr(t, key, v.strip() or None if isinstance(v, str) else v)
    if payload.port is not None:
        t.port = payload.port
    if payload.allow_write is not None:
        t.allow_write = payload.allow_write
    if payload.password is not None:
        pw = payload.password
        if "..." not in pw and pw not in ("", "***"):
            t.password = pw
    # SSH 隧道字段
    for key in ("ssh_tunnel_host", "ssh_tunnel_username"):
        v = getattr(payload, key)
        if v is not None:
            setattr(t, key, v.strip() or None if isinstance(v, str) else v)
    if payload.ssh_tunnel_port is not None:
        t.ssh_tunnel_port = payload.ssh_tunnel_port
    if payload.ssh_tunnel_password is not None:
        pw = payload.ssh_tunnel_password
        if "..." not in pw and pw not in ("", "***"):
            t.ssh_tunnel_password = pw
    await db.commit()
    await db.refresh(t)
    return _out(t)


@router.delete("/projects/{project_identifier}/infra-targets/{target_id}")
async def delete_target(
    project_identifier: str,
    target_id: UUID,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    project = await _resolve_project(db, project_identifier)
    t = await _get_target(db, project, target_id)
    await db.delete(t)
    await db.commit()
    return {"deleted": True, "identifier": t.identifier}


@router.post("/projects/{project_identifier}/infra-targets/{target_id}/test")
async def test_target(
    project_identifier: str,
    target_id: UUID,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    project = await _resolve_project(db, project_identifier)
    t = await _get_target(db, project, target_id)
    from deeptutor.testlab_backend.services.infra_exec import test_connection

    result = await test_connection(t)
    return result

