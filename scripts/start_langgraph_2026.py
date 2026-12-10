#!/usr/bin/env python3
"""DeepTutor 自有的 LangGraph API 启动脚本(默认 :2026，postgres 运行时)。

TESTLAB_LANGGRAPH_PORT 可配置 API 端口；TESTLAB_FRONTEND_PORT 配置前端 CORS。

graph 定义全部走已融合的 deeptutor.testlab_backend.agents.*,不再依赖外部仓库;
运行时栈用 pip 装好的 langgraph-api/checkpoint + DeepTutor 仓库内置的
deeptutor.testlab_backend.agents.langgraph_runtime_postgres 顶层包。

与原平台 start_server_postgres.py 行为对齐:
- graph 持久化走 PostgreSQL(checkpoint) + Redis(事件/队列锁)
- MIGRATIONS 目录指向 deeptutor/testlab_backend/agents/migrations
- CORS 允许 3782/3000/3001/8080
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

if sys.platform == "win32":
    # GBK 控制台输出 emoji/中文会 UnicodeEncodeError
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    # Windows 上 psycopg 异步模式不兼容默认的 ProactorEventLoop,必须切到 SelectorEventLoop
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

# DeepTutor 仓库根(scripts/ 的上一级)
DEEP_ROOT = Path(__file__).resolve().parent.parent
# graph 定义走 deeptutor.testlab_backend.*,仓库根必须在 path 首位
sys.path.insert(0, str(DEEP_ROOT))
# 补丁版 langgraph_api(FF_USE_CORE_API 等)在 vendor 里,必须压过 site-packages 的 stock 版
sys.path.insert(0, str(DEEP_ROOT / "deeptutor" / "vendor"))
# 注意:不要把 agents/ 目录插进 sys.path——里面的 mcp/ 包会遮蔽真正的 mcp SDK


def _register_runtime_postgres_alias() -> None:
    """把 deeptutor.testlab_backend.agents.langgraph_runtime_postgres 以
    顶层名 langgraph_runtime_postgres 注册进 sys.modules(langgraph_runtime
    分发 shim 会 import 它),避免把 agents/ 目录挂上 sys.path。
    只注册包本身:模块对象带真实 __path__,后续子模块按需惰性导入;
    不能急切导入全部子模块——executor_service 等依赖不存在的顶层包(原平台同为死代码)。"""
    import importlib

    real = "deeptutor.testlab_backend.agents.langgraph_runtime_postgres"
    base = "langgraph_runtime_postgres"
    mod = importlib.import_module(real)
    sys.modules[base] = mod
    print(f"🩹 已注册顶层别名 {base} <- {real}")

def _heal_langgraph_api_openapi() -> None:
    """A wheel may omit openapi.json; only an explicit source may supply a replacement.

    The tracked vendor copy is authoritative for this source-launched runtime.
    """
    import shutil
    import site

    # vendor 影子包存在时,validation.py 读的是 deeptutor/vendor/openapi.json
    vendor_target = DEEP_ROOT / "deeptutor" / "vendor" / "openapi.json"
    if (DEEP_ROOT / "deeptutor" / "vendor" / "langgraph_api").exists():
        targets = [vendor_target]
    else:
        targets = [vendor_target]
        for d in site.getsitepackages():
            if d.replace("\\", "/").endswith("site-packages"):
                targets.append(Path(d) / "openapi.json")
                break
    done_any = False
    for target in targets:
        if target.exists():
            done_any = True
            continue
        configured = os.environ.get("TESTLAB_LANGGRAPH_OPENAPI_SOURCE", "").strip()
        candidates = [Path(configured)] if configured else []
        for src in candidates:
            if src.exists():
                shutil.copyfile(src, target)
                print(f"🩹 已补 langgraph-api openapi.json: {src} -> {target}")
                done_any = True
                break
    if not done_any:
        print("⚠️  未找到 openapi.json 源文件，langgraph-api 校验层可能启动失败")


def _require_langgraph_distribution() -> None:
    """Do not manufacture a runtime distribution or license implementation."""
    import importlib.util

    if importlib.util.find_spec("langgraph_runtime") is None:
        raise RuntimeError(
            "缺少官方 langgraph_runtime 分发入口；拒绝写入 site-packages shim。"
            "请使用经核验且许可有效的 LangGraph Agent Server 部署"
        )


_require_langgraph_distribution()

# DSH is the sole execution driver; no legacy message-reducer hook is imported.

def _patch_deltachannel_to_json_hook() -> None:
    """原平台 runtime_patches 的 DeltaChannel 补丁,迁移到 DeepTutor。"""
    try:
        from langgraph.checkpoint.serde import jsonplus

        upstream = jsonplus._msgpack_ext_hook_to_json
        if getattr(upstream, "_delta_json_patched", False):
            return

        def patched_hook(code: int, data: bytes):
            if code == jsonplus.EXT_DELTA_SNAPSHOT:
                try:
                    import ormsgpack

                    return ormsgpack.unpackb(
                        data,
                        ext_hook=patched_hook,
                        option=ormsgpack.OPT_NON_STR_KEYS,
                    )
                except Exception:
                    return None
            return upstream(code, data)

        patched_hook._delta_json_patched = True  # type: ignore[attr-defined]
        jsonplus._msgpack_ext_hook_to_json = patched_hook
        print("🩹 Applied patch: DeltaChannel to-json hook (thread state/history 渲染)")
    except Exception as e:  # noqa: BLE001
        print(f"⚠️  Failed to patch DeltaChannel to-json hook: {e}")


def _heal_case_gen_task_state() -> None:
    """管线状态启动疗伤:api_case_gen_task_state 里残留 pending/running
    一律扶正为 cancelled——内存管线绝不可能跨进程存活。"""
    import asyncio

    async def _go() -> None:
        from deeptutor.testlab_backend.config.database import engine
        from deeptutor.testlab_backend.services.case_gen_state import (
            heal_stale_task_states,
        )

        try:
            n = await heal_stale_task_states()
            if n:
                print(f"🩹 case gen 启动疗伤: {n} 条残留 running → cancelled")
        finally:
            # 此启动函数运行在独立且即将关闭的事件循环中。asyncpg 连接
            # 不能留给 worker 主循环复用，否则 pool_pre_ping 会跨 loop。
            # dispose 只释放启动期空闲连接，不影响其他进程的数据库会话。
            await engine.dispose()

    try:
        asyncio.run(_go())
    except Exception as e:  # noqa: BLE001
        print(f"⚠️  case gen 启动疗伤失败: {e}")


# The graph modules expose only DSH factories. Keep one registry shared with
# the independent queue workers; no per-agent legacy runtime selector remains.

def _build_env_overrides() -> dict[str, str]:
    """Resolve persistent connections from this checkout, never a legacy host."""
    from deeptutor.runtime.testlab_env import connection_settings, testlab_ports

    # The one resolver also validates explicit overrides before any database work.
    ports = testlab_ports(DEEP_ROOT)
    langgraph_port = ports["langgraph"]
    frontend_port = ports["frontend"]
    postgres_uri, redis_uri = connection_settings(DEEP_ROOT)
    env = {}
    migrations = env.get("MIGRATIONS_PATH") or str(
        DEEP_ROOT / "deeptutor" / "testlab_backend" / "agents" / "migrations"
    )

    graphs = {
        "testcase_generator_agent": {
            "path": "./deeptutor/testlab_backend/agents/testcase/agent.py:agent"
        },
        "chat_agent": {
            "path": "./deeptutor/testlab_backend/agents/chat/agent.py:agent"
        },
        "api_agent": {
            "path": "./deeptutor/testlab_backend/agents/api/agent.py:agent"
        },
        "web_agent": {
            "path": "./deeptutor/testlab_backend/agents/web_mcp/agent.py:agent"
        },
        "perf_agent": {
            "path": "./deeptutor/testlab_backend/agents/perf/agent.py:agent"
        },
        "perf_llm_agent": {
            "path": "./deeptutor/testlab_backend/agents/perf_llm/agent.py:agent"
        },
        "perf_business_agent": {
            "path": "./deeptutor/testlab_backend/agents/perf_business/agent.py:agent"
        },
        "security_agent": {
            "path": "./deeptutor/testlab_backend/agents/security/agent.py:agent"
        },
        "android_agent": {
            "path": "./deeptutor/testlab_backend/agents/android/agent.py:agent"
        },
        "scheduler_agent": {
            "path": "./deeptutor/testlab_backend/agents/scheduler/agent.py:agent"
        },
        "infra_agent": {
            "path": "./deeptutor/testlab_backend/agents/infra/agent.py:agent"
        },
    }

    env_vars = {
        "DATABASE_URI": postgres_uri,
        "POSTGRES_URI": postgres_uri,
        "REDIS_URI": redis_uri,
        "MIGRATIONS_PATH": migrations,
        "ALLOW_PRIVATE_NETWORK": "true",
        "LANGGRAPH_UI_BUNDLER": "true",
        "LANGGRAPH_RUNTIME_EDITION": "postgres",
        "LANGSMITH_LANGGRAPH_API_VARIANT": "local_dev",
        "LANGGRAPH_DISABLE_FILE_PERSISTENCE": "false",
        "LANGGRAPH_ALLOW_BLOCKING": "true",
        "LANGGRAPH_API_URL": f"http://127.0.0.1:{langgraph_port}",
        "LANGGRAPH_DEFAULT_RECURSION_LIMIT": "2000",
        "CORS_CONFIG": json.dumps(
            {
                "allow_origins": [
                    f"http://localhost:{frontend_port}",
                    f"http://127.0.0.1:{frontend_port}",
                    "http://localhost:3000",
                    "http://127.0.0.1:3000",
                    "http://localhost:3001",
                    "http://127.0.0.1:3001",
                    "http://localhost:8080",
                    "http://127.0.0.1:8080",
                ],
                "allow_credentials": True,
                "allow_methods": ["*"],
                "allow_headers": ["*"],
                "expose_headers": [
                    "x-pagination-total",
                    "x-pagination-next",
                    "content-location",
                ],
            }
        ),
        "LANGSERVE_GRAPHS": json.dumps(graphs),
        # 2026-11-11 用户要求 AI 助手多对话并行:此前为 1(全部线程的 run 全局串行,
        # 第二个对话的任务只在排队)。上游默认 10。本进程内并发槽数;
        # 全局实际并发 = 本值 × worker 进程数(scripts/start_langgraph_worker.py),
        # 浏览器套件并发经验上限 ≈ CPU 核数/4,加槽时两边一起考虑。
        # LANGGRAPH_API_ONLY=1 时本进程只当 HTTP API,队列交给独立 worker 进程
        # (testlab_stack.py 编排:langgraph_worker_N,PG FOR UPDATE SKIP LOCKED 原子认领)。
        "N_JOBS_PER_WORKER": (
            "0"
            if os.environ.get("LANGGRAPH_API_ONLY", "").strip().lower()
            in ("1", "true", "yes", "on")
            else "8"
        ),
        # web 功能助手类长任务(批量脚本生成+执行验收)常超过 1h;上游默认
        # BG_JOB_TIMEOUT_SECS=3600 会把后台 run 硬杀成 timeout(2026-12-08
        # run 01a255dd 实证:750 条进度事件后整 3600s 被强杀)。放大到 4h
        # 作墙钟兜底,仍可用同名环境变量从外部覆盖。
        "BG_JOB_TIMEOUT_SECS": os.environ.get("BG_JOB_TIMEOUT_SECS") or "14400",
    }
    # RBAC Phase-C: 挂载自定义 auth,把 threads/assistants/crons 按 metadata.owner 隔离。
    # deeptutor.testlab_backend.langgraph_auth 内部:
    #   - settings.auth_disabled=True  → 直接以 default admin identity 放行(本机免登兼容)
    #   - settings.auth_disabled=False → 校验 Authorization Bearer (与 testlab JWT 同 secret)
    # langgraph_api 期望 LANGGRAPH_AUTH 是 JSON(AuthConfig TypedDict,含 path 字段),
    # 不是裸 dotted-path。外部环境变量 LANGGRAPH_AUTH 可覆盖默认值。
    env_vars["LANGGRAPH_AUTH"] = os.environ.get(
        "LANGGRAPH_AUTH",
        json.dumps({"path": "deeptutor.testlab_backend.langgraph_auth:auth"}),
    )
    return env_vars


def main() -> None:
    """主入口:env → patch → 启动当前检出的 LangGraph postgres runtime。"""
    from deeptutor.runtime.testlab_env import testlab_ports
    port = testlab_ports(DEEP_ROOT)["langgraph"]
    print(f"🚀 Starting DeepTutor LangGraph API Server (:{port}, postgres)...")

    overrides = _build_env_overrides()
    os.environ.update(overrides)

    _register_runtime_postgres_alias()
    _patch_deltachannel_to_json_hook()
    _heal_case_gen_task_state()

    print("\n" + "=" * 60)
    print(f"📍 Server URL: http://127.0.0.1:{port}")
    print(f"📚 API Documentation: http://127.0.0.1:{port}/docs")
    print(f"🎨 Studio UI: http://127.0.0.1:{port}/ui")
    print(f"💚 Health Check: http://127.0.0.1:{port}/ok")
    print("=" * 60)

    try:
        # 与原平台 start_server_postgres.py 一致:直接 uvicorn 起
        # langgraph_api.server:app,loop="asyncio" + SelectorEventLoop。
        # 不能走 langgraph_api.cli.run_server——它在 Windows 会用 ProactorEventLoop,
        # psycopg 异步模式直接报错连接池起不来。
        import uvicorn

        log_config = {
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": {
                "default": {
                    "format": "%(asctime)s - %(name)s - %(levelname)s - %(message)s",
                }
            },
            "handlers": {
                "default": {
                    "formatter": "default",
                    "class": "logging.StreamHandler",
                    "stream": "ext://sys.stdout",
                }
            },
            "root": {"level": "INFO", "handlers": ["default"]},
            "loggers": {
                "uvicorn": {"level": "INFO"},
                "uvicorn.error": {"level": "INFO"},
                "uvicorn.access": {"level": "WARNING"},
            },
        }
        config = uvicorn.Config(
            "langgraph_api.server:app",
            host="0.0.0.0",
            port=port,
            reload=False,
            access_log=False,
            loop="asyncio",
            log_config=log_config,
        )
        server = uvicorn.Server(config)

        if sys.platform == "win32":
            import selectors

            def _selector_loop_factory():
                return asyncio.SelectorEventLoop(selectors.SelectSelector())

            asyncio.run(server.serve(), loop_factory=_selector_loop_factory)
        else:
            asyncio.run(server.serve())
    except KeyboardInterrupt:
        print("\n🛑 Server stopped by user")
    except Exception as e:  # noqa: BLE001
        print(f"❌ Server failed to start: {e}")
        import traceback

        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
