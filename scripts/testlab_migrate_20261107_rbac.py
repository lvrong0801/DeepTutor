"""一次性迁移:RBAC Phase A 数据模型升级

- users.role                  VARCHAR(20) NOT NULL DEFAULT 'user' + CHECK + INDEX
- projects.owner_id           UUID 引用 users(id) ON DELETE SET NULL + INDEX
- 新增 project_members 表    (id, project_id, user_id, role, invited_by, created_at, updated_at)

全部 IF NOT EXISTS, 幂等, 可重复执行;跑完即弃。

用法:
    .venv/Scripts/python.exe scripts/testlab_migrate_20261107_rbac.py
"""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlalchemy import text  # noqa: E402

from deeptutor.testlab_backend.config.database import engine  # noqa: E402


DDL = [
    # users.role
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS role VARCHAR(20) NOT NULL DEFAULT 'user'",
    "CREATE INDEX IF NOT EXISTS idx_users_role ON users (role)",
    # CHECK 约束不能直接 IF NOT EXISTS PostgreSQL < 12;用 pg_constraint 检查
    """
    DO $$
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint WHERE conname = 'chk_users_role'
        ) THEN
            ALTER TABLE users
            ADD CONSTRAINT chk_users_role CHECK (role IN ('admin', 'user')) NOT VALID;
            ALTER TABLE users VALIDATE CONSTRAINT chk_users_role;
        END IF;
    END $$;
    """,

    # projects.owner_id
    "ALTER TABLE projects ADD COLUMN IF NOT EXISTS owner_id UUID",
    """
    DO $$
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint WHERE conname = 'fk_projects_owner_id'
        ) THEN
            ALTER TABLE projects
            ADD CONSTRAINT fk_projects_owner_id
            FOREIGN KEY (owner_id) REFERENCES users(id) ON DELETE SET NULL;
        END IF;
    END $$;
    """,
    "CREATE INDEX IF NOT EXISTS idx_projects_owner ON projects (owner_id)",

    # project_members 表
    """
    CREATE TABLE IF NOT EXISTS project_members (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        project_id UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        role VARCHAR(20) NOT NULL DEFAULT 'member',
        invited_by UUID REFERENCES users(id) ON DELETE SET NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at TIMESTAMPTZ,
        CONSTRAINT uq_project_members_project_user UNIQUE (project_id, user_id),
        CONSTRAINT chk_project_members_role CHECK (role IN ('owner', 'member'))
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_project_members_project_id ON project_members (project_id)",
    "CREATE INDEX IF NOT EXISTS ix_project_members_user_id ON project_members (user_id)",
]


async def main() -> None:
    """
    顺序执行 DDL,打印每条语句,失败立即 raise。
    """
    async with engine.begin() as conn:
        for stmt in DDL:
            await conn.execute(text(stmt))
            print(f"OK  {stmt.strip().splitlines()[0][:80]}")
    await engine.dispose()
    print("迁移完成")


if __name__ == "__main__":
    asyncio.run(main())
