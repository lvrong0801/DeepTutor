from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from deeptutor.testlab_backend.models.android_test import AndroidTestScenario
from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.repositories.android_test_repo import AndroidTestScenarioRepository


@pytest.mark.asyncio
async def test_android_identifier_uses_the_globally_unique_sequence(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    first, second = uuid4(), uuid4()
    async with engine.begin() as db:
        await db.run_sync(Base.metadata.create_all)
    async with factory() as db:
        db.add(Project(id=first, identifier="ANDROID-ID-A", name="A", created_by=uuid4()))
        db.add(Project(id=second, identifier="ANDROID-ID-B", name="B", created_by=uuid4()))
        db.add(AndroidTestScenario(id=uuid4(), project_id=first, identifier="AS-1077", name="existing"))
        await db.commit()
        repo = AndroidTestScenarioRepository(db)
        lock = AsyncMock()
        monkeypatch.setattr(repo, "_acquire_xact_lock", lock)
        assert await repo.get_next_identifier(second) == "AS-1078"
        assert await repo.get_next_identifier(first) == "AS-1078"
        assert lock.await_args_list[0].args == ("android_scenario_identifier:global",)
    await engine.dispose()
