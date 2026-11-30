"""一次性迁移:为需求1(批量运行分组)与需求4(用例版本)加列

- perf_runs.group_id        VARCHAR(36)   批量执行分组 ID
- tc_library_cases.case_version  INTEGER    用例所属版本号

列/索引一律 IF NOT EXISTS,可重复执行;跑完即弃。

用法:
    python scripts/testlab_migrate_20261107.py
"""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlalchemy import text  # noqa: E402

from deeptutor.testlab_backend.config.database import engine  # noqa: E402

DDL = [
    "ALTER TABLE perf_runs ADD COLUMN IF NOT EXISTS group_id VARCHAR(36)",
    "CREATE INDEX IF NOT EXISTS ix_perf_runs_group_id ON perf_runs (group_id)",
    "ALTER TABLE tc_analysis_batches ADD COLUMN IF NOT EXISTS case_version INTEGER",
    "CREATE INDEX IF NOT EXISTS ix_tc_analysis_batches_case_version ON tc_analysis_batches (case_version)",
    "ALTER TABLE tc_test_points ADD COLUMN IF NOT EXISTS case_version INTEGER",
    "CREATE INDEX IF NOT EXISTS ix_tc_test_points_case_version ON tc_test_points (case_version)",
    "ALTER TABLE tc_library_cases ADD COLUMN IF NOT EXISTS case_version INTEGER",
    "CREATE INDEX IF NOT EXISTS ix_tc_library_cases_case_version ON tc_library_cases (case_version)",
    # 一次批量场景选择只需一条公开父运行，不再强绑某一场景。
    "ALTER TABLE web_test_runs ALTER COLUMN web_test_id DROP NOT NULL",
    "ALTER TABLE api_test_runs ALTER COLUMN api_test_id DROP NOT NULL",
    "ALTER TABLE web_test_runs DROP CONSTRAINT IF EXISTS web_test_runs_web_test_id_fkey",
    "ALTER TABLE web_test_runs ADD CONSTRAINT web_test_runs_web_test_id_fkey FOREIGN KEY (web_test_id) REFERENCES web_tests(id) ON DELETE SET NULL",
    "ALTER TABLE api_test_runs DROP CONSTRAINT IF EXISTS api_test_runs_api_test_id_fkey",
    "ALTER TABLE api_test_runs ADD CONSTRAINT api_test_runs_api_test_id_fkey FOREIGN KEY (api_test_id) REFERENCES api_tests(id) ON DELETE SET NULL",
    "ALTER TABLE android_test_scenarios ADD COLUMN IF NOT EXISTS script_path VARCHAR(2048)",
    """CREATE TABLE IF NOT EXISTS android_test_runs (
        id UUID PRIMARY KEY,
        project_id UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        scenario_id UUID REFERENCES android_test_scenarios(id) ON DELETE SET NULL,
        identifier VARCHAR(50) NOT NULL,
        status VARCHAR(50) NOT NULL DEFAULT 'running',
        execution_config JSONB NOT NULL DEFAULT '{}'::jsonb,
        total_tests INTEGER NOT NULL DEFAULT 0,
        passed_tests INTEGER NOT NULL DEFAULT 0,
        failed_tests INTEGER NOT NULL DEFAULT 0,
        skipped_tests INTEGER NOT NULL DEFAULT 0,
        duration_ms INTEGER,
        report_path VARCHAR(2048),
        error_message TEXT,
        started_at TIMESTAMPTZ,
        finished_at TIMESTAMPTZ,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    "ALTER TABLE android_test_runs ADD COLUMN IF NOT EXISTS started_at TIMESTAMPTZ",
    "ALTER TABLE android_test_runs ADD COLUMN IF NOT EXISTS finished_at TIMESTAMPTZ",
    "CREATE INDEX IF NOT EXISTS ix_android_test_runs_project_id ON android_test_runs (project_id)",
    "CREATE INDEX IF NOT EXISTS ix_android_test_runs_scenario_id ON android_test_runs (scenario_id)",
    "CREATE INDEX IF NOT EXISTS ix_android_test_runs_status ON android_test_runs (status)",
    "CREATE INDEX IF NOT EXISTS ix_android_test_runs_identifier ON android_test_runs (identifier)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_android_test_runs_project_identifier ON android_test_runs (project_id, identifier)",
    # 约束扫描发现重复/活动轮次时会失败；不得自动删改历史，先运行本文件的只读审计。
    "ALTER TABLE scheduled_task_runs ADD CONSTRAINT uq_scheduled_task_runs_task_round UNIQUE (task_id, round_no)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_scheduled_task_runs_running_task ON scheduled_task_runs (task_id) WHERE status = 'running'",
]

AUDIT_SQL = """
SELECT task_id, round_no, count(*) AS rows, array_agg(id ORDER BY created_at) AS run_ids
FROM scheduled_task_runs GROUP BY task_id, round_no HAVING count(*) > 1;
SELECT task_id, status, started_at, id, round_no FROM scheduled_task_runs
WHERE status = 'running' ORDER BY started_at;
"""


async def audit_only() -> None:
    """只打印需要人工处理的冲突，不 UPDATE/DELETE 历史运行。"""
    async with engine.connect() as conn:
        for sql in AUDIT_SQL.strip().split(";"):
            if sql.strip():
                rows = (await conn.execute(text(sql))).mappings().all()
                print("AUDIT", [dict(row) for row in rows])
    await engine.dispose()


async def main() -> None:
    async with engine.begin() as conn:
        for stmt in DDL:
            await conn.execute(text(stmt))
            print(f"OK  {stmt}")
    await engine.dispose()
    print("迁移完成")


if __name__ == "__main__":
    asyncio.run(audit_only() if "--audit-only" in sys.argv else main())
