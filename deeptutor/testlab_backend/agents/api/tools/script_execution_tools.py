"""
API 测试脚本执行工具

提供在测试目录中执行 API 测试脚本的功能
"""

import locale
import os
import sys
import json
import subprocess


import tempfile
import zipfile
import shutil
from pathlib import Path
from typing import Optional, Dict, Any
from datetime import datetime
from uuid import UUID

from langchain_core.tools import tool
from sqlalchemy import select

from deeptutor.testlab_backend.config import settings
from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.models.attachment import Attachment, AttachmentEntityType
from deeptutor.testlab_backend.models.api_endpoint import APIEndpoint
from deeptutor.testlab_backend.config.minio_client import MinIOClient


def _safe_decode_output(data: bytes | None) -> str:
    """安全解码子进程输出，兼容 Windows 本地编码。"""
    if not data:
        return ""

    encodings = ["utf-8", locale.getpreferredencoding(False) or "gbk", "gbk", "cp936"]
    for encoding in encodings:
        try:
            return data.decode(encoding)
        except Exception:
            continue

    return data.decode("utf-8", errors="replace")



# ============================================================================
# 测试目录配置
# ============================================================================

# 测试服务器根目录
WORKSPACE_TESTS_ROOT = Path(settings.api_workspace_root) / "tests"


def get_workspace_tests_dir() -> Path:
    """
    获取 workspace 测试目录路径

    Returns:
        workspace 测试目录的绝对路径
    """
    return WORKSPACE_TESTS_ROOT


def get_project_root() -> Path:
    """
    获取项目根目录（用于在 workspace 测试目录中找到 package.json）

    Returns:
        项目根目录的绝对路径
    """
    return Path(settings.api_workspace_root)


