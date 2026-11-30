"""Expose the existing Android parent-run service through the normal MCP registry.

This adapter owns no script materialization, Vitest invocation or report logic;
those remain in android_operation and android_runner.
"""
import json
from uuid import UUID

from langchain_core.tools import tool
from sqlalchemy import select

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.models.android_test import AndroidTestRun
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.services import android_operation


@tool
async def execute_android_scenario(
    project_identifier: str, scenario_id: str,
    device_id: str | None = None, timeout_seconds: int = 300,
) -> str:
    """执行当前项目的一个已绑定 Android 场景，返回原 AndroidTestRun 最终汇总。

    Args:
        project_identifier: 当前项目的 identifier，不可换用其他项目。
        scenario_id: 已保存且已绑定脚本的场景 UUID。
        device_id: 本次运行选择的 ADB 设备 ID，留空则使用场景配置。
        timeout_seconds: 原 runner 的单场景超时，范围 1~3600 秒。
    """
    try:
        scenario_uuid = UUID(scenario_id)
        if not 1 <= timeout_seconds <= 3600:
            raise ValueError("单场景超时范围为 1~3600 秒")
        async with async_session_factory() as db:
            project = (await db.execute(select(Project).where(Project.identifier == project_identifier))).scalar_one_or_none()
            scenario = (await db.execute(select(android_operation.AndroidTestScenario).where(
                android_operation.AndroidTestScenario.id == scenario_uuid,
            ))).scalar_one_or_none() if project is not None else None
            if project is None or scenario is None or scenario.project_id != project.id:
                return json.dumps({"success": False, "error": "场景不存在或不属于当前项目"}, ensure_ascii=False)
            if not scenario.script_path:
                return json.dumps({"success": False, "error": "该场景尚未绑定脚本"}, ensure_ascii=False)
            result = await android_operation.execute_android_scenarios(db, project, [scenario], execution_config={
                "device_id": device_id, "timeout": timeout_seconds,
            })
            run_id = UUID(result["run_id"])
        await android_operation.wait(str(run_id))
        async with async_session_factory() as db:
            run = await db.get(AndroidTestRun, run_id)
            if run is None or run.scenario_id != scenario_uuid:
                raise RuntimeError("原 Android 父运行未保存可核对的最终结果")
            return json.dumps({
                "success": run.status == "completed" and run.failed_tests == 0,
                "run_id": str(run.id), "identifier": run.identifier, "status": run.status,
                "total_tests": run.total_tests, "passed_tests": run.passed_tests,
                "failed_tests": run.failed_tests, "skipped_tests": run.skipped_tests,
                "duration_ms": run.duration_ms, "report_path": run.report_path,
                "error_message": run.error_message,
            }, ensure_ascii=False)
    except (ValueError, TypeError) as error:
        return json.dumps({"success": False, "error": str(error)}, ensure_ascii=False)
