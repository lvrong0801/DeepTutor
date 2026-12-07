"""Recover only the three explicitly audited misplaced scenarios. No SQL writes.

Usage: python scripts/move_misplaced_perf_scenarios.py [--apply]
Original service APIs create scripts and remove the exact source records.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import sys
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import select

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.models.perf_test import PerfRun, PerfScenario
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.services import perf_domains, perf_script
from deeptutor.testlab_backend.agents.perf.tools.scenario_tools import create_perf_scenario
from deeptutor.testlab_backend.api.v2.perf_tests import delete_scenario

SOURCE_IDS = [
    UUID("026a8172-22b0-4d86-a8c1-8eaf35bd2bdb"),
    UUID("9de2719e-d79f-4673-83fb-fa5b85dea1a3"),
    UUID("99c85cbb-4632-40b3-bf56-33cd1677a08d"),
]


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def migrate(apply: bool):
    async with async_session_factory() as db:
        source_project = (await db.execute(select(Project).where(Project.identifier == "PR-0001"))).scalar_one()
        target_project = (await db.execute(select(Project).where(Project.identifier == "PR-1"))).scalar_one()
        rows = (await db.execute(select(PerfScenario).where(PerfScenario.id.in_(SOURCE_IDS)).with_for_update())).scalars().all()
        if len(rows) != 3 or {row.id for row in rows} != set(SOURCE_IDS):
            raise RuntimeError("误建场景集合发生变化，拒绝迁移")
        if any(row.project_id != source_project.id for row in rows):
            raise RuntimeError("实际源项目已非 PR-0001，拒绝迁移")
        for row in rows:
            run = (await db.execute(select(PerfRun).where(PerfRun.scenario_id == row.id))).scalars().first()
            if run is not None:
                raise RuntimeError("存在运行历史，不能按无历史误建副本迁移")
        duplicated = (await db.execute(select(PerfScenario).where(
            PerfScenario.project_id == target_project.id,
            PerfScenario.name.in_([row.name for row in rows]),
        ))).scalars().all()
        if duplicated:
            raise RuntimeError("目标项目已存在同名场景，拒绝覆盖或复制为重复场景")
        backups = []
        if not apply:
            return {"requires_apply": True,
                    "source": [{"id": str(row.id), "identifier": row.identifier, "path": row.script_path} for row in rows],
                    "target": "PR-1", "target_scenarios": 0, "history_runs": 0}
        backup_root = perf_domains.workspace_root_for_domain("llm") / "_migration_backups" / str(uuid4())
        backup_root.mkdir(parents=True, exist_ok=False)
        for row in rows:
            source = perf_script.script_abspath(row.script_path)
            if not source.is_file() or source.is_symlink():
                raise RuntimeError(f"原始脚本缺失: {row.script_path}")
            target = backup_root / row.identifier / "perf_test.py"
            target.parent.mkdir(exist_ok=False)
            shutil.copyfile(source, target)
            target.chmod(0o600)
            if sha(source) != sha(target):
                raise RuntimeError(f"源脚本备份 SHA 不一致: {row.identifier}")
            backups.append({"identifier": row.identifier, "backup": str(target), "sha256": sha(source)})
        (backup_root / "manifest.json").write_text(json.dumps({
            "source_project": "PR-0001", "target_project": "PR-1",
            "scenario_ids": [str(row.id) for row in rows], "files": backups,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        created = []
        # 串行调用真实工具，保留编号分配、配置校验和原脚本生成流程。
        for row in rows:
            result = json.loads(await create_perf_scenario.ainvoke({
                "project_identifier": "PR-1", "name": row.name, "category": row.category,
                "description": row.description or "", "scenario_config": row.config,
                "thresholds": row.thresholds,
            }))
            if not result.get("success"):
                raise RuntimeError(f"正式创建失败: {result}")
            created.append(result["scenario"])
            script = perf_script.script_abspath(result["scenario"]["script_path"])
            if not script.is_file() or PR1_SCRIPT_ROOT not in script.parents:
                raise RuntimeError("目标脚本不在 PR-1 工作区")
            compile(script.read_text(encoding="utf-8"), str(script), "exec")
        # 全部新脚本校验通过后才清理精确误建副本；失败时保留原记录和原目录。
        for row in rows:
            await delete_scenario("PR-0001", row.id, row.user_id, db)
        return {"backup": str(backup_root), "created": created, "source_removed": [str(item) for item in SOURCE_IDS],
                "actual_pressure_runs_started": 0}


PR1_SCRIPT_ROOT = (perf_domains.workspace_root_for_domain("llm") / "PR-1").resolve()


if __name__ == "__main__":
    result = asyncio.run(migrate(apply="--apply" in sys.argv))
    print(json.dumps(result, ensure_ascii=False, indent=2))
