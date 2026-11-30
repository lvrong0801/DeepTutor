"""Project-scoped pressure hosts: a non-secret view over registered SSH targets."""
from __future__ import annotations

import ipaddress
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import select

from deeptutor.testlab_backend.models.infra_target import InfraTarget
from deeptutor.testlab_backend.models.perf_test import PerfRun
from deeptutor.testlab_backend.models.project import Project


def public_worker(target: InfraTarget) -> dict:
    """Snapshot safe for a run, report and model context. No credential fields."""
    return {
        "id": str(target.id), "identifier": target.identifier,
        "name": target.name, "host": target.host, "port": target.port or 22,
        "username": target.username, "description": target.description,
    }


def validate_worker_payload(*, name: str, host: str, port: int | None = 22,
                            username: str | None = None, password: str | None = None,
                            ssh_key_path: str | None = None) -> dict:
    normalized = host.strip()
    try:
        ipaddress.ip_address(normalized)
    except ValueError as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "压测机地址必须是合法 IP，不接受 URL 或路径") from error
    if port is None or not 1 <= port <= 65535:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "SSH 端口必须在 1-65535")
    if not name.strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "压测机名称不能为空")
    if not (password or ssh_key_path):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "新建压测机需要密码或私钥路径")
    return {
        "name": name.strip(), "kind": "ssh", "host": normalized, "port": port,
        "username": (username or "").strip() or "root",
        "password": password or None, "ssh_key_path": (ssh_key_path or "").strip() or None,
        "allow_write": False,
    }


async def resolve_worker(db, project: Project, worker_id: UUID, *, lock: bool = False) -> InfraTarget:
    statement = select(InfraTarget).where(
        InfraTarget.id == worker_id,
        InfraTarget.project_id == project.id,
        InfraTarget.kind == "ssh",
    )
    if lock:
        statement = statement.with_for_update()
    target = (await db.execute(statement)).scalar_one_or_none()
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "压测机不存在、类型不正确或不属于当前项目")
    return target


async def require_idle_worker(db, worker: InfraTarget) -> None:
    """Deletion/start share a lock point; don't silently discard a live host reference."""
    active = (await db.execute(select(PerfRun.identifier).where(
        PerfRun.worker_id == worker.id,
        PerfRun.project_id == worker.project_id,
        PerfRun.status.in_(("pending", "running")),
    ))).scalars().first()
    if active:
        raise HTTPException(status.HTTP_409_CONFLICT, f"压测机「{worker.name}」正在执行 {active}，不能删除或更换为另一台")
