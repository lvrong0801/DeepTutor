import asyncio
import json
import re

from deeptutor.testlab_backend.agents.base.infra_tools import run_sql_query, run_ssh_command

PID = "PR-1"
DBT = "token-factory-test-pg-tunnel"
SSH = "测试服务器"


async def sql(q: str, label: str = "") -> None:
    if label:
        print(f"== {label} ==")
    r = await run_sql_query.ainvoke({"project_identifier": PID, "target_name": DBT, "sql": q})
    d = json.loads(r)
    if not d.get("success"):
        print("ERR:", d.get("error") or d)
        return
    for row in d.get("rows", []):
        print(row)


async def ssh(cmd: str) -> str:
    r = await run_ssh_command.ainvoke({"project_identifier": PID, "target_name": SSH, "command": cmd})
    d = json.loads(r)
    return str(d.get("stdout") or "")


async def main() -> None:
    await sql(
        "SELECT column_name, data_type FROM information_schema.columns WHERE table_name='tokens' ORDER BY ordinal_position",
        "tokens 表结构",
    )
    await sql(
        "SELECT t.id, u.username, t.name, t.status, to_timestamp(t.created_time) AS created, "
        "to_timestamp(t.expired_time) AS expired FROM tokens t JOIN users u ON u.id=t.user_id ORDER BY t.id LIMIT 12",
        "tokens 元数据(不看 key)",
    )
    env = await ssh("docker exec token-factory-api-test sh -c 'echo $REDIS_CONN_STRING'")
    pwd = re.search(r"redis://:([^@]+)@", env).group(1)
    base = f"docker exec token-factory-redis-test redis-cli -a {pwd} --no-auth-warning"
    ttl = (await ssh(f"{base} TTL rateLimit:v2:ip:CT:10.103.112.16")).strip()
    print("== CT 限流窗剩余 ==", ttl, "秒(负=已过)")


asyncio.run(main())
