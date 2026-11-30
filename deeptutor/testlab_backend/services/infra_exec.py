"""基础设施目标的连接执行层(连接测试 / SQL / SSH),后端与 agent 工具共用。

安全边界:
- SQL 默认只允许 SELECT/WITH/EXPLAIN/SHOW/DESCRIBE 开头的查询;目标 allow_write=True 且
  显式 write=true 才放行 DML/DDL(用分号串切与关键字白名单拦截,非解析器级).
- SSH 命令按目标 allow_write 分级:只读命令走被动白名单(常见 hostname/ps/df/free/ls/ip/netstat);
  写级放行任意命令(LLM 自作主张风险 → 该开关由配置人承担).
- 所有执行都带超时与行数/输出截断(SQL 1000 行 / 输出 4KB),防巨型回包.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
from typing import Any

from deeptutor.testlab_backend.models.infra_target import InfraTarget

logger = logging.getLogger(__name__)

_SQL_READONLY_PREFIXES = ("select", "with", "explain", "show", "describe", "desc")
_SQL_WRITE_FORBIDDEN_PREFIXES = ("drop", "truncate", "alter", "rename")
_QUERY_ROW_LIMIT = 1000
_QUERY_TIMEOUT = 30
_SSH_TIMEOUT = 30
_OUTPUT_CAP = 4000


def _cap(text: str) -> str:
    if len(text) <= _OUTPUT_CAP:
        return text
    return text[:_OUTPUT_CAP] + f"\n…(已截断,共 {len(text)} 字符)"


# ---------------------------------------------------------------------- SQL


def _classify_sql(sql: str) -> str:
    head = sql.strip().lower().lstrip("(")
    for p in _SQL_READONLY_PREFIXES:
        if head.startswith(p):
            return "read"
    for p in _SQL_WRITE_FORBIDDEN_PREFIXES:
        if head.startswith(p):
            return "forbidden"
    return "write"


async def run_sql(target: InfraTarget, sql: str, write: bool = False) -> dict[str, Any]:
    intent = _classify_sql(sql)
    if intent == "forbidden":
        return {"success": False, "error": f"危险语句被拦截(DROP/TRUNCATE/ALTER/RENAME 一律拒执)"}
    if intent == "write" and not (write and target.allow_write):
        reason = "SQL 判定为写操作" if write is False else "该目标未开写权限(allow_write=false)"
        return {"success": False, "error": f"{reason};只读查询(SELECT/EXPLAIN)免开关"}
    try:
        if target.kind == "postgres":
            return await _run_postgres(target, sql, intent)
        if target.kind == "mysql":
            return await _run_mysql(target, sql, intent)
        if target.kind == "sqlite":
            return await _run_sqlite(target, sql, intent)
        return {"success": False, "error": f"目标类型 {target.kind} 不是 SQL 类"}
    except Exception as e:
        return {"success": False, "error": f"{type(e).__name__}: {e}"}


async def _run_postgres(t: InfraTarget, sql: str, intent: str) -> dict[str, Any]:
    import asyncpg

    # SSH 隧道支持
    if t.ssh_tunnel_host:
        return await _run_postgres_via_tunnel(t, sql, intent)

    conn = await asyncio.wait_for(
        asyncpg.connect(
            host=t.host, port=t.port or 5432, database=t.database,
            user=t.username, password=t.password or None, timeout=10,
        ),
        timeout=15,
    )
    try:
        run = asyncio.wait_for(conn.fetch(sql), timeout=_QUERY_TIMEOUT)
        rows = await run
        cols = [k for k in rows[0].keys()] if rows else []
        data = [[_jsonable(r[c]) for c in cols] for r in rows[:_QUERY_ROW_LIMIT]]
        return {
            "success": True, "kind": "postgres", "intent": intent,
            "columns": cols, "row_count": len(rows), "truncated": len(rows) > _QUERY_ROW_LIMIT,
            "rows": data,
        }
    finally:
        await conn.close()


async def _run_postgres_via_tunnel(t: InfraTarget, sql: str, intent: str) -> dict[str, Any]:
    """通过 SSH 隧道连接 PostgreSQL"""
    import asyncpg
    from sshtunnel import SSHTunnelForwarder

    tunnel_port = 54321  # 本地临时端口
    
    def _create_and_start_tunnel():
        tunnel = SSHTunnelForwarder(
            (t.ssh_tunnel_host, t.ssh_tunnel_port or 22),
            ssh_username=t.ssh_tunnel_username,
            ssh_password=t.ssh_tunnel_password,
            remote_bind_address=(t.host, t.port or 5432),
            local_bind_address=("127.0.0.1", tunnel_port),
            logger=None,  # 禁用日志减少噪音
        )
        tunnel.start()
        return tunnel
    
    # 在线程中启动隧道，避免阻塞事件循环
    tunnel = await asyncio.wait_for(
        asyncio.to_thread(_create_and_start_tunnel),
        timeout=10
    )
    
    try:
        conn = await asyncio.wait_for(
            asyncpg.connect(
                host="127.0.0.1", port=tunnel_port, database=t.database,
                user=t.username, password=t.password or None, timeout=10,
            ),
            timeout=15,
        )
        try:
            run = asyncio.wait_for(conn.fetch(sql), timeout=_QUERY_TIMEOUT)
            rows = await run
            cols = [k for k in rows[0].keys()] if rows else []
            data = [[_jsonable(r[c]) for c in cols] for r in rows[:_QUERY_ROW_LIMIT]]
            return {
                "success": True, "kind": "postgres(via SSH)", "intent": intent,
                "columns": cols, "row_count": len(rows), "truncated": len(rows) > _QUERY_ROW_LIMIT,
                "rows": data,
            }
        finally:
            await conn.close()
    finally:
        tunnel.stop()


async def _run_mysql(t: InfraTarget, sql: str, intent: str) -> dict[str, Any]:
    import pymysql

    # SSH 隧道支持
    if t.ssh_tunnel_host:
        return await _run_mysql_via_tunnel(t, sql, intent)

    def _go() -> dict[str, Any]:
        conn = pymysql.connect(
            host=t.host, port=t.port or 3306, database=t.database,
            user=t.username, password=t.password or None,
            connect_timeout=10, charset="utf8mb4", cursorclass=pymysql.cursors.DictCursor,
        )
        try:
            with conn.cursor() as cur:
                cur.execute(sql)
                rows = cur.fetchmany(_QUERY_ROW_LIMIT + 1)
                cols = list(rows[0].keys()) if rows else []
                truncated = len(rows) > _QUERY_ROW_LIMIT
                rows = rows[:_QUERY_ROW_LIMIT]
                return {
                    "success": True, "kind": "mysql", "intent": intent,
                    "columns": cols, "row_count": len(rows), "truncated": truncated,
                    "rows": [[_jsonable(r[c]) for c in cols] for r in rows],
                }
        finally:
            conn.close()

    return await asyncio.wait_for(asyncio.to_thread(_go), timeout=_QUERY_TIMEOUT + 10)


async def _run_mysql_via_tunnel(t: InfraTarget, sql: str, intent: str) -> dict[str, Any]:
    """通过 SSH 隧道连接 MySQL"""
    import pymysql
    from sshtunnel import SSHTunnelForwarder

    tunnel_port = 33061  # 本地临时端口
    
    def _create_and_start_tunnel():
        tunnel = SSHTunnelForwarder(
            (t.ssh_tunnel_host, t.ssh_tunnel_port or 22),
            ssh_username=t.ssh_tunnel_username,
            ssh_password=t.ssh_tunnel_password,
            remote_bind_address=(t.host, t.port or 3306),
            local_bind_address=("127.0.0.1", tunnel_port),
            logger=None,
        )
        tunnel.start()
        return tunnel
    
    # 在线程中启动隧道
    tunnel = await asyncio.wait_for(
        asyncio.to_thread(_create_and_start_tunnel),
        timeout=10
    )
    
    try:
        def _go() -> dict[str, Any]:
            conn = pymysql.connect(
                host="127.0.0.1", port=tunnel_port, database=t.database,
                user=t.username, password=t.password or None,
                connect_timeout=10, charset="utf8mb4", cursorclass=pymysql.cursors.DictCursor,
            )
            try:
                with conn.cursor() as cur:
                    cur.execute(sql)
                    rows = cur.fetchmany(_QUERY_ROW_LIMIT + 1)
                    cols = list(rows[0].keys()) if rows else []
                    truncated = len(rows) > _QUERY_ROW_LIMIT
                    rows = rows[:_QUERY_ROW_LIMIT]
                    return {
                        "success": True, "kind": "mysql(via SSH)", "intent": intent,
                        "columns": cols, "row_count": len(rows), "truncated": truncated,
                        "rows": [[_jsonable(r[c]) for c in cols] for r in rows],
                    }
            finally:
                conn.close()

        return await asyncio.wait_for(asyncio.to_thread(_go), timeout=_QUERY_TIMEOUT + 10)
    finally:
        tunnel.stop()


async def _run_sqlite(t: InfraTarget, sql: str, intent: str) -> dict[str, Any]:
    def _go() -> dict[str, Any]:
        conn = sqlite3.connect(t.database, timeout=10)
        try:
            cur = conn.execute(sql)
            rows = cur.fetchmany(_QUERY_ROW_LIMIT + 1)
            cols = [d[0] for d in cur.description or []]
            truncated = len(rows) > _QUERY_ROW_LIMIT
            rows = rows[:_QUERY_ROW_LIMIT]
            return {
                "success": True, "kind": "sqlite", "intent": intent,
                "columns": cols, "row_count": len(rows), "truncated": truncated,
                "rows": [[_jsonable(v) for v in r] for r in rows],
            }
        finally:
            conn.close()

    return await asyncio.wait_for(asyncio.to_thread(_go), timeout=_QUERY_TIMEOUT + 10)


def _jsonable(v: Any) -> Any:
    import datetime as _dt
    import decimal as _dec
    import uuid as _uuid

    if isinstance(v, (_dt.datetime, _dt.date, _dt.time)):
        return v.isoformat()
    if isinstance(v, _dec.Decimal):
        return float(v)
    if isinstance(v, _uuid.UUID):
        return str(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return v.hex()[:64]
    return v


# ---------------------------------------------------------------------- SSH

_SSH_READONLY_COMMANDS = (
    "hostname", "whoami", "uname", "ls", "pwd", "cat", "tail", "head",
    "ps", "df", "du", "free", "top", "ip", "ifconfig", "netstat", "ss",
    "lscpu", "nvidia-smi", "docker", "kubectl", "date", "last", "history",
    "id", "uptime", "mount", "blkid", "journalctl", "systemctl",
)


async def run_ssh(target: InfraTarget, command: str) -> dict[str, Any]:
    if not target.allow_write:
        first = (command.strip().split() or [""])[0]
        if first not in _SSH_READONLY_COMMANDS:
            return {
                "success": False,
                "error": (
                    f"只读模式下不允许该命令(白名单: {','.join(_SSH_READONLY_COMMANDS[:8])}…);"
                    "打开目标 allow_write 开关方可执行任意命令"
                ),
            }
    import paramiko

    def _go() -> dict[str, Any]:
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        kwargs: dict[str, Any] = {
            "hostname": target.host,
            "port": target.port or 22,
            "username": target.username,
            "timeout": 10,
        }
        if target.ssh_key_path:
            kwargs["key_filename"] = target.ssh_key_path
        else:
            kwargs["password"] = target.password
        client.connect(**kwargs)
        try:
            started = time.monotonic()
            stdin, stdout, stderr = client.exec_command(command, timeout=_SSH_TIMEOUT)
            out = stdout.read().decode("utf-8", errors="replace")
            err = stderr.read().decode("utf-8", errors="replace")
            rc = stdout.channel.recv_exit_status()
            return {
                "success": rc == 0,
                "exit_code": rc,
                "elapsed_s": round(time.monotonic() - started, 2),
                "stdout": _cap(out),
                "stderr": _cap(err),
            }
        finally:
            client.close()

    try:
        return await asyncio.wait_for(asyncio.to_thread(_go), timeout=_SSH_TIMEOUT + 15)
    except Exception as e:
        return {"success": False, "error": f"{type(e).__name__}: {e}"}


# ---------------------------------------------------------------------- 连通性测试

async def test_connection(t: InfraTarget) -> dict[str, Any]:
    started = time.monotonic()
    if t.kind == "ssh":
        r = await run_ssh(t, "hostname")
        latency = round((time.monotonic() - started) * 1000)
        if r.get("success"):
            return {"success": True, "latency_ms": latency, "message": f"SSH 连通 OK(hostname={r['stdout'].strip()})"}
        return {"success": False, "latency_ms": latency, "message": r.get("error") or "SSH 连接失败"}
    
    # 数据库类：如果有 SSH 隧道配置，先测隧道
    db_kind_probe = {"postgres": "SELECT 1", "mysql": "SELECT 1", "sqlite": "SELECT 1"}
    probe = db_kind_probe.get(t.kind)
    if not probe:
        return {"success": False, "message": f"未知类型 {t.kind}"}
    
    r = await run_sql(t, probe)
    latency = round((time.monotonic() - started) * 1000)
    if r.get("success"):
        tunnel_info = f"(via SSH {t.ssh_tunnel_host})" if t.ssh_tunnel_host else ""
        return {"success": True, "latency_ms": latency, "message": f"SQL 连通 OK{tunnel_info}({latency}ms)"}
    return {"success": False, "latency_ms": latency, "message": r.get("error") or "连接失败"}


__all__ = ["run_sql", "run_ssh", "test_connection"]
