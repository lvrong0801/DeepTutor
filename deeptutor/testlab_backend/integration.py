"""
测试平台后端融合适配层
======================

把 ai-automatic-test-platform 的 backend(app 包,现为本包
``deeptutor.testlab_backend``)挂载进 DeepTutor 主应用:

- ``mount_testlab_backend(app)`` — 注册 /api/v2 路由、异常处理器,
  以及仅作用于 /api/v2 前缀的限流中间件(不影响基座自身接口)。
- ``startup_testlab_backend()`` / ``shutdown_testlab_backend()`` —
  供主应用 lifespan 调用的启动/收尾(建表、默认数据、任务恢复、
  内置 MCP 启动规格、定时调度器、连接池释放)。

配置来源:测试平台项目根的 .env(见 config.settings._ROOT_ENV),
因此 PostgreSQL / MongoDB / MinIO / LLM 等与原平台完全一致。
"""

from __future__ import annotations

import logging

from fastapi import FastAPI

logger = logging.getLogger(__name__)

_API_PREFIX = "/api/v2"


# DSH owns message state. No legacy message-reducer hook is installed here.

def mount_testlab_backend(app: FastAPI) -> None:
    """把测试平台 /api/v2 路由与配套中间件挂到 DeepTutor 主应用。"""
    from deeptutor.testlab_backend.api import api_router
    from deeptutor.testlab_backend.middleware.error_handler import (
        setup_exception_handlers,
    )
    from deeptutor.testlab_backend.middleware.rate_limiter import (
        RateLimiterMiddleware,
    )

    class TestlabScopedRateLimiter(RateLimiterMiddleware):
        """只对 /api/v2 限流,基座自身接口不受影响。"""

        async def dispatch(self, request, call_next):  # type: ignore[override]
            if not request.url.path.startswith(_API_PREFIX):
                return await call_next(request)
            return await super().dispatch(request, call_next)

    setup_exception_handlers(app)
    app.add_middleware(TestlabScopedRateLimiter)
    app.include_router(api_router)
    logger.info("testlab: /api/v2 backend mounted")


async def startup_testlab_backend(app: FastAPI) -> None:
    """原平台 lifespan 的启动段(建表、默认数据、任务恢复、调度器)。"""
    from deeptutor.testlab_backend.config.database import engine
    from deeptutor.testlab_backend.config.settings import settings
    from deeptutor.testlab_backend.models.base import Base
    from deeptutor.testlab_backend.models.case_gen_runtime import (  # noqa: F401
        CaseGenBackendOwner,
        CaseGenTaskState,
    )
    from deeptutor.testlab_backend.provider.models import (  # noqa: F401
        DomainBridgeCursor,
        DomainEventReceipt,
        DomainOperationCall,
        DomainRunGrant,
    )

    # 建表(开发环境),与原 main.py 行为一致
    if settings.debug:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    from deeptutor.testlab_backend.main import (  # noqa: E501 复用原入口逻辑
        ensure_default_project_folder,
        ensure_default_user,
    )

    await ensure_default_user()
    await ensure_default_project_folder()

    # 重启恢复:遗留 running 任务标记为 error
    from deeptutor.testlab_backend.services.testcase_pipeline import (
        recover_running_tasks,
    )

    await recover_running_tasks()

    # This integrated :8200 service, not the legacy standalone main.py, owns
    # API case generation runners and their durable event history.
    from deeptutor.testlab_backend.services.case_gen_state import heal_stale_task_states

    await heal_stale_task_states()

    # Web 独立执行与统一聚合共用恢复入口。只处理已证明登记所有者失效的运行；
    # 不按运行时长终止进程，也不自动执行任何以前遗留的套件。
    from deeptutor.testlab_backend.services.web_case_runner import recover_web_runs

    recovery = await recover_web_runs()
    logger.info("testlab: Web 运行恢复扫描完成: %s", recovery)

    from deeptutor.testlab_backend.services.skill_evolution_service import (
        initialize_skill_evolution,
    )

    await initialize_skill_evolution()

    # 内置 MCP 服务(rag)的启动命令由代码维护,失效时自动回填占位符写法
    from deeptutor.testlab_backend.services.mcp_launcher import (
        ensure_builtin_launch_specs,
    )

    await ensure_builtin_launch_specs()

    # 定时测试任务调度器:装载全部 active 任务到 APScheduler
    from deeptutor.testlab_backend.services import task_scheduler

    task_scheduler.start()
    await task_scheduler.load_all()
    app.state.testlab_scheduler = task_scheduler


async def shutdown_testlab_backend(app: FastAPI) -> None:
    """原平台 lifespan 的收尾段(调度器停止、连接池释放)。"""
    from deeptutor.testlab_backend.config.database import engine
    from deeptutor.testlab_backend.services import task_scheduler

    try:
        try:
            task_scheduler.shutdown()
        except Exception:  # pragma: no cover
            logger.exception("testlab: scheduler shutdown failed")
    finally:
        from deeptutor.testlab_backend.services.case_gen_state import stop_task_owner

        await stop_task_owner()
    await engine.dispose()
    logger.info("testlab: backend shutdown complete")
