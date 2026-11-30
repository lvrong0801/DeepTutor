"""
RBAC Phase A 一次性回填脚本

幂等,可反复跑:
1. projects.owner_id IS NULL → owner_id = created_by
2. projects.owner_id 有值,但 project_members 缺 owner 行 → 自动 INSERT owner 记录

用法:
    .venv/Scripts/python.exe scripts/backfill_project_owner.py
"""

import asyncio
import sys
from pathlib import Path

# 把项目根加进 sys.path, 让脚本可以直接跑
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select, func  # noqa: E402

from deeptutor.testlab_backend.config.database import async_session_factory  # noqa: E402
from deeptutor.testlab_backend.models.project import Project  # noqa: E402
from deeptutor.testlab_backend.models.project_member import ProjectMember  # noqa: E402
from deeptutor.testlab_backend.security.permissions import PROJECT_ROLE_OWNER  # noqa: E402


async def backfill() -> None:
    """
    跑一次完整回填,输出统计。
    """
    async with async_session_factory() as session:
        # ---- 1) owner_id IS NULL 的项目,抄 created_by ----
        null_owner_result = await session.execute(
            select(Project).where(Project.owner_id.is_(None))
        )
        null_owner_projects = list(null_owner_result.scalars().all())
        for p in null_owner_projects:
            p.owner_id = p.created_by

        # ---- 2) 有 owner 但 project_members 缺 owner 行 → 补插 ----
        owner_result = await session.execute(
            select(Project).where(Project.owner_id.isnot(None))
        )
        projects_with_owner = list(owner_result.scalars().all())

        inserted = 0
        skipped = 0
        for p in projects_with_owner:
            existing = await session.execute(
                select(func.count())
                .select_from(ProjectMember)
                .where(
                    ProjectMember.project_id == p.id,
                    ProjectMember.user_id == p.owner_id,
                )
            )
            if existing.scalar_one() > 0:
                skipped += 1
                continue
            session.add(
                ProjectMember(
                    project_id=p.id,
                    user_id=p.owner_id,
                    role=PROJECT_ROLE_OWNER,
                    invited_by=None,
                )
            )
            inserted += 1

        await session.commit()

        print("=" * 60)
        print("RBAC Phase A 回填完成")
        print(f"  - 修复 owner_id 为 NULL 的项目数: {len(null_owner_projects)}")
        print(f"  - 已存在 owner 行的(跳过): {skipped}")
        print(f"  - 新插入 project_members(owner) 行数: {inserted}")
        print(f"  - 处理项目总数: {len(projects_with_owner)}")
        print("=" * 60)


if __name__ == "__main__":
    asyncio.run(backfill())
