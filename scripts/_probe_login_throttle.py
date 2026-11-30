import asyncio
import json
import re

from deeptutor.testlab_backend.agents.base.infra_tools import run_ssh_command

PID = "PR-1"
SSH = "测试服务器"


async def ssh(cmd: str) -> str:
    r = await run_ssh_command.ainvoke(
        {"project_identifier": PID, "target_name": SSH, "command": cmd}
    )
    d = json.loads(r)
    return str(d.get("stdout") or "") + str(d.get("stderr") or "")


async def main() -> None:
    env = await ssh("docker exec token-factory-api-test sh -c 'echo $REDIS_CONN_STRING'")
    pwd = re.search(r"redis://:([^@]+)@", env).group(1)
    base = f"docker exec token-factory-redis-test redis-cli -a {pwd} --no-auth-warning"
    for key in (
        "rateLimit:v2:ip:CT:10.103.112.16",
        "rateLimit:v2:ip:GA:10.103.112.16",
        "rateLimit:v2:ip:GA:::1",
    ):
        t = (await ssh(f"{base} TYPE {key}")).strip()
        ttl = (await ssh(f"{base} TTL {key}")).strip()
        if t == "string":
            val = (await ssh(f"{base} GET {key}")).strip()
        else:
            val = (await ssh(f"{base} HGETALL {key}")).strip()
        print(f"{key}\n  TYPE={t} TTL={ttl}  VALUE={val[:200]}")


asyncio.run(main())
