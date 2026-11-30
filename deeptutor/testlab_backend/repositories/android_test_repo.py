"""Android 测试场景仓储。"""

import re
from typing import Optional
from uuid import UUID

from sqlalchemy import Integer, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.models.android_test import AndroidTestScenario
from deeptutor.testlab_backend.repositories.base import BaseRepository


class AndroidTestScenarioRepository(BaseRepository[AndroidTestScenario]):
    """Android 测试场景仓储类。"""

    def __init__(self, session: AsyncSession):
        super().__init__(AndroidTestScenario, session)

    async def get_by_project(
        self,
        project_id: UUID,
        offset: int = 0,
        limit: int = 20,
        search: Optional[str] = None,
    ) -> tuple[list[AndroidTestScenario], int]:
        query = select(AndroidTestScenario).where(AndroidTestScenario.project_id == project_id)
        if search:
            query = query.where(
                (AndroidTestScenario.name.ilike(f"%{search}%"))
                | (AndroidTestScenario.identifier.ilike(f"%{search}%"))
                | (AndroidTestScenario.description.ilike(f"%{search}%"))
            )
        count = await self.session.execute(select(func.count()).select_from(query.subquery()))
        total = count.scalar_one()
        query = query.order_by(
            AndroidTestScenario.sort_order,
            AndroidTestScenario.created_at.desc(),
            AndroidTestScenario.id,
        )
        query = query.offset(offset).limit(limit)
        result = await self.session.execute(query)
        return list(result.scalars().all()), total

    async def get_next_identifier(self, project_id: UUID) -> str:
        # identifier is globally unique (not project-scoped). A project-local
        # maximum such as AS-1001 collides with every other project's first row.
        await self._acquire_xact_lock("android_scenario_identifier:global")
        if self.session.bind.dialect.name == "sqlite":
            # SQLite does not provide PostgreSQL's ~ or regexp_replace. Only
            # fixtures use this branch; the production PostgreSQL query remains
            # a single projected maximum over the globally unique identifiers.
            rows = (await self.session.execute(select(AndroidTestScenario.identifier))).scalars().all()
            numbers = [int(value[3:]) for value in rows if re.fullmatch(r"AS-\d+", value or "")]
            max_number = max(numbers, default=1000)
            return f"AS-{max_number + 1}"
        numeric_part = cast(func.regexp_replace(AndroidTestScenario.identifier, r"^\D+", ""), Integer)
        result = await self.session.execute(
            select(func.max(numeric_part))
            .where(AndroidTestScenario.identifier.op("~")(r"^AS-\d+$"))
        )
        max_number = result.scalar_one_or_none()
        return f"AS-{(max_number or 1000) + 1}"
