from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from deeptutor.testlab_backend.models.folder_type import FolderType
from deeptutor.testlab_backend.repositories.folder_repo import FolderRepository
from deeptutor.testlab_backend.services.folder_service import FolderService


@pytest.mark.asyncio
async def test_endpoint_counts_use_direct_and_recursive_database_aggregates():
    folder_id = uuid4()
    session = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(one=lambda: (2, 7)))
    )
    repository = FolderRepository.__new__(FolderRepository)
    repository.session = session

    direct, recursive = await repository._get_api_endpoint_counts(folder_id)

    assert (direct, recursive) == (2, 7)
    statement = session.execute.await_args.args[0]
    compiled = str(statement.compile(dialect=postgresql.dialect()))
    parameters = statement.compile(dialect=postgresql.dialect()).params
    assert "WITH RECURSIVE folder_endpoint_tree" in compiled
    assert "JOIN folder_endpoint_tree ON" in compiled
    assert "api_endpoints.folder_id = folder_endpoint_tree.id" in compiled
    assert all(folder_id == value for value in parameters.values())


@pytest.mark.asyncio
async def test_api_folder_response_exposes_counts_without_subtree_endpoint_details():
    folder_id = uuid4()
    endpoint = SimpleNamespace(
        id=uuid4(), display_name="GET /items", method="GET", path="/items",
        tag_group="items", total_test_cases=0, total_test_runs=0,
    )
    service = FolderService.__new__(FolderService)
    service.session = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(
            scalars=lambda: SimpleNamespace(all=lambda: [endpoint])
        ))
    )
    service.repo = SimpleNamespace(get_with_counts=AsyncMock(return_value={
        "direct_cases_count": 0,
        "cases_count": 0,
        "sub_folders_count": 3,
        "direct_api_endpoints_count": 1,
        "api_endpoints_count": 8,
    }))
    folder = SimpleNamespace(
        id=folder_id, project_id=uuid4(), parent_id=None,
        name="directory", description=None, folder_type=FolderType.API_TEST,
    )

    result = await service._folder_to_info(folder, "PR-test")

    assert result.direct_api_endpoints_count == 1
    assert result.api_endpoints_count == 8
    assert len(result.api_endpoints or []) == 1


@pytest.mark.asyncio
async def test_non_api_folder_does_not_query_endpoint_aggregates():
    repository = FolderRepository.__new__(FolderRepository)
    repository.session = SimpleNamespace(
        execute=AsyncMock(side_effect=lambda *_args: SimpleNamespace(scalar_one=lambda: 0))
    )
    folder = SimpleNamespace(id=uuid4(), folder_type=FolderType.WEB_TEST)
    repository.get_by_id = AsyncMock(return_value=folder)
    repository._get_total_cases_count = AsyncMock(return_value=0)
    repository._get_api_endpoint_counts = AsyncMock(return_value=(0, 0))

    counts = await repository.get_with_counts(folder.id)

    assert counts is not None
    assert counts["direct_api_endpoints_count"] == 0
    assert counts["api_endpoints_count"] == 0
    repository._get_api_endpoint_counts.assert_not_awaited()
