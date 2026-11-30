from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from deeptutor.testlab_backend.models.base import Base
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.web_function import WebFunction, WebSubFunction
from deeptutor.testlab_backend.models.web_test import WebTestRun  # noqa: F401
from deeptutor.testlab_backend.repositories.web_function_repo import (
    WebFunctionRepository,
    WebSubFunctionRepository,
)


@pytest.mark.asyncio
async def test_web_function_and_sub_function_identifiers_are_globally_unique(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    first, second = uuid4(), uuid4()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with factory() as db:
        db.add(Project(id=first, identifier="WEB-ID-A", name="A", created_by=uuid4()))
        db.add(Project(id=second, identifier="WEB-ID-B", name="B", created_by=uuid4()))
        db.add(WebFunction(
            id=uuid4(), project_id=first, identifier="WF-1077", name="existing", display_name="existing",
        ))
        db.add(WebSubFunction(
            id=uuid4(), project_id=first, function_id=uuid4(), identifier="WSF-1088",
            name="existing-scene", display_name="existing-scene",
        ))
        await db.commit()
        function_repo = WebFunctionRepository(db)
        sub_repo = WebSubFunctionRepository(db)
        function_lock = AsyncMock()
        sub_lock = AsyncMock()
        monkeypatch.setattr(function_repo, "_acquire_xact_lock", function_lock)
        monkeypatch.setattr(sub_repo, "_acquire_xact_lock", sub_lock)
        assert await function_repo.get_next_identifier(second) == "WF-1078"
        assert await function_repo.get_next_identifier(first) == "WF-1078"
        assert await sub_repo.get_next_identifier(second) == "WSF-1089"
        assert await sub_repo.get_next_identifier(first) == "WSF-1089"
        assert function_lock.await_args_list[0].args == ("wf_identifier:global",)
        assert sub_lock.await_args_list[0].args == ("wsf_identifier:global",)
    await engine.dispose()