@tool
async def execute_api_script(
    local_script_path: str,
    framework: str = "playwright",
    reporter: str = "html",
    project_identifier: str = "",
    endpoint_id: Optional[str] = None
) -> str:
    """
    执行已下载到测试目录的 API 测试脚本

    此工具会：
    1. 验证脚本文件存在于 workspace 测试目录
    2. 执行测试（Playwright/Jest/Pytest）
    3. pytest 执行会自动在「测试报告」页登记运行记录（含失败详情与 allure 报告）
    4. 非 pytest 框架:生成 HTML/JSON 报告，保存到 MinIO 并创建附件记录
    5. 更新端点的测试运行次数

    Args:
        local_script_path: 本地脚本文件的完整路径（相对或绝对路径）
        framework: 测试框架 (playwright, jest, pytest)
        reporter: 报告格式 (html, json, list)
        project_identifier: 项目标识符,由运行时上下文注入,不要询问用户;pytest 执行必填(用于登记运行记录)
        endpoint_id: 端点 ID（可选，用于更新测试统计）

    Returns:
        JSON 格式的执行结果，包含：
        - success: 是否成功
        - script_path: 执行的脚本路径
        - execution_result: 执行结果（stdout, stderr, duration, return_code）
        - report_attachment_id: 测试报告附件 ID（如果生成了报告）
        - error: 错误信息（如果有）

    Example:
        >>> result = await execute_api_script(
        ...     local_script_path="tests/test_login_20260211_153000.py",
        ...     framework="pytest",
        ...     reporter="html",
        ...     project_identifier="PR-3",
        ...     endpoint_id="5ea81a5f-c97b-4a36-a680-13637f1b9eed"
        ... )
    """
    try:
        # 1. 解析脚本路径
        # 清理路径：去除开头的斜杠或反斜杠，标准化分隔符
        cleaned_path = local_script_path.strip().strip('/').strip('\\')
        script_path = Path(cleaned_path)
        project_root = Path(settings.api_workspace_root).resolve()
        workspace_tests_dir = get_workspace_tests_dir()

        # 2. 标准化路径：如果是绝对路径，直接使用；如果是相对路径，在 workspace_tests_dir 中查找
        if script_path.is_absolute():
            # 绝对路径：直接使用
            pass
        else:
            # 相对路径：尝试多种解析方式
            # 方式1: 路径已经是相对于 project_root 的格式 (如: "tests/test.spec.ts")
            test_path_full = project_root / script_path
            if test_path_full.exists():
                script_path = test_path_full
            # 方式2: 只在 workspace_tests_dir 中查找文件名
            else:
                test_path = workspace_tests_dir / script_path.name
                if test_path.exists():
                    script_path = test_path
                # 方式3: 尝试添加 .spec.ts 扩展名
                elif not script_path.suffix:
                    test_path_with_ext = workspace_tests_dir / f"{script_path.name}.spec.ts"
                    if test_path_with_ext.exists():
                        script_path = test_path_with_ext

        # 3. 验证脚本文件存在
        if not script_path.exists():
            return json.dumps({
                "success": False,
                "error": f"脚本文件不存在: {script_path}"
            }, ensure_ascii=False, indent=2)

        script_filename = script_path.name

        print(f"[API Script Execution] 准备执行脚本: {script_path}")

        # 4. 计算相对路径（相对于 project_root）
        try:
            relative_path = script_path.resolve().relative_to(project_root)
        except ValueError:
            # 如果无法计算相对路径，使用文件名
            relative_path = script_path.name

        print(f"[API Script Execution] 项目根目录: {project_root}")
        print(f"[API Script Execution] 相对脚本路径: {relative_path}")

        # 5. 执行脚本
        execution_result: Dict[str, Any]
        if framework == "pytest":
            # 委托共享执行器:跑 pytest + junit + allure 单文件报告,并登记运行记录(报告页可见)
            from deeptutor.testlab_backend.models.project import Project
            from deeptutor.testlab_backend.services import api_case_runner as case_runner

            if not project_identifier:
                return json.dumps({
                    "success": False,
                    "error": "缺少 project_identifier,无法登记运行记录;请从运行时上下文获取项目标识后重试"
                }, ensure_ascii=False, indent=2)

            async with async_session_factory() as db:
                project = (
                    await db.execute(
                        select(Project).where(Project.identifier == project_identifier)
                    )
                ).scalar_one_or_none()
                if not project:
                    return json.dumps({
                        "success": False,
                        "error": f"项目 {project_identifier} 不存在"
                    }, ensure_ascii=False, indent=2)
                record = await case_runner.record_chat_script_run(
                    db, project, script_abs=script_path, timeout=300
                )
            if endpoint_id and record.get("run_id"):
                try:
                    async with async_session_factory() as db:
                        endpoint_result = await db.execute(
                            select(APIEndpoint).where(APIEndpoint.id == UUID(endpoint_id))
                        )
                        endpoint = endpoint_result.scalar_one_or_none()
                        if endpoint:
                            endpoint.total_test_runs = (endpoint.total_test_runs or 0) + 1
                            endpoint.last_run_status = (
                                "success" if record["status"] == "completed" else "failed"
                            )
                            await db.commit()
                except Exception as e:
                    print(f"[API Script Execution] 更新端点测试运行次数失败: {e}")
            if not record.get("run_id"):
                return json.dumps({
                    "success": False,
                    "error": record.get("error", "执行失败")
                }, ensure_ascii=False, indent=2)
            execution_result = {
                "success": record["status"] == "completed",
                "return_code": 0 if record["status"] == "completed" else 1,
                "duration": record["duration_ms"] / 1000,
                "stdout": record.get("output_tail", ""),
                "stderr": "",
                "report_path": None,
                "run_record": {k: v for k, v in record.items() if k != "output_tail"},
            }
        else:
            execution_result = await _execute_script_internal(
                script_path=str(relative_path),
                script_filename=script_filename,
                framework=framework,
                reporter=reporter,
                project_root=str(project_root)
            )

        # 6. 保存测试报告到 MinIO（如果生成了 HTML 报告）
        report_attachment_id = None
        if endpoint_id and reporter == "html" and execution_result.get("report_path"):
            # 获取端点信息
            async with async_session_factory() as db:
                endpoint_result = await db.execute(
                    select(APIEndpoint).where(APIEndpoint.id == UUID(endpoint_id))
                )
                endpoint = endpoint_result.scalar_one_or_none()

            if endpoint:
                report_attachment_id = await _save_test_report(
                    endpoint_id=endpoint_id,
                    project_identifier=project_identifier,
                    endpoint=endpoint,
                    report_path=execution_result["report_path"],
                    execution_result=execution_result,
                    project_root=str(project_root)
                )

                # 7. 更新端点的测试运行次数
                try:
                    async with async_session_factory() as db:
                        endpoint_result = await db.execute(
                            select(APIEndpoint).where(APIEndpoint.id == UUID(endpoint_id))
                        )
                        endpoint = endpoint_result.scalar_one_or_none()

                        if endpoint:
                            # 递增测试运行次数
                            endpoint.total_test_runs = (endpoint.total_test_runs or 0) + 1

                            # 更新最后运行状态
                            if execution_result.get("success"):
                                endpoint.last_run_status = "success"
                            else:
                                endpoint.last_run_status = "failed"

                            await db.commit()
                            print(f"[API Script Execution] 已更新端点 {endpoint_id} 的测试运行次数")
                except Exception as e:
                    print(f"[API Script Execution] 更新端点测试运行次数失败: {e}")

        # 8. 返回结果
        result = {
            "success": True,
            "script_path": str(script_path),
            "script_filename": script_filename,
            "execution_result": execution_result
        }

        if report_attachment_id:
            result["report_attachment_id"] = report_attachment_id
            result["message"] = "脚本执行完成，测试报告已保存"

        if endpoint_id:
            result["endpoint_id"] = endpoint_id

        return json.dumps(result, ensure_ascii=False, indent=2)

    except Exception as e:
        import traceback
        traceback.print_exc()
        return json.dumps({
            "success": False,
            "error": f"执行脚本时发生错误: {str(e)}"
        }, ensure_ascii=False, indent=2)


