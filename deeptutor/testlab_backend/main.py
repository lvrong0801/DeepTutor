"""
AI 自动化测试平台主入口

FastAPI 应用程序入口点(当前仅包含测试用例功能域)
"""

import sys

if sys.platform == "win32":
    # Windows 控制台默认 GBK,打印 emoji/特殊字符会抛 UnicodeEncodeError
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select

from deeptutor.testlab_backend.api import api_router
from deeptutor.testlab_backend.config.settings import settings
from deeptutor.testlab_backend.config.database import engine, async_session_factory
from deeptutor.testlab_backend.middleware.rate_limiter import RateLimiterMiddleware
from deeptutor.testlab_backend.middleware.error_handler import setup_exception_handlers
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.provider.models import (  # noqa: F401
    DomainRunGrant, DomainOperationCall, DomainEventReceipt, DomainBridgeCursor,
)
from deeptutor.testlab_backend.models.user import User

# Import all models DIRECTLY from their modules (not through __init__.py)
# This ensures correct initialization order for SQLAlchemy foreign key resolution
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.folder import Folder
from deeptutor.testlab_backend.models.folder_type import FolderType
from deeptutor.testlab_backend.models.team import Team
from deeptutor.testlab_backend.models.test_case import TestCase, TestStep, Tag, TestCaseTag
from deeptutor.testlab_backend.models.test_run import TestRun, TestRunTestCase
from deeptutor.testlab_backend.models.test_result import TestResult, TestStepResult
from deeptutor.testlab_backend.models.attachment import Attachment
from deeptutor.testlab_backend.models.configuration import Configuration
from deeptutor.testlab_backend.models.test_plan import TestPlan
from deeptutor.testlab_backend.models.api_test import APITest, APITestRun, APITestResult
from deeptutor.testlab_backend.models.api_endpoint import APIEndpoint
from deeptutor.testlab_backend.models.test_scenario import (
    TestScenario,
    ScenarioStep,
    StepDataMapping,
    ScenarioVariable,
    ScenarioRun,
    ScenarioStepResult,
)
from deeptutor.testlab_backend.models.pentest import Pentest, PentestReport, PentestVulnerability
from deeptutor.testlab_backend.models.android_test import AndroidTestScenario
from deeptutor.testlab_backend.models.skill_package import SkillPackage, SkillAgentBinding, MCPServer, MCPAgentBinding
from deeptutor.testlab_backend.models.web_test import WebTest, WebTestRun, WebTestResult
from deeptutor.testlab_backend.models.web_function import WebFunction, WebSubFunction
from deeptutor.testlab_backend.models.dataset import Dataset  # noqa: F401  (create_all 建表需先 import)
from deeptutor.testlab_backend.models.case_gen_runtime import (  # noqa: F401
    CaseGenBackendOwner,
    CaseGenTaskState,
)
from deeptutor.testlab_backend.models.infra_target import InfraTarget  # noqa: F401
from deeptutor.testlab_backend.models.llm_env_profile import LlmEnvProfile  # noqa: F401
from deeptutor.testlab_backend.models.perf_test import PerfScenario, PerfRun  # noqa: F401
from deeptutor.testlab_backend.models.scheduled_task import ScheduledTask, ScheduledTaskRun  # noqa: F401
from deeptutor.testlab_backend.models.skill_evolution import (  # noqa: F401
    SkillDeployment,
    SkillEvaluation,
    SkillEvolutionJob,
    SkillExperienceCapture,
    SkillLearningPolicy,
    SkillRevision,
)
from deeptutor.testlab_backend.models.testcase_gen import (
    TCAnalysisBatch,
    TCScenario,
    TCTestPoint,
    TCLibraryCase,
    TCDocument,
    TCTask,
    TCTaskEvent,
)

# 默认演示项目/文件夹(供测试用例 Agent 的上下文使用)
DEFAULT_PROJECT_IDENTIFIER = "PR-0001"
DEFAULT_PROJECT_NAME = "演示项目"
DEFAULT_FOLDER_ID = "00000000-0000-0000-0000-000000000101"
DEFAULT_FOLDER_NAME = "默认目录"

# DSH owns message state; the legacy message-reducer hook is intentionally absent.


