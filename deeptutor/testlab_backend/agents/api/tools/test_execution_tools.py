"""
API 测试执行工具

提供测试执行、结果收集等功能
"""

import locale

import json
import subprocess
from pathlib import Path
from typing import Optional
from datetime import datetime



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

from langchain_core.tools import tool

from deeptutor.testlab_backend.config import settings


@tool
async def run_tests(
    test_path: str,
    framework: str = "pytest",
    reporter: str = "list",
    project_identifier: str = ""
) -> str:
    """
    运行 API 测试并收集结果

    pytest 执行会自动在「测试报告」页登记一条运行记录(含失败详情与 allure 报告),
    前提是通过 project_identifier 传入项目标识。

    Args:
        test_path: 测试文件路径或目录（pytest 时相对于 apitest 框架根目录）
        framework: 测试框架 (pytest, playwright, jest)
        reporter: 报告格式 (list, json, html)
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户

    Returns:
        JSON 格式的测试执行结果

    Example:
        >>> result = await run_tests(
        ...     test_path="tests",
        ...     framework="pytest",
        ...     reporter="json",
        ...     project_identifier="PR-1"
        ... )
    """
    try:
        if framework == "pytest":
            # 委托共享执行器:跑 pytest + 解析 junit + allure 报告 + 登记运行记录
            from deeptutor.testlab_backend.config.database import get_db
            from deeptutor.testlab_backend.models.project import Project
            from sqlalchemy import select as _select
            from deeptutor.testlab_backend.services import api_case_runner as case_runner

            root = Path(settings.api_workspace_root).resolve()
            cleaned = test_path.strip().lstrip("./\\").strip("/\\")
            target = (root / cleaned).resolve()
            try:
                target.relative_to(root)
            except ValueError:
                return json.dumps({
                    "success": False,
                    "error": f"测试路径必须位于测试框架目录内: {cleaned}"
                }, ensure_ascii=False, indent=2)
            if not target.exists():
                return json.dumps({
                    "success": False,
                    "error": f"测试路径不存在: {target}"
                }, ensure_ascii=False, indent=2)

            if not project_identifier:
                return json.dumps({
                    "success": False,
                    "error": "缺少 project_identifier,无法登记运行记录;请从运行时上下文获取项目标识后重试"
                }, ensure_ascii=False, indent=2)

            async for db in get_db():
                project = (
                    await db.execute(
                        _select(Project).where(Project.identifier == project_identifier)
                    )
                ).scalar_one_or_none()
                if not project:
                    return json.dumps({
                        "success": False,
                        "error": f"项目 {project_identifier} 不存在"
                    }, ensure_ascii=False, indent=2)

                record = await case_runner.record_chat_script_run(
                    db, project, script_abs=target, timeout=300
                )

            if record.get("run_id"):
                return json.dumps({
                    "success": record["status"] == "completed",
                    "exit_code": 0 if record["status"] == "completed" else 1,
                    "stdout": record.get("output_tail", ""),
                    "stderr": "",
                    "framework": framework,
                    "test_path": test_path,
                    "timestamp": datetime.now().isoformat(),
                    "run_record": {k: v for k, v in record.items() if k != "output_tail"},
                    "message": f"执行完成,已登记运行记录 {record['identifier']}(测试报告页可见)"
                }, ensure_ascii=False, indent=2)
            return json.dumps({
                "success": False,
                "error": record.get("error", "执行失败"),
                "framework": framework,
                "test_path": test_path,
            }, ensure_ascii=False, indent=2)

        # 确定测试命令
        if framework == "playwright":
            cmd = ["npx", "playwright", "test", test_path, f"--reporter={reporter}"]
        elif framework == "jest":
            cmd = ["npm", "test", "--", test_path, f"--reporter={reporter}"]
        else:
            return json.dumps({
                "success": False,
                "error": f"不支持的测试框架: {framework}"
            }, ensure_ascii=False, indent=2)

        # 执行测试（按字节捕获输出，避免 Windows 本地编码导致解码错误）
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=False,
            timeout=300,  # 5分钟超时
        )

        stdout = _safe_decode_output(result.stdout)
        stderr = _safe_decode_output(result.stderr)

        return json.dumps({
            "success": result.returncode == 0,
            "exit_code": result.returncode,
            "stdout": stdout,
            "stderr": stderr,
            "framework": framework,
            "test_path": test_path,
            "timestamp": datetime.now().isoformat()
        }, ensure_ascii=False, indent=2)

    except subprocess.TimeoutExpired:
        return json.dumps({
            "success": False,
            "error": "测试执行超时（5分钟）"
        }, ensure_ascii=False, indent=2)
    except Exception as e:
        return json.dumps({
            "success": False,
            "error": f"测试执行失败: {str(e)}"
        }, ensure_ascii=False, indent=2)


@tool
async def run_test_suite(
    project_identifier: str,
    endpoint_ids: list[str],
    framework: str = "pytest"
) -> str:
    """
    批量运行多个端点的测试

    Args:
        project_identifier: 项目标识符
        endpoint_ids: 端点 ID 列表
        framework: 测试框架

    Returns:
        JSON 格式的批量测试执行结果
    """
    try:
        results = []
        success_count = 0
        failed_count = 0

        for endpoint_id in endpoint_ids:
            # 构建测试路径
            test_path = f"./api-tests/{project_identifier}/endpoints/{endpoint_id}"

            # 运行测试
            result = await run_tests(
                test_path=test_path,
                framework=framework,
                reporter="json"
            )

            result_data = json.loads(result)
            results.append({
                "endpoint_id": endpoint_id,
                "result": result_data
            })

            if result_data.get("success"):
                success_count += 1
            else:
                failed_count += 1

        return json.dumps({
            "success": True,
            "summary": {
                "total": len(endpoint_ids),
                "success": success_count,
                "failed": failed_count
            },
            "results": results
        }, ensure_ascii=False, indent=2)

    except Exception as e:
        return json.dumps({
            "success": False,
            "error": f"批量测试执行失败: {str(e)}"
        }, ensure_ascii=False, indent=2)


@tool
async def parse_test_results(
    result_output: str
) -> str:
    """
    解析测试输出并提取关键信息

    Args:
        result_output: 测试运行的原始输出

    Returns:
        JSON 格式的解析结果
    """
    try:
        # 尝试解析 JSON 输出
        if result_output.strip().startswith("{"):
            data = json.loads(result_output)
            return json.dumps({
                "success": True,
                "parsed": True,
                "data": data
            }, ensure_ascii=False, indent=2)

        # 解析文本输出
        lines = result_output.split("\n")
        passed = []
        failed = []
        skipped = []

        for line in lines:
            if "✓" in line or "PASS" in line or "passed" in line:
                passed.append(line.strip())
            elif "✗" in line or "FAIL" in line or "failed" in line:
                failed.append(line.strip())
            elif "○" in line or "skipped" in line:
                skipped.append(line.strip())

        return json.dumps({
            "success": True,
            "parsed": True,
            "summary": {
                "passed": len(passed),
                "failed": len(failed),
                "skipped": len(skipped)
            },
            "details": {
                "passed": passed[:10],  # 最多返回10个
                "failed": failed[:10],
                "skipped": skipped[:10]
            }
        }, ensure_ascii=False, indent=2)

    except Exception as e:
        return json.dumps({
            "success": False,
            "error": f"解析测试结果失败: {str(e)}"
        }, ensure_ascii=False, indent=2)
