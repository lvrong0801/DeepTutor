"""Android 测试脚本下载与执行工具。"""

import json
import os
import subprocess
from datetime import datetime
from pathlib import Path
from uuid import UUID

from langchain_core.tools import tool
from sqlalchemy import select

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.config.minio_client import MinIOClient
from deeptutor.testlab_backend.config.settings import settings
from deeptutor.testlab_backend.models.attachment import Attachment


def _workspace_root() -> Path:
    root = Path(settings.android_workspace_root)
    root.mkdir(parents=True, exist_ok=True)
    for sub in ["tests", "reports", "artifacts", "test-cases", "plans"]:
        (root / sub).mkdir(parents=True, exist_ok=True)
    return root


def _safe_decode(data: bytes) -> str:
    for enc in ("utf-8", "gbk", "cp936"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _safe_android_script_path(root: Path, requested: str | Path) -> Path:
    """Resolve a script only inside the authorized Android workspace root."""
    candidate = Path(requested)
    if not candidate.is_absolute():
        candidate = root / candidate
    root = root.resolve()
    candidate = candidate.resolve()
    if not candidate.is_relative_to(root):
        raise PermissionError("Android测试脚本只能位于该项目的workspace内")
    if candidate.suffix.lower() not in {".ts", ".tsx", ".js", ".mjs", ".cjs"}:
        raise ValueError("Android测试脚本只允许JavaScript或TypeScript文件")
    return candidate


def _vitest_command(script_path: Path) -> list[str]:
    """Keep the original runner while making npx.cmd callable from Python on Windows."""
    arguments = ["npx", "vitest", "run", str(script_path), "--reporter", "default"]
    if os.name != "nt":
        return arguments
    return [os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe"), "/d", "/s", "/c", *arguments]


@tool
async def download_android_script(script_attachment_id: str, filename: str | None = None) -> str:
    """从 MinIO 下载 Android 测试脚本附件到 Android workspace/tests 目录。"""
    try:
        async with async_session_factory() as db:
            result = await db.execute(select(Attachment).where(Attachment.id == UUID(script_attachment_id)))
            attachment = result.scalar_one_or_none()
        if not attachment:
            return json.dumps({"success": False, "error": f"未找到脚本附件: {script_attachment_id}"}, ensure_ascii=False, indent=2)

        content = MinIOClient.download_file(attachment.object_name).decode("utf-8")
        tests_dir = _workspace_root() / "tests"
        suffix = Path(attachment.file_name).suffix or ".ts"
        local_name = filename or f"android_{datetime.now().strftime('%Y%m%d_%H%M%S')}.spec{suffix}"
        if not local_name.endswith((".ts", ".tsx", ".js")):
            local_name += ".spec.ts"
        local_path = _safe_android_script_path(tests_dir, local_name)
        local_path.write_text(content, encoding="utf-8")
        return json.dumps({
            "success": True,
            "script_attachment_id": script_attachment_id,
            "local_path": str(local_path.relative_to(_workspace_root()).as_posix()),
            "absolute_path": str(local_path.resolve()),
            "message": "Android 测试脚本已下载到 workspace/tests",
        }, ensure_ascii=False, indent=2)
    except Exception as exc:
        return json.dumps({"success": False, "error": str(exc)}, ensure_ascii=False, indent=2)


@tool
async def execute_android_script(
    local_script_path: str,
    project_identifier: str,
    device_id: str | None = None,
    reporter: str = "html",
    timeout_seconds: int = 300,
) -> str:
    """执行 Android Midscene/Vitest 测试脚本，并尝试保存 HTML 报告到 MinIO。"""
    root = _workspace_root()
    script_path = Path(local_script_path)
    try:
        script_path = _safe_android_script_path(root, script_path)
        if not script_path.exists():
            return json.dumps({"success": False, "error": f"脚本不存在: {script_path}"}, ensure_ascii=False, indent=2)
    except PermissionError as exc:
        return json.dumps({"success": False, "error": str(exc), "script_path": str(script_path)}, ensure_ascii=False, indent=2)

    env = os.environ.copy()
    # 与 web 兜底同一凭证源:settings.midscene_model_*(空则回退 image_parser ARK);
    # 进程环境里已显式设置的同名变量优先(不覆盖)
    from deeptutor.testlab_backend.services.midscene_service import midscene_env
    for k, v in midscene_env().items():
        env.setdefault(k, v)
    if device_id:
        env["MIDSCENE_ANDROID_DEVICE_ID"] = device_id
    reports_dir = root / "reports" / f"{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}_{os.getpid()}"
    reports_dir.mkdir(parents=True, exist_ok=False)
    env["ANDROID_TEST_REPORT_DIR"] = str(reports_dir.resolve())

    cmd = _vitest_command(script_path)
    start = datetime.now()
    try:
        proc = subprocess.run(cmd, cwd=str(root), env=env, capture_output=True, timeout=timeout_seconds, text=False)
        duration = (datetime.now() - start).total_seconds()
        stdout = _safe_decode(proc.stdout)
        stderr = _safe_decode(proc.stderr)
        html_reports = list(reports_dir.rglob("*.html"))
        report_attachment = None
        if html_reports:
            newest = max(html_reports, key=lambda p: p.stat().st_mtime)
            from deeptutor.testlab_backend.agents.android.tools.artifact_tools import save_android_test_report
            report_attachment = await save_android_test_report.ainvoke({
                "project_identifier": project_identifier,
                "report_path": str(newest),
                "file_name": newest.name,
            })
        return json.dumps({
            "success": proc.returncode == 0,
            "return_code": proc.returncode,
            "duration_seconds": duration,
            "script_path": str(script_path.resolve()),
            "stdout": stdout[-12000:],
            "stderr": stderr[-12000:],
            "report_attachment": report_attachment,
        }, ensure_ascii=False, indent=2)
    except Exception as exc:
        return json.dumps({"success": False, "error": str(exc), "script_path": str(script_path)}, ensure_ascii=False, indent=2)
