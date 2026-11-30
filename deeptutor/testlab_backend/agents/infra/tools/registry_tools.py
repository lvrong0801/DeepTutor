"""基础设施工具库的登记工具(infra_agent 专用):
让用户自然语言描述一台数据库或服务器,agent 照规格建/改/删/测目标。
与 /api/v2/infra-targets 同一校验面:kind/host/sqlite-database/ssh-password-or-key 三选一校验 + 同项目重名拒创建。
"""

import json
import re
from typing import Any, Optional
from uuid import uuid4

from langchain_core.tools import tool
from sqlalchemy import select

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.models.infra_target import INFRA_TARGET_KINDS, InfraTarget
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.services import infra_exec

DEFAULT_PORTS = {"postgres": 5432, "mysql": 3306, "ssh": 22}


def _out(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _fail(msg: str) -> str:
    return json.dumps({"success": False, "error": msg}, ensure_ascii=False)


async def _resolve_project(db, identifier: str) -> Project | None:
    return (
        await db.execute(select(Project).where(Project.identifier == identifier))
    ).scalar_one_or_none()


async def _next_it_id(db, project: Project) -> str:
    rows = (
        await db.execute(select(InfraTarget.identifier).where(InfraTarget.project_id == project.id))
    ).scalars().all()
    n = 0
    for ident in rows:
        m = re.match(r"^IT-(\d+)$", ident or "")
        if m:
            n = max(n, int(m.group(1)))
    return f"IT-{n + 1:03d}"


def _validate(kind: str, host: str, database: str, password: str, ssh_key_path: str) -> str | None:
    if kind not in INFRA_TARGET_KINDS:
        return f"kind 必须为 {INFRA_TARGET_KINDS} 之一,收到 {kind}"
    if kind == "sqlite":
        if not database.strip():
            return "sqlite 必填 database(文件绝对路径,如 D:/data/db.sqlite)"
        return None
    if not host.strip():
        return "非 sqlite 必填 host"
    if kind == "ssh" and not (password.strip() or ssh_key_path.strip()):
        return "ssh 必填密码或私钥路径"
    return None


@tool
async def list_infra_targets(project_identifier: str, kind: Optional[str] = None) -> str:
    """列出项目里工具库中的全部基础设施工具(数据库/SSH)。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        kind: 可选,按类型过滤(postgres/mysql/sqlite/ssh)

    Returns:
        JSON 目标列表(含目标编号与 name;密码遮蔽)
    """
    async with async_session_factory() as db:
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        conds = [InfraTarget.project_id == project.id]
        if kind:
            conds.append(InfraTarget.kind == kind)
        rows = (
            await db.execute(select(InfraTarget).where(*conds).order_by(InfraTarget.identifier))
        ).scalars().all()
        items = [{
            "identifier": t.identifier, "name": t.name, "kind": t.kind,
            "host": t.host, "port": t.port, "database": t.database, "username": t.username,
            "allow_write": t.allow_write, "description": t.description,
        } for t in rows]
        return _out({"success": True, "total": len(items), "items": items})


@tool
async def create_infra_target(
    project_identifier: str,
    name: str,
    kind: str,
    host: str = "",
    port: Optional[int] = None,
    database: str = "",
    username: str = "",
    password: str = "",
    ssh_key_path: str = "",
    allow_write: bool = False,
    description: str = "",
) -> str:
    """把一台数据库或服务器录入「工具库」。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        name: 目标名,用户会给,如 "b300-ops-pg" / "kimi-node-1"
        kind: postgres | mysql | sqlite | ssh
        host: 主机 IP/域名(sqlite 免填)
        port: 端口,缺省按类型补(postgres=5432 / mysql=3306 / ssh=22)
        database: 库名(sql 类)或 sqlite 文件绝对路径
        username: 用户名
        password: 密码(用户会直发过来给你,原样记录;在页面会以 *** 遮蔽)
        ssh_key_path: ssh 私钥绝对路径(优先于密码)
        allow_write: 是否允许 agent 执行写操作(SQL DML/任意 SSH 命令);默认 false 只读
        description: 备注,可选
    """
    async with async_session_factory() as db:
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        err = _validate(kind, host, database, password, ssh_key_path)
        if err:
            return _fail(err)
        existing = (
            await db.execute(
                select(InfraTarget).where(
                    InfraTarget.project_id == project.id,
                    InfraTarget.name == name.strip(),
                )
            )
        ).scalar_one_or_none()
        if existing:
            return _fail(f"目标[{name}] 已存在({existing.identifier})——同名改走 update_infra_target(identifier={existing.identifier})")
        t = InfraTarget(
            id=uuid4(),
            project_id=project.id,
            identifier=await _next_it_id(db, project),
            name=name.strip(),
            kind=kind,
            host=host.strip() or None,
            port=port if port is not None else DEFAULT_PORTS.get(kind),
            database=database.strip() or None,
            username=username.strip() or None,
            password=password or None,
            ssh_key_path=ssh_key_path.strip() or None,
            allow_write=allow_write,
            description=description.strip() or None,
        )
        db.add(t)
        await db.commit()
        await db.refresh(t)
        return _out({
            "success": True,
            "message": f"目标 {t.identifier}「{t.name}」已创建。由用户发页面点「测试」验证连通,或我用 test_infra_target 帮你验",
            "identifier": t.identifier,
            "name": t.name,
            "kind": t.kind,
        })


@tool
async def update_infra_target(
    project_identifier: str,
    identifier: str,
    update_fields: str,
) -> str:
    """改目标配置(合并写;禁改 name/kind)。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        identifier: 目标编号,如 IT-001
        update_fields: JSON 字符串,可填键: host/port/database/username/password/ssh_key_path/allow_write/description
    """
    try:
        fields = json.loads(update_fields or "{}")
    except json.JSONDecodeError:
        return _fail("update_fields 不是合法 JSON")
    async with async_session_factory() as db:
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        t = (
            await db.execute(
                select(InfraTarget).where(
                    InfraTarget.project_id == project.id, InfraTarget.identifier == identifier
                )
            )
        ).scalar_one_or_none()
        if not t:
            return _fail(f"目标 {identifier} 不存在,先 list_infra_targets 查")
        for key in ("host", "database", "username", "ssh_key_path", "description"):
            if key in fields:
                v = fields[key]
                setattr(t, key, (str(v).strip() or None) if v is not None else None)
        if "port" in fields and fields["port"] is not None:
            t.port = int(fields["port"])
        if "password" in fields:
            pw = str(fields["password"] or "")
            if "..." not in pw and pw not in ("", "***"):
                t.password = pw
        if "allow_write" in fields:
            t.allow_write = bool(fields["allow_write"])
        await db.commit()
        return _out({"success": True, "message": f"目标 {identifier} 已更新"})


@tool
async def delete_infra_target(project_identifier: str, identifier: str) -> str:
    """删除工具库里的一个目标(不可恢复;先向用户复述目标名再调用)。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        identifier: 目标编号,如 IT-001
    """
    async with async_session_factory() as db:
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        t = (
            await db.execute(
                select(InfraTarget).where(
                    InfraTarget.project_id == project.id, InfraTarget.identifier == identifier
                )
            )
        ).scalar_one_or_none()
        if not t:
            return _fail(f"目标 {identifier} 不存在")
        name = t.name
        await db.delete(t)
        await db.commit()
        return _out({"success": True, "message": f"目标 {identifier}「{name}」已删除"})


@tool
async def test_infra_target(project_identifier: str, identifier: str) -> str:
    """测试目标连通性(SQL 跑 SELECT 1 / SSH 跑 hostname)。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        identifier: 目标编号,如 IT-001
    """
    async with async_session_factory() as db:
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        t = (
            await db.execute(
                select(InfraTarget).where(
                    InfraTarget.project_id == project.id, InfraTarget.identifier == identifier
                )
            )
        ).scalar_one_or_none()
        if not t:
            return _fail(f"目标 {identifier} 不存在")
    result = await infra_exec.test_connection(t)
    return _out({"identifier": identifier, **result})
