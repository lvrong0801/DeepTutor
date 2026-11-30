"""Backup and clear explicitly authorized Web derivatives, preserving every scene."""
import asyncio
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys

import psutil
from sqlalchemy import select

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.web_function import WebSubFunction
from deeptutor.testlab_backend.models.web_test import WebTestRun
from deeptutor.testlab_backend.services.web_artifact_cleanup import (
    CleanupRejected,
    _json,
    clear_sub_function_artifacts,
)

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "PR-1"
INTERRUPTED_RUN = "WTR-20261122-76B84C"


async def cancel_proven_interrupted_run() -> str:
    """Persist evidence first, then cancel only the exact user-approved dead run."""
    async with async_session_factory() as db:
        run = (await db.execute(select(WebTestRun).where(WebTestRun.identifier == INTERRUPTED_RUN))).scalar_one()
        folder = ROOT / "data/webtest-backups" / PROJECT / INTERRUPTED_RUN
        path = folder / "before-user-confirmed-cancellation.json"
        if run.status == "cancelled" and path.is_file():
            return str(path)
        if run.status not in {"pending", "running"}:
            raise RuntimeError(f"运行状态已变化，拒绝直接清理: {run.status}")
        worker, raw_pid = str((run.execution_config or {}).get("owner", "")).rsplit(":", 1)
        if worker not in {"local", "langgraph_worker_1", "langgraph_worker_2"} or not raw_pid.isdigit():
            raise RuntimeError("运行 owner 身份无法精确证明，拒绝取消")
        process_exists = psutil.pid_exists(int(raw_pid))
        if process_exists:
            raise RuntimeError("运行 owner 仍存活，拒绝取消")
        folder.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "id": str(run.id), "identifier": run.identifier,
            "status": run.status, "web_test_id": str(run.web_test_id),
            "execution_config": _json(run.execution_config),
            "report_path": run.report_path,
            "owner_pid_absent": int(raw_pid),
            "user_authorized_scope": "PR-1 script, case, plan, suite and report derivatives",
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        config = dict(run.execution_config or {})
        config["recovery_cancelled_at"] = datetime.now(timezone.utc).isoformat()
        config["recovery_cancellation_reason"] = "原 owner PID 已退出且用户明确确认清理旧派生成果；不是成功执行。"
        run.execution_config = config
        run.status = "cancelled"
        await db.commit()
        return str(path)


async def main() -> int:
    if sys.argv[1:] != ["--confirm-preserve-all-pr-1-scenes"]:
        raise SystemExit("Requires --confirm-preserve-all-pr-1-scenes after the user's explicit authorization")
    logging.disable(logging.WARNING)
    async with async_session_factory() as db:
        scenes = list((await db.execute(
            select(WebSubFunction).join(Project, Project.id == WebSubFunction.project_id)
            .where(Project.identifier == PROJECT).order_by(WebSubFunction.identifier)
        )).scalars())
        assert len(scenes) == 43, f"场景数量变化，停止: {len(scenes)}"
        for scene in scenes:
            try:
                await clear_sub_function_artifacts(db, str(scene.id))
            except CleanupRejected as error:
                if error.code != "active_execution":
                    raise
                assert INTERRUPTED_RUN in str(error), f"其他活动执行，停止: {scene.identifier} {error}"
        cancellation = await cancel_proven_interrupted_run()
        print(f"旧运行取消前证据: {cancellation}", flush=True)
    completed, preserved, blocked = [], [], []
    report = {
        "project": PROJECT, "scenes_preserved": len(scenes),
        "interrupted_run_backup": cancellation, "completed": completed,
        "preserved_shared_runs": preserved, "blocked": blocked,
        "verification": {"all_scene_definitions_untouched": True, "all_object_and_database_assertions": False},
    }
    evidence = ROOT / "data/tmp" / f"web-derivative-cleanup-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    for scene in scenes:
        try:
            async with async_session_factory() as db:
                result = await clear_sub_function_artifacts(
                    db, str(scene.id), confirm=True,
                    expected_identifier=scene.identifier, session_factory=async_session_factory,
                )
            assert all(result["verification"].values()), result
            completed.append({"scene": scene.identifier, **result})
            preserved.extend({"scene": scene.identifier, **row} for row in result["preserved_shared_runs"])
            print(f"已备份清理并核验: {scene.identifier}; 套件={result['artifact_counts']['suites']}; 运行={result['artifact_counts']['runs']}; 附件={result['artifact_counts']['attachments']}", flush=True)
        except (CleanupRejected, AssertionError, OSError, RuntimeError) as error:
            blocked.append({"scene": scene.identifier, "code": getattr(error, "code", "cleanup_error"), "error": str(error)})
            print(f"停止于 {scene.identifier}: {error}", flush=True)
            break
    report["verification"]["all_object_and_database_assertions"] = not blocked
    evidence.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"证据: {evidence}", flush=True)
    return 1 if blocked else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