async def ensure_default_user():
    """Never create or reset a password during ordinary application startup.

    Authenticated deployments create the administrator through migrate_testlab.py.
    Startup validates that this exact user is an active administrator with a
    supported bcrypt hash. Existing hashes are never replaced here.
    """
    from deeptutor.testlab_backend.config.database import async_session_factory
    from deeptutor.testlab_backend.security.password import is_bcrypt_hash

    async with async_session_factory() as session:
        user = await session.get(User, UUID(settings.default_user_id))
        if user is None and not settings.auth_disabled:
            raise RuntimeError(
                "认证已启用但管理员不存在；请先执行显式数据库初始化。"
                "应用启动不会创建、重置或打印默认口令"
            )
        if user is not None and not settings.auth_disabled and not user.is_active:
            raise RuntimeError("默认管理员已停用；请显式恢复，启动不会自动修复")
        if user is not None and not settings.auth_disabled and (
            user.role != "admin" or not is_bcrypt_hash(user.password_hash)
        ):
            raise RuntimeError("默认管理员角色或密码哈希不符合认证要求；请显式迁移，启动不会自动修复")
        if settings.auth_disabled and user is not None and not user.is_active:
            raise RuntimeError("免登使用的默认用户已停用；请显式恢复，不会自动建用户或改密码")


async def ensure_default_project_folder():
    """确保演示项目与默认文件夹存在(测试用例 Agent 上下文的默认归属)"""
    async with async_session_factory() as session:
        result = await session.execute(
            select(Project).where(Project.identifier == DEFAULT_PROJECT_IDENTIFIER)
        )
        project = result.scalar_one_or_none()

        if not project:
            project = Project(
                identifier=DEFAULT_PROJECT_IDENTIFIER,
                name=DEFAULT_PROJECT_NAME,
                description="系统自动创建的演示项目,用于测试用例自动生成",
                created_by=UUID(settings.default_user_id),
            )
            session.add(project)
            await session.flush()
            print(f"[OK] Created default project: {DEFAULT_PROJECT_IDENTIFIER} / {DEFAULT_PROJECT_NAME}")

        result = await session.execute(
            select(Folder).where(Folder.id == UUID(DEFAULT_FOLDER_ID))
        )
        folder = result.scalar_one_or_none()

        if not folder:
            folder = Folder(
                id=UUID(DEFAULT_FOLDER_ID),
                project_id=project.id,
                parent_id=None,
                name=DEFAULT_FOLDER_NAME,
                description="系统自动创建的默认测试用例根目录",
                folder_type=FolderType.TEST_CASE,
            )
            session.add(folder)
            print(f"[OK] Created default folder: {DEFAULT_FOLDER_ID}")

        await session.commit()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理:启动时初始化数据库,关闭时清理资源"""
    # 创建数据库表(开发环境)
    if settings.debug:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    # 确保基础数据存在
    await ensure_default_user()
    await ensure_default_project_folder()

    # 重启恢复:遗留 running 任务标记为 error
    from deeptutor.testlab_backend.services.testcase_pipeline import recover_running_tasks

    await recover_running_tasks()

    # API case generation runs only on this backend. After a real backend
    # restart its former asyncio runners cannot still be alive.
    from deeptutor.testlab_backend.services.case_gen_state import heal_stale_task_states

    await heal_stale_task_states()
    from deeptutor.testlab_backend.services.case_gen_state import stop_task_owner

    from deeptutor.testlab_backend.services.web_case_runner import recover_web_runs

    await recover_web_runs()

    from deeptutor.testlab_backend.services.skill_evolution_service import (
        initialize_skill_evolution,
    )

    await initialize_skill_evolution()

    # 内置 MCP 服务(rag)的启动命令由代码维护,失效时自动回填占位符写法
    from deeptutor.testlab_backend.services.mcp_launcher import ensure_builtin_launch_specs

    await ensure_builtin_launch_specs()

    # 定时测试任务调度器:装载全部 active 任务到 APScheduler
    from deeptutor.testlab_backend.services import task_scheduler

    task_scheduler.start()
    await task_scheduler.load_all()

    try:
        yield
    finally:
        try:
            task_scheduler.shutdown()
        finally:
            await stop_task_owner()

    # 关闭 PostgreSQL 连接池
    await engine.dispose()


def create_app() -> FastAPI:
    """创建 FastAPI 应用实例"""
    app = FastAPI(
        title=settings.app_name,
        description="""
# AI 自动化测试平台 API

当前提供测试用例管理功能(项目/文件夹/测试用例)。

## API 版本

当前版本: v2
        """,
        version=settings.app_version,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.add_middleware(RateLimiterMiddleware)

    setup_exception_handlers(app)

    app.include_router(api_router)

    @app.get("/health", tags=["系统"])
    async def health_check():
        """健康检查"""
        return {
            "status": "healthy",
            "app_name": settings.app_name,
            "version": settings.app_version,
        }

    @app.get("/", tags=["系统"])
    async def root():
        """API 根路径"""
        return {
            "message": "AI 自动化测试平台 API",
            "docs": "/docs",
            "version": settings.app_version,
        }

    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=settings.app_port)
