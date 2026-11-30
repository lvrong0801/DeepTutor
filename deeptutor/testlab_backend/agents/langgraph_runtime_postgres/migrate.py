"""Wrapper for migration execution (for testing the Go server)."""

import asyncio
from pathlib import Path

from . import database
from .database import (
    create_pool,
    migrate,
    migrate_vector_index,
)
# fmt: off  MC8yOmFIVnBZMlhsa0pYb2phTTZNVlJ2YWc9PTpiZTY2YzA4YQ==


async def migrate_for_tests():
    database._pg_pool = create_pool()
    database.config.MIGRATIONS_PATH = Path(__file__).parent / ".." / "migrations"
    # confirm connectivity
    await database._pg_pool.open(wait=True)

    await migrate()
    await migrate_vector_index()


if __name__ == "__main__":
    asyncio.run(migrate_for_tests())
# fmt: off  MS8yOmFIVnBZMlhsa0pYb2phTTZNVlJ2YWc9PTpiZTY2YzA4YQ==
