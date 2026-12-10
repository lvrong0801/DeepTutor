"""Safe TestLab business-schema setup and startup verification.

The implementation is deliberately separate from the third-party LangGraph
runtime: its own migrations remain the responsibility of that licensed runtime.
"""
from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect
from sqlalchemy.engine import Connection

from deeptutor.testlab_backend.config.database import engine
from deeptutor.testlab_backend.config.settings import settings
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.services.skill_registry import AGENT_SKILL_TARGETS

VERSION_TABLE = "skill_evolution_alembic_version"
_PRESERVED_TABLES = {"checkpoint_blobs", "checkpoint_migrations", "checkpoint_writes", "checkpoints", "store"}


def _alembic_config(version_table: str, connection: Connection | None = None) -> Config:
    root = Path(__file__).resolve().parents[2]
    config = Config()
    config.set_main_option("script_location", str(root / "deeptutor" / "testlab_backend" / "migrations"))
    config.set_main_option("version_table", version_table)
    if connection is not None:
        config.attributes["connection"] = connection
    return config


class MigrationSafetyError(RuntimeError):
    """An existing schema requires human migration review."""


def create_empty_baseline(sync_connection: Connection, *, new_database: bool) -> None:
    tables = set(inspect(sync_connection).get_table_names())
    if new_database:
        unexpected = tables - {VERSION_TABLE} - _PRESERVED_TABLES
        if unexpected:
            raise MigrationSafetyError(f"显式初始化只允许空业务库；发现已有表：{sorted(unexpected)}")
        # Import only after the empty-schema decision. Never use this as implicit
        # startup behaviour on an existing database.
        load_business_models()
        Base.metadata.create_all(sync_connection)
        # History revisions contain additions to tables that already exist in the
        # final ORM baseline. Stamp this empty deployment instead of replaying them.
        command.stamp(_alembic_config(VERSION_TABLE, sync_connection), "head")
        return
    if "users" not in tables:
        raise MigrationSafetyError("未识别到 TestLab 业务库且未指定显式初始化，拒绝创建新基线")
    context = MigrationContext.configure(sync_connection, opts={"version_table": VERSION_TABLE})
    if context.get_current_revision() is None:
        raise MigrationSafetyError("已有业务库没有 Alembic 版本记录；请备份并人工核对迁移基线")


def verify_migration_heads(sync_connection: Connection) -> None:
    config = _alembic_config(VERSION_TABLE)
    expected = set(ScriptDirectory.from_config(config).get_heads())
    context = MigrationContext.configure(sync_connection, opts={"version_table": VERSION_TABLE})
    actual = set(context.get_current_heads())
    if actual != expected:
        raise MigrationSafetyError(f"TestLab 业务迁移未收敛：期望 {sorted(expected)}，实际 {sorted(actual)}")


def load_business_models() -> None:
    """Import every ORM module, in the same dependency order as application startup."""
    # Import the application model registration, not the abbreviated models package.
    import deeptutor.testlab_backend.main  # noqa: F401
    required = {
        "api_case", "api_scenario", "case_gen_runtime", "dataset", "gpu_monitor",
        "llm_env_profile", "scheduled_task", "skill_evolution", "skill_package", "testcase_gen",
    }
    import importlib
    for name in sorted(required):
        importlib.import_module(f"deeptutor.testlab_backend.models.{name}")


def verify_runtime_assets() -> None:
    from deeptutor.testlab_backend.services.skill_registry import scan_group_skills
    # chat_agent handles an empty optional-methodology section in its profile.
    # Every specialized agent requires at least one tracked native skill.
    missing = [
        info["group"]
        for agent, info in AGENT_SKILL_TARGETS.items()
        if agent != "chat_agent" and not scan_group_skills(info["group"])
    ]
    if missing:
        raise MigrationSafetyError(f"发布包缺少 Agent 技能：{sorted(missing)}")


async def initialize_business_database(*, new_database: bool, admin_password: str) -> None:
    if len(admin_password) < 12:
        raise MigrationSafetyError("管理员密码至少 12 个字符；密码不会写入日志")
    if settings.auth_disabled:
        raise MigrationSafetyError("初始化需要 AUTH_DISABLED=false；禁止启用登录后创建固定密码用户")
    from deeptutor.testlab_backend.main import ensure_default_project_folder
    from deeptutor.testlab_backend.security.password import hash_password
    from deeptutor.testlab_backend.models.user import User
    from sqlalchemy import select
    from uuid import UUID

    try:
        async with engine.connect() as connection:
            # Alembic command owns its begin/commit boundary; do not pretend its
            # multiple commands are one atomic outer transaction.
            await connection.run_sync(create_empty_baseline, new_database=new_database)
            def migrate(sync_connection: Connection) -> None:
                command.upgrade(_alembic_config(VERSION_TABLE, sync_connection), "head")
            await connection.run_sync(migrate)
            await connection.run_sync(verify_migration_heads)
            result = await connection.execute(select(User).where(User.email == settings.default_user_email))
            if result.scalar_one_or_none() is not None:
                raise MigrationSafetyError("管理员已存在；不会由初始化重置其密码")
            connection.sync_session.add(User(
                id=UUID(settings.default_user_id), email=settings.default_user_email,
                username=settings.default_user_name, password_hash=hash_password(admin_password),
                is_active=True, role="admin",
            ))
            await connection.commit()
        await ensure_default_project_folder()
        verify_runtime_assets()
    finally:
        await engine.dispose()


def initialization_message() -> str:
    return "TestLab business schema initialized. The separately licensed LangGraph runtime owns its migrations."
