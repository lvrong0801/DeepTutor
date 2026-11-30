"""Android 测试成果物管理工具：保存计划、用例、脚本、报告到 MinIO，并写入附件表。"""

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Optional
from uuid import UUID, uuid4

from langchain_core.tools import tool
from sqlalchemy import select

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.config.minio_client import MinIOClient
from deeptutor.testlab_backend.config.settings import settings
from deeptutor.testlab_backend.models.android_test import AndroidTestScenario
from deeptutor.testlab_backend.models.attachment import Attachment, AttachmentEntityType
from deeptutor.testlab_backend.models.project import Project


_ARTIFACT_META = {
    "plan": ("android-test-plan", "md", "text/markdown", "Android 测试计划"),
    "cases": ("android-test-cases", "yaml", "application/x-yaml", "Android 测试用例"),
    "script": ("android-test", "ts", "application/typescript", "Android 测试脚本"),
    "report": ("android-test-report", "html", "text/html", "Android 测试报告"),
}


def _workspace_root() -> Path:
    return Path(settings.android_workspace_root).resolve()


def _resolve_workspace_path(file_path: str) -> Path:
    path = Path(file_path)
    if os.name == "nt" and (file_path.startswith("/") or file_path.startswith("\\")):
        path = Path(file_path.lstrip("/\\"))
    if path.is_absolute():
        return path
    if path.exists():
        return path.resolve()
    return _workspace_root() / path


def _content_to_bytes(content: Optional[str], file_path: Optional[str], default_ext: str):
    if file_path:
        resolved = _resolve_workspace_path(file_path)
        if not resolved.exists():
            raise FileNotFoundError(f"文件不存在: {file_path}; 解析路径: {resolved}")
        return resolved.read_bytes(), resolved.suffix.lstrip(".") or default_ext
    if content is None:
        raise ValueError("content 或 file_path 必须提供一个")
    return content.encode("utf-8"), default_ext


async def _get_project(project_identifier: str) -> Project | None:
    async with async_session_factory() as session:
        result = await session.execute(select(Project).where(Project.identifier == project_identifier))
        return result.scalar_one_or_none()


async def _save_android_artifact(
    *,
    project_identifier: str,
    artifact_type: str,
    content: Optional[str] = None,
    file_path: Optional[str] = None,
    file_name: Optional[str] = None,
    content_type: Optional[str] = None,
    description: Optional[str] = None,
) -> dict:
    project = await _get_project(project_identifier)
    if not project:
        return {"success": False, "error": f"项目不存在: {project_identifier}"}

    prefix, default_ext, default_content_type, default_desc = _ARTIFACT_META[artifact_type]
    try:
        data, ext = _content_to_bytes(content, file_path, default_ext)
    except Exception as exc:
        return {"success": False, "error": str(exc)}

    safe_name = file_name or f"{prefix}-{datetime.now().strftime('%Y%m%d%H%M%S')}.{ext}"
    if "." not in Path(safe_name).name:
        safe_name = f"{safe_name}.{ext}"
    object_name = f"android-tests/{project_identifier}/{artifact_type}/{uuid4()}-{Path(safe_name).name}"
    resolved_content_type = content_type or default_content_type

    MinIOClient.upload_bytes(object_name=object_name, data=data, content_type=resolved_content_type)

    async with async_session_factory() as session:
        attachment = Attachment(
            entity_type=AttachmentEntityType.TEST_RESULT,
            entity_id=project.id,
            project_id=project.id,
            file_name=Path(safe_name).name,
            file_size=len(data),
            content_type=resolved_content_type,
            object_name=object_name,
            description=description or default_desc,
            created_by="android-agent",
        )
        session.add(attachment)
        await session.commit()
        await session.refresh(attachment)

    return {
        "success": True,
        "attachment_id": str(attachment.id),
        "project_identifier": project_identifier,
        "artifact_type": artifact_type,
        "file_name": attachment.file_name,
        "object_name": object_name,
        "file_size": len(data),
        "message": f"{default_desc}已保存到 MinIO，并写入附件表",
    }


@tool
async def save_android_test_plan(project_identifier: str, plan_content: Optional[str] = None, plan_path: Optional[str] = None) -> dict:
    """保存 Android 测试计划。生成计划后必须调用。"""
    return await _save_android_artifact(project_identifier=project_identifier, artifact_type="plan", content=plan_content, file_path=plan_path)


