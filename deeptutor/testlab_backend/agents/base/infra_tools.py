"""基础设施工具(agent 共享三件套):按名调用数据库与 SSH 目标

交给各模块 agent 按需注册:`get_infra_tools()` →追加进工具表;
kind 分派由目标记录自身决定,不做硬编码目录。
project_identifier 由 ContextInjectionMiddleware 注入上下文,agent 不必询问用户。
"""

from __future__ import annotations

import json
from uuid import UUID

from langchain_core.tools import tool
from sqlalchemy import select

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.models.infra_target import InfraTarget
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.services import infra_exec


def _fail(msg: str) -> str:
    return json.dumps({"success": False, "error": msg}, ensure_ascii=False)


async def _resolve_target(db, project_identifier: str, name: str) -> InfraTarget | None:
    project = (
        await db.execute(select(Project).where(Project.identifier == project_identifier))
    ).scalar_one_or_none()
    if not project:
        return None
    return (
        await db.execute(
            select(InfraTarget).where(
                InfraTarget.project_id == project.id,
                InfraTarget.name == name.strip(),
            )
        )
    ).scalar_one_or_none()


@tool
async def list_infra_targets(project_identifier: str, kind: str | None = None) -> str:
    """列出项目里已配置的基础设施工具库(数据库/SSH 服务器)目标清单。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        kind: 可选,按类型过滤(postgres/mysql/sqlite/ssh)

    Returns:
        JSON 目标列表:name/kind/host/port/database/username/allow_write/description;密码与私钥不回传
    """
    async with async_session_factory() as db:
        project = (
            await db.execute(select(Project).where(Project.identifier == project_identifier))
        ).scalar_one_or_none()
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        conds = [InfraTarget.project_id == project.id]
        if kind:
            conds.append(InfraTarget.kind == kind)
        rows = (
            await db.execute(select(InfraTarget).where(*conds).order_by(InfraTarget.identifier))
        ).scalars().all()
        items = [
            {
                "name": t.name,
                "kind": t.kind,
                "host": t.host,
                "port": t.port,
                "database": t.database,
                "username": t.username,
                "allow_write": t.allow_write,
                "description": t.description,
            }
            for t in rows
        ]
        return json.dumps({"success": True, "total": len(items), "items": items}, ensure_ascii=False, indent=2)


@tool
async def run_sql_query(project_identifier: str, target_name: str, sql: str, write: bool = False) -> str:
    """按目标名执行 SQL(postgres/mysql/sqlite)。

    默认只读(SELECT/EXPLAIN);写操作须同时具备:
    目标 allow_write=true 且 write=true;DROP/TRUNCATE/ALTER/RENAME 一律拒执。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        target_name: 目标名(`list_infra_targets` 查询)
        sql: 单条 SQL 语句
        write: 显式声明写操作语义(默认 false)

    Returns:
        JSON:success/columns/row_count/truncated/rows(限 1000 行)
    """
    async with async_session_factory() as db:
        target = await _resolve_target(db, project_identifier, target_name)
        if not target:
            return _fail(f"目标 {target_name} 不存在;先 list_infra_targets 核对")
        if target.kind not in ("postgres", "mysql", "sqlite"):
            return _fail(f"目标 {target_name} 是 {target.kind},不能用 run_sql_query;SSH 用 run_ssh_command")
        result = await infra_exec.run_sql(target, sql, write=write)
        # 失败时给出可操作的修正方向,不静默
        if not result.get("success") and "写" in str(result.get("error", "")):
            result["hint"] = "需要管理员在工具库把该目标打开 allow_write;只读 SELECT 可直接跑"
        return json.dumps(result, ensure_ascii=False)


@tool
async def run_ssh_command(project_identifier: str, target_name: str, command: str) -> str:
    """按目标名在 ssh 服务器执行命令(paramiko)。

    目标 allow_write=false 时只允许常见只读命令(hostname/ps/df/free/ls/netstat/nvidia-smi 等);
    allow_write=true 任意命令放行(断点顺序由你配置的目标承担)。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        target_name: 目标名(`list_infra_targets` 查询)
        command: shell 命令(超时 30s,输出截断 4KB)

    Returns:
        JSON:success/exit_code/elapsed_s/stdout/stderr
    """
    async with async_session_factory() as db:
        target = await _resolve_target(db, project_identifier, target_name)
        if not target:
            return _fail(f"目标 {target_name} 不存在;先 list_infra_targets 核对")
        if target.kind != "ssh":
            return _fail(f"目标 {target_name} 是 {target.kind},非 SSH;SQL 类用 run_sql_query")
        result = await infra_exec.run_ssh(target, command)
        return json.dumps(result, ensure_ascii=False)


@tool
async def update_infra_target_connection(
    project_identifier: str,
    target_name: str,
    host: str | None = None,
    port: int | None = None,
    test_after_update: bool = True,
) -> str:
    """修正基础设施目标的连接地址(host/port),默认立即回测连通性。

    适用场景:容器/云主机重启后 IP 漂移导致 run_sql_query/run_ssh_command 报
    认证失败或连接超时——判据是被测应用自身连同一库仍正常(说明凭证有效,是
    目标里存的 IP 过期)。标准流程:先 run_ssh_command 到宿主机执行
    `docker inspect <容器>` 取最新 IP,再调本工具更新,最后按回传的 test 结论
    向用户汇报(失败则如实说明,不要反复重试)。

    只能改 host/port;凭证(username/password/ssh_key/隧道凭证)不在本工具
    能力内——凭证问题一律请用户到基础设施配置页处理,不要代替用户操作。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        target_name: 目标名(`list_infra_targets` 查询)
        host: 新主机地址(IP 或域名);不传则不修改
        port: 新端口;不传则不修改
        test_after_update: 有实际变更时立即调用连接测试(默认 true)

    Returns:
        JSON:success/updated(新旧值对照)/target(更新后连接信息,不含凭证)/test(连通测试结果)
    """
    if host is None and port is None:
        return _fail("host 与 port 至少传一个")
    async with async_session_factory() as db:
        target = await _resolve_target(db, project_identifier, target_name)
        if not target:
            return _fail(f"目标 {target_name} 不存在;先 list_infra_targets 核对")
        updated: dict[str, object] = {}
        if host is not None:
            h = host.strip()
            if not h:
                return _fail("host 不能为空白")
            if h != target.host:
                updated["host"] = {"old": target.host, "new": h}
                target.host = h
        if port is not None:
            if not 0 < port < 65536:
                return _fail(f"port 非法:{port}")
            if port != target.port:
                updated["port"] = {"old": target.port, "new": port}
                target.port = port
        if updated:
            await db.commit()
            await db.refresh(target)
        payload: dict[str, object] = {
            "success": True,
            "updated": updated,
            "target": {
                "name": target.name,
                "kind": target.kind,
                "host": target.host,
                "port": target.port,
            },
        }
        if updated and test_after_update:
            payload["test"] = await infra_exec.test_connection(target)
        elif not updated:
            payload["note"] = "传入值与现配置一致,未变更,未执行连接测试"
        return json.dumps(payload, ensure_ascii=False)


def get_infra_tools() -> list:
    """返回共享基础设施工具组;追加进任意模块 agent 的工具表即可"""
    return [list_infra_targets, run_sql_query, run_ssh_command, update_infra_target_connection]