async def _execute_script_internal(
    script_path: str,
    script_filename: str,
    framework: str,
    reporter: str,
    project_root: str
) -> Dict[str, Any]:
    """
    内部执行脚本函数

    Args:
        script_path: 脚本文件相对路径（相对于 project_root）
        script_filename: 脚本文件名
        framework: 测试框架
        reporter: 报告格式
        project_root: 项目根目录

    Returns:
        执行结果字典
    """
    try:
        start_time = datetime.now()

        # 确定测试命令
        is_windows = sys.platform == "win32"
        use_shell = is_windows

        if framework == "playwright":
            if reporter == "html":
                # HTML 报告需要指定输出目录
                if is_windows:
                    cmd = f'npx playwright test {script_filename} --reporter=html'
                else:
                    cmd = ["npx", "playwright", "test", script_filename, "--reporter=html"]
            else:
                if is_windows:
                    cmd = f'npx playwright test {script_filename} --reporter={reporter}'
                else:
                    cmd = ["npx", "playwright", "test", script_filename, f"--reporter={reporter}"]
        elif framework == "jest":
            if reporter == "html":
                if is_windows:
                    cmd = f'npm test -- {script_filename} --reporter=html'
                else:
                    cmd = ["npm", "test", "--", script_filename, "--reporter=html"]
            else:
                if is_windows:
                    cmd = f"npm test -- {script_filename} --reporter={reporter}"
                else:
                    cmd = ["npm", "test", "--", script_filename, f"--reporter={reporter}"]
        elif framework == "pytest":
            # 用运行后端进程的同一解释器执行,确保 pytest/allure-pytest 依赖可用;
            # workspace(backend/workspace/apitest)下的 pytest.ini/conftest 提供框架夹具
            target = script_path if ("/" in script_path or "\\" in script_path) else f"tests/{script_filename}"
            cmd = [sys.executable, "-m", "pytest", target, "--clean-alluredir", "--alluredir=allure-results"]
            use_shell = False
        else:
            return {
                "success": False,
                "error": f"不支持的测试框架: {framework}"
            }

        print(f"[API Script Execution] 执行命令: {cmd if (is_windows and use_shell) else (cmd if isinstance(cmd, str) else ' '.join(cmd))}")
        print(f"[API Script Execution] 工作目录: {project_root}")

        # 准备环境变量（设置 CI=1 禁用 Playwright HTML reporter 自动打开浏览器）
        env = os.environ.copy()
        if reporter == "html":
            env['CI'] = '1'

        # 执行测试（按字节捕获输出，避免 Windows 本地编码导致解码错误）
        result = subprocess.run(
            cmd,
            cwd=project_root,
            capture_output=True,
            text=False,
            timeout=300,  # 5分钟超时
            shell=use_shell,
            env=env
        )

        end_time = datetime.now()
        duration = (end_time - start_time).total_seconds()

        # 解析输出
        stdout = _safe_decode_output(result.stdout)
        stderr = _safe_decode_output(result.stderr)
        return_code = result.returncode

        print(f"[API Script Execution] 执行完成，返回码: {return_code}")
        print(f"[API Script Execution] 执行时间: {duration:.2f}s")

        # 检查是否生成了 HTML 报告
        report_path = None
        if reporter == "html":
            if framework == "pytest":
                # pytest: 由 allure-results 生成 allure HTML 报告(需本机 allure 命令行工具)
                if shutil.which("allure"):
                    gen = subprocess.run(
                        ["allure", "generate", "allure-results", "-c", "-o", "allure-report"],
                        cwd=project_root,
                        capture_output=True,
                        text=False,
                        timeout=180,
                        shell=is_windows,
                    )
                    if gen.returncode != 0:
                        print(f"[API Script Execution] allure generate 失败: {_safe_decode_output(gen.stderr)}")
                    allure_report_dir = Path(project_root) / "allure-report"
                    if (allure_report_dir / "index.html").exists():
                        report_path = str(allure_report_dir)
                        print(f"[API Script Execution] Allure 报告已生成: {report_path}")
                else:
                    print("[API Script Execution] 未检测到 allure 命令行工具,跳过报告生成(allure-results 已保留)")
            else:
                report_dir = Path(project_root) / "playwright-report"
                index_html = report_dir / "index.html"
                if index_html.exists():
                    report_path = str(report_dir)
                    print(f"[API Script Execution] HTML 报告已生成: {report_path}")

        return {
            "success": return_code == 0,
            "return_code": return_code,
            "duration": duration,
            "stdout": stdout,
            "stderr": stderr,
            "report_path": report_path,
            "start_time": start_time.isoformat(),
            "end_time": end_time.isoformat()
        }

    except subprocess.TimeoutExpired:
        return {
            "success": False,
            "error": "脚本执行超时（超过5分钟）"
        }
    except Exception as e:
        return {
            "success": False,
            "error": f"执行脚本时发生错误: {str(e)}"
        }


