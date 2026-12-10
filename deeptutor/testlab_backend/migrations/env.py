"""Alembic environment for the standalone skill-evolution schema migration."""

import asyncio
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context


PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = None
VERSION_TABLE = config.get_main_option("version_table", "skill_evolution_alembic_version")


def run_migrations_offline() -> None:
    """Render SQL from the configured URI without opening a DB connection."""
    from deeptutor.testlab_backend.config.settings import settings

    context.configure(
        url=settings.postgres_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        version_table=VERSION_TABLE,
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        version_table=VERSION_TABLE,
    )

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    from deeptutor.testlab_backend.config.database import engine

    try:
        async with engine.connect() as connection:
            await connection.run_sync(do_run_migrations)
    finally:
        await engine.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
elif "connection" in config.attributes:
    # The deployment orchestrator uses one async/sync transaction. Reusing this
    # connection avoids nested asyncio.run() and an unrelated second connection.
    do_run_migrations(config.attributes["connection"])
else:
    run_migrations_online()
