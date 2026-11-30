import asyncio
import json

from deeptutor.testlab_backend.agents.base.infra_tools import run_sql_query

PID = "PR-1"
TARGET = "token-factory-test-pg-tunnel"


async def q(sql: str, label: str = "") -> None:
    if label:
        print(f"== {label} ==")
    r = await run_sql_query.ainvoke({"project_identifier": PID, "target_name": TARGET, "sql": sql})
    d = json.loads(r)
    if not d.get("success"):
        print("ERR:", d.get("error") or d)
        return
    for row in d.get("rows", []):
        print(row)


async def main() -> None:
    await q(
        "SELECT s.ip, COUNT(*) FROM user_sessions s JOIN users u ON u.id=s.user_id "
        "WHERE s.status='active' AND u.username='admin' GROUP BY 1 ORDER BY 2 DESC",
        "admin active 按来源 IP",
    )
    await q(
        "SELECT u.username, s.ip, to_timestamp(s.created_at) AS created, left(s.user_agent,70) AS ua "
        "FROM user_sessions s JOIN users u ON u.id=s.user_id "
        "WHERE s.status='active' AND u.username='admin' ORDER BY s.created_at ASC LIMIT 15",
        "admin active 最旧 15 条",
    )
    await q(
        "SELECT COUNT(*) FROM user_sessions WHERE status='active'",
        "全站 active 总数",
    )


asyncio.run(main())