async def _save_test_report(
    endpoint_id: str,
    project_identifier: str,
    endpoint: APIEndpoint,
    report_path: str,
    execution_result: Dict[str, Any],
    project_root: str
) -> Optional[str]:
    """
    保存测试报告到 MinIO 并创建附件记录

    Args:
        endpoint_id: 端点 ID
        project_identifier: 项目标识符
        endpoint: 端点对象
        report_path: 报告目录路径
        execution_result: 执行结果
        project_root: 项目根目录

    Returns:
        附件 ID，如果保存失败则返回 None
    """
    try:
        # 1. 将报告目录打包成 ZIP
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        zip_filename = f"api_test_report_{timestamp}.zip"
        zip_path = Path(project_root) / zip_filename

        print(f"[API Report] 打包测试报告: {report_path} -> {zip_path}")

        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
            report_dir = Path(report_path)
            for file_path in report_dir.rglob('*'):
                if file_path.is_file():
                    arcname = file_path.relative_to(report_dir)
                    zipf.write(file_path, arcname)

        # 2. 读取 ZIP 文件内容
        with open(zip_path, 'rb') as f:
            zip_bytes = f.read()

        # 3. 上传到 MinIO
        object_name = f"api-tests/{project_identifier}/endpoints/{endpoint_id}/test-report-{timestamp}.zip"
        MinIOClient.upload_bytes(
            object_name=object_name,
            data=zip_bytes,
            content_type="application/zip"
        )

        print(f"[API Report] 报告已上传到 MinIO: {object_name}")

        # 4. 创建附件记录
        async with async_session_factory() as session:
            # 生成报告描述
            duration = execution_result.get("duration", 0)
            stdout = execution_result.get("stdout", "")

            # 尝试解析测试结果
            passed_count = stdout.count("✓") + stdout.count("passed")
            failed_count = stdout.count("✘") + stdout.count("failed")

            description = f"API 测试报告 - {endpoint.display_name}\n"
            description += f"执行时间: {duration:.2f}秒\n"
            if passed_count > 0 or failed_count > 0:
                description += f"通过: {passed_count} | 失败: {failed_count}"

            # 创建附件
            attachment = Attachment(
                entity_type=AttachmentEntityType.API_TEST_REPORT,
                entity_id=UUID(endpoint_id),
                project_id=endpoint.project_id,
                file_name=f"api-test-report-{timestamp}.zip",
                file_size=len(zip_bytes),
                content_type="application/zip",
                object_name=object_name,
                description=description,
                created_by="api-agent"
            )

            session.add(attachment)
            await session.commit()
            await session.refresh(attachment)

            print(f"[API Report] 附件记录已创建: {attachment.id}")

            # 5. 清理临时 ZIP 文件
            try:
                zip_path.unlink()
                print(f"[API Report] 临时 ZIP 文件已清理: {zip_path}")
            except Exception as e:
                print(f"[API Report] 清理临时 ZIP 文件失败: {e}")

            # 6. 清理报告目录
            try:
                shutil.rmtree(report_path)
                print(f"[API Report] 报告目录已清理: {report_path}")
            except Exception as e:
                print(f"[API Report] 清理报告目录失败: {e}")

            return str(attachment.id)

    except Exception as e:
        print(f"[API Report] 保存测试报告失败: {e}")
        import traceback
        traceback.print_exc()
        return None


@tool
async def get_test_execution_status(
    execution_id: str
) -> str:
    """
    获取测试执行状态（占位符，未来可扩展为异步执行查询）

    Args:
        execution_id: 执行 ID

    Returns:
        JSON 格式的执行状态
    """
    return json.dumps({
        "success": True,
        "execution_id": execution_id,
        "status": "completed",
        "message": "当前版本仅支持同步执行，不支持异步状态查询"
    }, ensure_ascii=False, indent=2)
