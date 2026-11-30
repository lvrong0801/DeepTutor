"""Android 测试场景服务。"""

from typing import Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.models.android_test import AndroidTestScenario
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.repositories.android_test_repo import AndroidTestScenarioRepository
from deeptutor.testlab_backend.repositories.project_repo import ProjectRepository
from deeptutor.testlab_backend.services.scenario_order import next_scenario_position, reorder_scenario_group
from deeptutor.testlab_backend.utils.exceptions import NotFoundException


class AndroidTestService:
    """Android 测试服务。"""

    def __init__(self, session: AsyncSession):
        self.session = session
        self.repo = AndroidTestScenarioRepository(session)
        self.project_repo = ProjectRepository(session)

    async def _get_project(self, project_identifier: str):
        project = await self.project_repo.get_by_identifier(project_identifier)
        if not project:
            raise NotFoundException(resource_type="项目", resource_id=project_identifier)
        return project

    def _to_dict(self, item: AndroidTestScenario) -> dict:
        return {
            "id": str(item.id),
            "identifier": item.identifier,
            "project_id": str(item.project_id),
            "folder_id": str(item.folder_id) if item.folder_id else None,
            "name": item.name,
            "description": item.description,
            "priority": item.priority,
            "tags": item.tags or [],
            "app_package": item.app_package,
            "device_id": item.device_id,
            "apk_path": item.apk_path,
            "status": item.status,
            "sort_order": item.sort_order,
            "total_test_runs": item.total_test_runs,
            "last_run_status": item.last_run_status,
            "custom_config": item.custom_config,
            "script_path": item.script_path,
            "created_at": item.created_at.isoformat() if item.created_at else None,
            "updated_at": item.updated_at.isoformat() if item.updated_at else None,
        }

    async def create_scenario(
        self,
        project_identifier: str,
        name: str,
        description: Optional[str] = None,
        priority: str = "P1",
        tags: Optional[list[str]] = None,
        folder_id: Optional[str] = None,
        app_package: Optional[str] = None,
        device_id: Optional[str] = None,
        apk_path: Optional[str] = None,
        custom_config: Optional[dict] = None,
    ) -> dict:
        project = await self._get_project(project_identifier)
        # 先锁项目，再生成编号和位置，跟整组排序使用同一锁顺序。
        await self.session.execute(select(Project).where(Project.id == project.id).with_for_update())
        identifier = await self.repo.get_next_identifier(project.id)
        next_position = await next_scenario_position(
            self.session, model=AndroidTestScenario,
            scene=AndroidTestScenario(project_id=project.id, folder_id=UUID(folder_id) if folder_id else None),
            scope="project",
        )
        item = await self.repo.create(
            project_id=project.id,
            folder_id=UUID(folder_id) if folder_id else None,
            identifier=identifier,
            name=name,
            description=description,
            priority=priority,
            tags=tags or [],
            app_package=app_package,
            device_id=device_id,
            apk_path=apk_path,
            custom_config=custom_config,
            sort_order=next_position,
        )
        return self._to_dict(item)

    async def list_scenarios(
        self,
        project_identifier: str,
        offset: int = 0,
        limit: int = 20,
        search: Optional[str] = None,
    ) -> dict:
        project = await self._get_project(project_identifier)
        items, total = await self.repo.get_by_project(project.id, offset=offset, limit=limit, search=search)
        return {"items": [self._to_dict(item) for item in items], "total": total, "page": offset // limit + 1 if limit else 1, "page_size": limit}

    async def reorder_scenarios(
        self,
        project_identifier: str,
        items: list[dict[str, str | None]],
    ) -> dict:
        return await reorder_scenario_group(
            self.session,
            model=AndroidTestScenario,
            project_identifier=project_identifier,
            items=items,
            scope="project",
        )

    async def get_scenario(self, scenario_id: str) -> dict:
        item = await self.repo.get_by_id(UUID(scenario_id))
        if not item:
            raise NotFoundException(resource_type="Android 测试场景", resource_id=scenario_id)
        return self._to_dict(item)

    async def delete_scenario(self, scenario_id: str) -> bool:
        item = await self.repo.get_by_id(UUID(scenario_id))
        if not item:
            raise NotFoundException(resource_type="Android 测试场景", resource_id=scenario_id)
        await self.repo.delete(item)
        return True