@tool
async def save_android_test_cases(project_identifier: str, test_cases_content: Optional[str] = None, test_cases_path: Optional[str] = None) -> dict:
    """保存 Android 测试用例 YAML/JSON。生成用例后必须调用。"""
    return await _save_android_artifact(project_identifier=project_identifier, artifact_type="cases", content=test_cases_content, file_path=test_cases_path)


@tool
async def save_android_test_script(project_identifier: str, script_content: Optional[str] = None, script_path: Optional[str] = None, file_name: str = "android-test.spec.ts", scenario_id: Optional[str] = None) -> dict:
    """保存 Android 脚本；传入 scenario_id 时将其绑定到当前项目的该场景供统一执行。"""
    result = await _save_android_artifact(project_identifier=project_identifier, artifact_type="script", content=script_content, file_path=script_path, file_name=file_name)
    if not result.get("success") or not scenario_id:
        return result
    from deeptutor.testlab_backend.services.android_runner import SCRIPT_SUFFIXES

    if Path(result["file_name"]).suffix.lower() not in SCRIPT_SUFFIXES:
        result["binding"] = {"success": False, "error": "附件扩展名不是可执行的 TypeScript/JavaScript；已保存但未绑定"}
        result["script_bound"] = False
        return result
    try:
        scenario_uuid = UUID(scenario_id)
    except (TypeError, ValueError):
        result["binding"] = {"success": False, "error": "scenario_id 非法；脚本附件已保存但未绑定场景"}
        result["script_bound"] = False
        return result
    async with async_session_factory() as session:
        project = (await session.execute(select(Project).where(Project.identifier == project_identifier))).scalar_one_or_none()
        scenario = await session.get(AndroidTestScenario, scenario_uuid)
        if not project or not scenario or scenario.project_id != project.id:
            result["binding"] = {"success": False, "error": "场景不存在或不属于当前项目；脚本附件已保存但未绑定"}
            result["script_bound"] = False
        else:
            scenario.script_path = result["object_name"]
            await session.commit()
            result["binding"] = {"success": True, "scenario_id": str(scenario.id)}
            result["script_bound"] = True
    return result


@tool
async def save_android_test_report(project_identifier: str, report_content: Optional[str] = None, report_path: Optional[str] = None, file_name: str = "android-test-report.html") -> dict:
    """保存 Android 测试报告。执行脚本生成报告后必须调用。"""
    return await _save_android_artifact(project_identifier=project_identifier, artifact_type="report", content=report_content, file_path=report_path, file_name=file_name)



@tool
async def list_android_artifacts(project_identifier: str, artifact_type: Optional[str] = None) -> dict:
    """查询项目下 Android 测试成果物附件列表。artifact_type 可选：plan/cases/script/report。"""
    project = await _get_project(project_identifier)
    if not project:
        return {"success": False, "error": f"项目不存在: {project_identifier}"}
    prefix = f"android-tests/{project_identifier}/"
    if artifact_type:
        prefix += f"{artifact_type}/"
    async with async_session_factory() as session:
        result = await session.execute(
            select(Attachment)
            .where(Attachment.project_id == project.id)
            .where(Attachment.object_name.startswith(prefix))
            .order_by(Attachment.created_at.desc())
        )
        attachments = result.scalars().all()
    return {
        "success": True,
        "count": len(attachments),
        "artifacts": [
            {
                "attachment_id": str(item.id),
                "file_name": item.file_name,
                "content_type": item.content_type,
                "file_size": item.file_size,
                "object_name": item.object_name,
                "description": item.description,
                "created_at": item.created_at.isoformat() if item.created_at else None,
            }
            for item in attachments
        ],
    }


@tool
async def get_android_artifact_content(attachment_id: str) -> dict:
    """读取 Android 成果物附件内容，适合查看已保存的计划/用例/脚本/报告。"""
    try:
        attachment_uuid = UUID(attachment_id)
    except (ValueError, AttributeError):
        return {"success": False, "error": f"无效 attachment_id: {attachment_id}"}
    async with async_session_factory() as session:
        result = await session.execute(select(Attachment).where(Attachment.id == attachment_uuid))
        attachment = result.scalar_one_or_none()
    if not attachment:
        return {"success": False, "error": f"附件不存在: {attachment_id}"}
    try:
        data = MinIOClient.download_file(attachment.object_name)
        content = data.decode("utf-8", errors="replace")
    except Exception as exc:
        return {"success": False, "error": f"读取 MinIO 失败: {exc}"}
    return {
        "success": True,
        "attachment_id": str(attachment.id),
        "file_name": attachment.file_name,
        "content_type": attachment.content_type,
        "object_name": attachment.object_name,
        "content": content,
    }
