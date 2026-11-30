from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from uuid import uuid4

from deeptutor.testlab_backend.models.folder_type import FolderType
from deeptutor.testlab_backend.schemas.folder import FolderCreate, FolderMove
from deeptutor.testlab_backend.services.folder_service import FolderService
from deeptutor.testlab_backend.utils.exceptions import BadRequestException


def _project():
    return SimpleNamespace(id=uuid4())


def _parent(project, *, parent_id=None, folder_type=FolderType.WEB_TEST):
    return SimpleNamespace(id=uuid4(), project_id=project.id, parent_id=parent_id, folder_type=folder_type)


def _service(project, parent):
    service = FolderService.__new__(FolderService)
    service._get_project_by_identifier = AsyncMock(return_value=project)
    service.repo = SimpleNamespace(
        get_by_id=AsyncMock(return_value=parent),
        create=AsyncMock(side_effect=lambda **kwargs: SimpleNamespace(**kwargs)),
        move_folder=AsyncMock(),
    )
    service._folder_to_info = AsyncMock(side_effect=lambda folder, _: folder)
    return service


@pytest.mark.asyncio
async def test_web_root_can_create_a_second_level_folder():
    project = _project()
    root = _parent(project)
    service = _service(project, root)
    result = await service.create_folder("PR-isolated", FolderCreate(
        name="二级登录", parent_id=root.id, folder_type=FolderType.WEB_TEST,
    ))
    assert result.parent_id == root.id
    assert result.project_id == project.id
    assert result.folder_type == FolderType.WEB_TEST


@pytest.mark.asyncio
async def test_third_level_and_cross_type_folders_are_rejected_before_write():
    for parent in (
        _parent(_project(), parent_id=uuid4()),
        _parent(_project(), folder_type=FolderType.API_TEST),
    ):
        project = _project()
        parent.project_id = project.id
        service = _service(project, parent)
        with pytest.raises(BadRequestException):
            await service.create_folder("PR-isolated", FolderCreate(
                name="非法下级", parent_id=parent.id, folder_type=FolderType.WEB_TEST,
            ))
        service.repo.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_parent_from_another_project_is_rejected():
    project, parent = _project(), _parent(_project())
    service = _service(project, parent)
    with pytest.raises(BadRequestException):
        await service.create_folder("PR-isolated", FolderCreate(
            name="跨项目下级", parent_id=parent.id, folder_type=FolderType.WEB_TEST,
        ))
    service.repo.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_web_folder_cannot_move_to_a_second_level_parent():
    project = _project()
    child_parent = _parent(project, parent_id=uuid4())
    current_root = _parent(project)
    service = _service(project, current_root)
    service.repo.get_by_id = AsyncMock(side_effect=[current_root, child_parent])
    with pytest.raises(BadRequestException):
        await service.move_folder("PR-isolated", current_root.id, FolderMove(parent_id=child_parent.id))
    service.repo.move_folder.assert_not_awaited()
