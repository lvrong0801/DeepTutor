#!/usr/bin/env python3
"""独立 LangGraph worker 进程(共享 Postgres 队列的多进程执行者)。

拓扑(testlab_stack.py 编排):
- LangGraph API，默认 :2026 = 纯 HTTP API(LANGGRAPH_API_ONLY=1,N_JOBS_PER_WORKER=0)
- 本脚本 × N = 只跑执行队列(同一 PG run 表,FOR UPDATE SKIP LOCKED
                原子认领,Redis blpop 唤醒;同线程仍串行)

本进程与 LANGGRAPH_API_URL 所指定的 API 加载完全相同的 graph/env(复用
start_langgraph_2026 的 overrides 与 patch 序列),只是不托管 HTTP API；
另起健康/指标端点在 PORT(默认读取 TESTLAB_LG_WORKER_PORT，未配置则为 2027；
可用 argv[1] 覆盖，launcher 从基准端口依次分配)。

用法:  python scripts/start_langgraph_worker.py [port]
"""

from __future__ import annotations

import asyncio
import os
import sys

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    # 与 API 进程同因:psycopg 异步模式不兼容 ProactorEventLoop
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

# 与 API 进程相同的启动序列(sys.path 装配在其模块顶层,import 即生效)
from start_langgraph_2026 import (  # noqa: E402
    _build_env_overrides,
    _heal_case_gen_task_state,
    _patch_deltachannel_to_json_hook,
    _register_runtime_postgres_alias,
)
# All graph factories use DSH. No legacy message-reducer import is needed.


def main() -> None:
    from deeptutor.runtime.testlab_env import testlab_ports
    from start_langgraph_2026 import DEEP_ROOT

    if len(sys.argv) > 1:
        port = int(sys.argv[1])
        # Validate all application ports, including the chosen worker endpoint.
        testlab_ports(DEEP_ROOT, {"TESTLAB_LG_WORKER_PORT": str(port)})
    else:
        port = testlab_ports(DEEP_ROOT)["worker"]
    overrides = _build_env_overrides()
    overrides.pop("LANGGRAPH_API_URL", None)  # worker 不对外服务,别误指自己
    overrides["PORT"] = str(port)  # queue_entrypoint 的健康/指标端点端口
    os.environ.update(overrides)

    _register_runtime_postgres_alias()
    _patch_deltachannel_to_json_hook()
    _heal_case_gen_task_state()

    from langgraph_api import config as lg_config

    lg_config.IS_QUEUE_ENTRYPOINT = True
    # 保险:worker 进程必须有执行槽;API_ONLY 泄漏进来也不能把槽关成 0
    if lg_config.N_JOBS_PER_WORKER <= 0:
        lg_config.N_JOBS_PER_WORKER = 8

    print(f"Starting LangGraph worker process (queue-only, health on :{port})...")
    from langgraph_api import queue_entrypoint

    asyncio.run(queue_entrypoint.main())


if __name__ == "__main__":
    main()
