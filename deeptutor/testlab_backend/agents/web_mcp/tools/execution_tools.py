"""
Web 测试脚本执行工具

提供在 测试目录中执行 Playwright 脚本的功能
"""
"""
版权所有 (c) 2023-2026 北京慧测信息技术有限公司(但问智能) 保留所有权利。

本代码版权归北京慧测信息技术有限公司(但问智能)所有，仅用于学习交流目的，未经公司商业授权，
不得用于任何商业用途，包括但不限于商业环境部署、售卖或以任何形式进行商业获利。违者必究。

授权商业应用请联系微信：huice666
"""


import os
import sys
import json
import locale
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
from deeptutor.testlab_backend.models.web_function import WebSubFunction
from deeptutor.testlab_backend.models.web_test import WebTest, WebTestRun
from deeptutor.testlab_backend.config.minio_client import MinIOClient


@tool
async def find_web_test(
    sub_function_id: Optional[str] = None,
    name_contains: Optional[str] = None,
    project_identifier: Optional[str] = None,
) -> dict:
    """反查已登记的 WebTest 用例库记录(拿 web_test_id 的唯一入口)。

    用户说"继续/重跑之前场景的套件"时必须先用本工具查 web_test_id,再交给
    run_webtest_suite;禁止把附件 id、sub_function_id 当 web_test_id 瞎试,
    也禁止为此重新 save_web_test_script(已有套件重存会造成覆盖)。

    三个过滤条件至少给一个;按创建时间倒序返回,最多 20 条。

    Args:
        sub_function_id: 场景(子功能)ID,最精确
        name_contains: 用例名/场景名包含的关键字(模糊)
        project_identifier: 项目标识(与 name_contains 同传时收敛范围)

    Returns:
        dict: web_tests 列表,每条含 id(=web_test_id)、identifier、name、
              script_language、base_url、script_path、created_at
    """
    if not (sub_function_id or name_contains):
        return {
            "success": False,
            "error": "至少提供 sub_function_id 或 name_contains 之一",
        }
    stmt = select(WebTest).order_by(WebTest.created_at.desc()).limit(20)
    if sub_function_id:
        try:
            stmt = stmt.where(WebTest.sub_function_id == UUID(sub_function_id))
        except (ValueError, AttributeError):
            return {"success": False, "error": f"Invalid sub_function_id format: {sub_function_id}"}
    if name_contains:
        stmt = stmt.where(WebTest.name.ilike(f"%{name_contains}%"))
    if project_identifier:
        from deeptutor.testlab_backend.models.project import Project
        stmt = stmt.join(Project, WebTest.project_id == Project.id).where(
            Project.identifier == project_identifier
        )
    async with async_session_factory() as session:
        rows = (await session.execute(stmt)).scalars().all()
    return {
        "success": True,
        "count": len(rows),
        "web_tests": [
            {
                "id": str(r.id),
                "identifier": r.identifier,
                "name": r.name,
                "sub_function_id": str(r.sub_function_id) if r.sub_function_id else None,
                "script_language": r.script_language,
                "base_url": r.base_url,
                "script_path": r.script_path,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ],
        "hint": "python 套件把 id 传给 run_webtest_suite;typescript 存量脚本用 execute_web_script",
    }


@tool
async def list_webtest_suite_cases(
    web_test_id: str,
    name_contains: Optional[str] = None,
) -> dict:
    """只收集、绝不执行 Python 套件，返回供精确选择使用的真实用例名。

    用户说“依赖某场景的登录成功”等指定案例时，先调用本工具确认唯一正向
    成功案例，再把 case_name 原样交给 run_webtest_suite；不得改跑完整前置套件。

    Args:
        web_test_id: find_web_test 返回的真实套件 ID。
        name_contains: 可选的用例名子串，用于缩小候选列表，不是执行表达式。

    Returns:
        dict: collected_cases（每个含 case_name/node_id）。参数化用例对应同一
        case_name；执行时将精确运行该函数收集出的全部参数行。结果不启动浏览器、
        不写入测试报告；收集或导入失败即停止。
    """
    from deeptutor.testlab_backend.services import web_case_runner

    try:
        test_uuid = UUID(web_test_id)
    except (ValueError, AttributeError):
        return {"success": False, "error": f"Invalid web_test_id format: {web_test_id}"}
    if name_contains is not None and (
        not isinstance(name_contains, str) or not name_contains.strip()
        or len(name_contains) > 200
    ):
        return {"success": False, "error": "name_contains 必须是长度 1–200 的非空用例名片段"}

    async with async_session_factory() as session:
        web_test = await session.get(WebTest, test_uuid)
        if not web_test:
            return {"success": False, "error": f"Web 测试不存在: {web_test_id}"}
        if web_test.script_language != "python":
            return {"success": False, "error": "指定案例执行只支持 Python pytest 套件"}
        script_abs = web_case_runner.resolve_script(web_test.script_path)
        if not script_abs:
            return {"success": False, "error": f"套件脚本不存在: {web_test.script_path}"}
        try:
            collected = await web_case_runner.collect_webtest_cases(script_abs)
        except ValueError as exc:
            return {"success": False, "error": str(exc), "cases_fabricated": False}

    phrase = name_contains.strip().casefold() if name_contains else None
    cases = [
        case for case in collected
        if phrase is None or phrase in case["case_name"].casefold()
    ]
    return {
        "success": True, "web_test_id": web_test_id,
        "selection_mode": "preview_only", "cases_fabricated": False,
        "total_collected": len(collected), "matched_count": len(cases),
        "collected_cases": cases[:200], "results_truncated": len(cases) > 200,
        "hint": "只执行前置成功案例时，把唯一候选的 case_name 传给 run_webtest_suite(case_name=...)；零匹配或同名歧义时停止选择，不得退回完整套件。",
    }


@tool
async def run_webtest_suite(
    web_test_id: str,
    base_url: Optional[str] = None,
    headless: bool = True,
    timeout: Optional[int] = None,
    case_name: Optional[str] = None,
) -> dict:
    """
    执行 python 套件(playwright-cli 语义):workspace/webtest 下的 pytest 脚本。

    用于执行 save_web_test_script(python)沉淀的用例库套件。提交后立即返回 run_id，
    实际 pytest 由独立后台任务执行，不随 AI 请求取消；运行记录自动登记到
    「Web 测试 → 测试报告」。必须用 get_test_execution_status(run_id) 查询进度和
    真实终态，不能把成功提交当成测试通过。存量 typescript 脚本请继续用 execute_web_script。

    Args:
        web_test_id: 用例库 Web 测试 ID(save_web_test_script 返回的 web_test_id)
        base_url: 校准并覆盖本次运行的目标站点地址(默认沿用 WebTest 记录的地址);
                  单条前置执行和普通执行都不会隐式改写已保存的套件地址，
                  只有显式启用持久化地址的调用者才改变记录
        headless: 无头模式(默认 True;调试时传 False 看浏览器界面)
        timeout: 整体执行超时秒数(默认 300;用例多且单条含登录等重交互时可调大,
                 上限 1800;注意:超时被杀只会返回已捕获输出,没有结构化结果)
        case_name: 可选的精确 pytest 函数名，从 list_webtest_suite_cases 返回结果复制；
                 仅用于用户明确指定的前置/单条用例。依赖“登录成功”只选该场景中唯一
                 正向成功案例，不传 case_name 才是完整回归。零匹配、歧义或非法输入拒绝执行，
                 绝不自动退回完整套件。参数化时运行该函数经收集的全部参数行，不选择第一条。

    Returns:
        dict: run_id、identifier、status=running 和查询指引；通过/失败计数须在
              get_test_execution_status 返回终态后读取，不得根据提交成功推断通过。
    """
    from deeptutor.testlab_backend.models.project import Project
    from deeptutor.testlab_backend.services.web_case_runner import normalize_case_name

    try:
        case_name = normalize_case_name(case_name)
    except ValueError as exc:
        return {"success": False, "error": str(exc), "cases_fabricated": False}
    from deeptutor.testlab_backend.services import web_case_runner

    try:
        wt_uuid = UUID(web_test_id)
    except (ValueError, AttributeError):
        return {"success": False, "error": f"Invalid web_test_id format: {web_test_id}"}

    async with async_session_factory() as session:
        web_test = await session.get(WebTest, wt_uuid)
        if not web_test:
            return {"success": False, "error": f"Web 测试不存在: {web_test_id}"}
        if web_test.script_language != "python":
            return {
                "success": False,
                "error": f"该用例是 {web_test.script_language} 脚本,请用 execute_web_script 执行",
            }
        project = await session.get(Project, web_test.project_id)
        if not project:
            return {"success": False, "error": f"项目不存在: {web_test.project_id}"}

        cfg: Dict[str, Any] = {
            "headless": headless,
            "selection_mode": "single_case" if case_name is not None else "full_suite",
            "cases": {"selected_cases": [case_name] if case_name is not None else []},
        }
        if base_url is not None:
            cfg["persist_base_url"] = True
            try:
                cfg["base_url"] = web_case_runner.normalize_base_url(base_url)
            except ValueError as exc:
                return {"success": False, "error": str(exc)}
        if timeout is not None:
            cfg["timeout"] = max(60, min(1800, int(timeout)))
        if case_name is not None:
            script_abs = web_case_runner.resolve_script(web_test.script_path)
            if not script_abs:
                return {
                    "success": False, "execution_started": False,
                    "error": f"套件脚本不存在: {web_test.script_path}", "cases_fabricated": False,
                }
            try:
                cfg["selection"] = await web_case_runner._resolve_selection(script_abs, cfg)
            except ValueError as exc:
                return {
                    "success": False, "execution_started": False,
                    "error": str(exc), "selection_mode": "single_case",
                    "selected_cases": [case_name], "cases_fabricated": False,
                }
        from deeptutor.testlab_backend.services.test_execution_aggregation import (
            execute_web_suites, web_run_status,
        )
        try:
            result = await execute_web_suites(
                session, project, [web_test], execution_config=cfg,
            )
        except ValueError as exc:
            return {
                "success": False, "execution_started": False, "error": str(exc),
                "cases_fabricated": False,
            }
        initial_status = None
        if result.get("status") == "running":
            persisted = await session.get(WebTestRun, UUID(result["run_id"]))
            if persisted is not None:
                initial_status = web_run_status(persisted)

    if result.get("status") == "running":
        # _create_run() owns its task and private DB sessions. Returning here does
        # not cancel that task when the model turn or this MCP request finishes.
        selected = (project.identifier, web_test.name)
        return {
            **(initial_status or {
                "success": None, "execution_id": result["run_id"],
                "run_id": result["run_id"], "identifier": result["identifier"],
                "status": "running", "execution_started": True,
                "current_step": web_test.name,
            }),
            "web_test_id": str(web_test.id),
            "project_identifier": selected[0], "scenario_name": selected[1],
            "execution_started": True,
            "next_step": (
                f"调用 get_test_execution_status(execution_id={result['run_id']!r}, wait_seconds=20) "
                "读取真实进度；不要重复提交套件。状态为 running 时如实报告当前步骤，"
                "终态后读取 passed/failed/error_message，再决定修复或验收。"
            ),
        }

    if result.get("status") == "error":
        return {
            "success": False,
            "error": result.get("error", "执行失败"),
            # Failure before a running record is distinct from an actual pytest
            # failure; the Agent must not mistake it for evidence of execution.
            "execution_started": False,
            **{key: value for key, value in result.items()
               if key in {"status", "selection_mode", "selected_cases", "cases_fabricated"}},
        }
    payload: Dict[str, Any] = {
        "success": result["status"] == "completed",
        **result,
    }
    if not payload["success"] and result.get("failure_category"):
        payload["next_step"] = (
            "按 failure_category 自愈:"
            "service_unreachable→不要空跑,确认站点可访问后再复跑;"
            "env_config/browser_env→先 check_web_test_env 预检,修正环境后复跑;"
            "auth→核实账号密码等凭证,凭证错误直接报告用户,不要改脚本硬试;"
            "locator_assert/script_error→用 browser_navigate+browser_snapshot 定位真实页面状态,"
            "save_web_test_script 修复后复跑;"
            "timeout→区分脚本死等(修等待策略复跑)与站点慢(报告用户);"
            "同一套件修复→复跑最多 3 轮,3 轮仍失败停止并向用户输出人工介入说明;"
            "禁止用与本次完全相同的参数重复调用(系统会拦截)"
        )
    return payload


@tool
async def check_web_test_env(base_url: Optional[str] = None) -> str:
    """预检 Web 用例执行环境:目标站点可达性、webtest 工作区(pytest/conftest)、
    pytest/allure/playwright 依赖、playwright 浏览器二进制、常驻 @playwright/mcp(8931)探索服务。
    批量执行前或出现 env_config/browser_env/service_unreachable 类失败时使用。

    Args:
        base_url: 目标站点地址(套件记录里的地址;不传则只查本地环境)
    """
    import asyncio
    import importlib.util
    import urllib.request
    import urllib.error

    from deeptutor.testlab_backend.services.webtest_workspace import webtest_root

    checks: Dict[str, Any] = {}

    root = webtest_root()
    checks["workspace"] = {
        "root": str(root),
        "exists": root.is_dir(),
        "conftest": (root / "conftest.py").is_file(),
    }

    checks["dependencies"] = {
        name: bool(importlib.util.find_spec(name))
        for name in ("pytest", "allure_pytest", "playwright")
    }

    ms_pw = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData/Local"))) / "ms-playwright"
    browsers = sorted(p.name for p in ms_pw.glob("chromium*")) if ms_pw.is_dir() else []
    checks["playwright_browsers"] = browsers or "未发现 chromium(参考项目 venv 内执行 playwright install 安装)"

    async def _tcp_probe(host: str, port: int) -> bool:
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=1.5)
            writer.close()
            await writer.wait_closed()
            return True
        except (OSError, asyncio.TimeoutError):
            return False

    checks["explore_mcp_8931"] = "可达" if await _tcp_probe("127.0.0.1", 8931) else "不可达(页面探索 playwright__browser_* 工具不可用,生成场景前需启动常驻服务)"

    if base_url:
        def _probe(url: str) -> Dict[str, Any]:
            try:
                with urllib.request.urlopen(url, timeout=5) as resp:
                    return {"reachable": True, "http_status": resp.status}
            except urllib.error.HTTPError as exc:
                return {"reachable": True, "http_status": exc.code}
            except Exception as exc:  # noqa: BLE001
                return {"reachable": False, "error": f"{type(exc).__name__}: {exc}"}

        checks["base_url"] = {"url": base_url, "probe": await asyncio.to_thread(_probe, base_url)}

    from deeptutor.testlab_backend.services import midscene_service
    checks["midscene_fallback"] = midscene_service.bridge_status()

    dep_missing = [k for k, ok in checks["dependencies"].items() if not ok]
    verdict = "ok"
    if dep_missing:
        verdict = "problem: 缺少依赖 " + ",".join(dep_missing)
    elif not isinstance(checks["playwright_browsers"], list):
        verdict = "problem: playwright 浏览器未安装"
    elif not checks["workspace"]["exists"] or not checks["workspace"]["conftest"]:
        verdict = "problem: webtest 工作区不完整"
    elif base_url and not checks["base_url"]["probe"].get("reachable"):
        verdict = "problem: 目标站点不可达(请先确认服务已启动、地址正确,不要反复执行空耗)"

    data: Dict[str, Any] = {**checks, "verdict": verdict, "note": "verdict 非 ok 时先修环境再复跑;环境类问题修复后复跑不计入修复轮次"}
    if checks.get("explore_mcp_8931") != "可达":
        data["explore_blocked"] = True
        data["explore_guidance"] = (
            "8931 探索服务不可达意味着你没有 playwright__browser_* 工具。若当前任务涉及页面探索/生成新测试,"
            "必须立即停止并在对话告知用户「请先启动常驻 playwright-mcp(8931)再让我继续」,"
            "禁止用 shell/探测脚本/猜定位器顶替硬闯(会磨到系统上限被强制中断);仅执行已有套件不受影响。"
        )

    return json.dumps({"success": True, "data": data}, ensure_ascii=False, indent=2)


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
WORKSPACE_TESTS_ROOT = Path(settings.web_mcp_workspace_root) / "tests"


def get_workspace_tests_dir() -> Path:
    """
    获取 WORKSPACE 测试目录路径

    Returns:
        WORKSPACE 测试目录的绝对路径
    """
    return WORKSPACE_TESTS_ROOT
# pragma: no cover  MC80OmFIVnBZMlhsa0pYb2phTTZhR052UVE9PTpiMDdiMjQ4Mw==


def get_project_root() -> Path:
    """
    获取项目根目录（用于在 测试目录中找到 package.json）

    Returns:
        项目根目录的绝对路径
    """
    # 需要往上找到项目根目录
    return Path(settings.web_mcp_workspace_root)


@tool
async def execute_web_script(
    local_script_path: str,
    framework: str = "playwright",
    reporter: str = "html",
    project_identifier: str = "PR-1",
    sub_function_id: Optional[str] = None
) -> str:
    """
    执行已下载到 MCP 测试目录的 Web 测试脚本

    此工具会：
    1. 验证脚本文件存在于 workspace 测试目录
    2. 执行 Playwright 测试
    3. 生成测试报告（HTML/JSON）
    4. 将测试报告保存到 MinIO
    5. 在数据库中创建测试报告附件记录
    6. 更新子功能的测试运行次数
    7. 清理临时报告文件

    Args:
        local_script_path: 本地脚本文件的完整路径（相对或绝对路径）
        framework: 测试框架 (playwright, jest, pytest)
        reporter: 报告格式 (html, json, list)
        project_identifier: 项目标识符，用于保存测试报告
        sub_function_id: 子功能 ID（可选，用于更新测试统计）

    Returns:
        JSON 格式的执行结果，包含：
        - success: 是否成功
        - script_path: 执行的脚本路径
        - execution_result: 执行结果（stdout, stderr, duration, return_code）
        - report_attachment_id: 测试报告附件 ID（如果生成了报告）
        - error: 错误信息（如果有）

    Example:
        >>> result = await execute_web_script(
        ...     local_script_path="backend/workspace/web/tests/login_test.spec.ts",
        ...     framework="playwright",
        ...     reporter="html",
        ...     project_identifier="PR-3",
        ...     sub_function_id="5ea81a5f-c97b-4a36-a680-13637f1b9eed"
        ... )
    """
    try:
        # 1. 解析脚本路径
        script_path = Path(local_script_path)
        project_root = Path(settings.web_mcp_workspace_root)

        relative_path = script_path.relative_to(project_root)
        # 如果是相对路径，从 workspace 测试目录解析
        if script_path == relative_path:
            workspace_tests_dir = get_workspace_tests_dir()
            script_path = workspace_tests_dir / script_path

        # 2. 验证脚本文件存在
        if not script_path.exists():
            return json.dumps({
                "success": False,
                "error": f"脚本文件不存在: {script_path}"
            }, ensure_ascii=False, indent=2)

        script_filename = script_path.name

        print(f"[Web Script Execution] 准备执行脚本: {script_path}")

        # 3. 确定项目根目录（包含 package.json 和 node_modules）
        # 项目根目录应该是 backend/mcp/web/

# noqa  MS80OmFIVnBZMlhsa0pYb2phTTZhR052UVE9PTpiMDdiMjQ4Mw==

        # 4. 确定相对路径（相对于项目根目录）
        relative_path = script_path.relative_to(project_root)

        print(f"[Web Script Execution] 项目根目录: {project_root}")
        print(f"[Web Script Execution] 相对脚本路径: {relative_path}")

        # 5. 执行脚本
        execution_result = await _execute_script_internal(
            script_path=str(relative_path),
            script_filename=script_filename,
            framework=framework,
            reporter=reporter,
            project_root=str(project_root)
        )

        # 6. 保存测试报告到 MinIO（如果生成了 HTML 报告）
        report_attachment_id = None
        if sub_function_id and reporter == "html" and execution_result.get("report_path"):
            # 获取子功能信息
            async with async_session_factory() as db:
                sub_function_result = await db.execute(
                    select(WebSubFunction).where(WebSubFunction.id == UUID(sub_function_id))
                )
                sub_function = sub_function_result.scalar_one_or_none()

            if sub_function:
                report_attachment_id = await _save_test_report(
                    sub_function_id=sub_function_id,
                    project_identifier=project_identifier,
                    sub_function=sub_function,
                    report_path=execution_result["report_path"],
                    execution_result=execution_result,
                    project_root=str(project_root)
                )

                # 7. 更新子功能的测试运行次数
                try:
                    async with async_session_factory() as db:
                        sub_function_result = await db.execute(
                            select(WebSubFunction).where(WebSubFunction.id == UUID(sub_function_id))
                        )
                        sub_function = sub_function_result.scalar_one_or_or_none()

                        if sub_function:
                            # 递增测试运行次数
                            sub_function.total_test_runs = (sub_function.total_test_runs or 0) + 1

                            # 更新最后运行状态
                            if execution_result.get("success"):
                                sub_function.last_run_status = "passed"
                            else:
                                sub_function.last_run_status = "failed"

                            await db.commit()
                            print(f"[Web Script Execution] 已更新子功能 {sub_function_id} 的测试运行次数")
                except Exception as e:
                    print(f"[Web Script Execution] 更新子功能测试运行次数失败: {e}")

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

        if sub_function_id:
            result["sub_function_id"] = sub_function_id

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
# fmt: off  Mi80OmFIVnBZMlhsa0pYb2phTTZhR052UVE9PTpiMDdiMjQ4Mw==

        # 确定测试命令
        is_windows = sys.platform == "win32"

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
        else:
            return {
                "success": False,
                "error": f"不支持的测试框架: {framework}，Web 测试仅支持 playwright"
            }

        print(f"[Web Script Execution] 执行命令: {cmd if is_windows else ' '.join(cmd)}")
        print(f"[Web Script Execution] 工作目录: {project_root}")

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
            shell=is_windows,
            env=env
        )

        end_time = datetime.now()
        duration = (end_time - start_time).total_seconds()

        # 安全解码输出（兼容 Windows 本地编码）
        stdout = _safe_decode_output(result.stdout)
        stderr = _safe_decode_output(result.stderr)
        return_code = result.returncode

        print(f"[Web Script Execution] 执行完成，返回码: {return_code}")
        print(f"[Web Script Execution] 执行时间: {duration:.2f}s")

        # 检查是否生成了 HTML 报告
        report_path = None
        if reporter == "html":
            report_dir = Path(project_root) / "playwright-report"
            index_html = report_dir / "index.html"
            if index_html.exists():
                report_path = str(report_dir)
                print(f"[Web Script Execution] HTML 报告已生成: {report_path}")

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
    sub_function_id: str,
    project_identifier: str,
    sub_function: WebSubFunction,
    report_path: str,
    execution_result: Dict[str, Any],
    project_root: str
) -> Optional[str]:
    """
    保存测试报告到 MinIO 并创建附件记录

    Args:
        sub_function_id: 子功能 ID
        project_identifier: 项目标识符
        sub_function: 子功能对象
        report_path: 报告目录路径
        execution_result: 执行结果
        project_root: 项目根目录

    Returns:
        附件 ID，如果保存失败则返回 None
    """
    try:
        # 1. 将报告目录打包成 ZIP
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        zip_filename = f"web_test_report_{timestamp}.zip"
        zip_path = Path(project_root) / zip_filename

        print(f"[Web Report] 打包测试报告: {report_path} -> {zip_path}")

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
        object_name = f"web-tests/{project_identifier}/sub-functions/{sub_function_id}/test-report-{timestamp}.zip"
        MinIOClient.upload_bytes(
            object_name=object_name,
            data=zip_bytes,
            content_type="application/zip"
        )

        print(f"[Web Report] 报告已上传到 MinIO: {object_name}")
# fmt: off  My80OmFIVnBZMlhsa0pYb2phTTZhR052UVE9PTpiMDdiMjQ4Mw==

        # 4. 创建附件记录
        async with async_session_factory() as session:
            # 生成报告描述
            duration = execution_result.get("duration", 0)
            stdout = execution_result.get("stdout", "")

            # 尝试解析测试结果
            passed_count = stdout.count("✓") + stdout.count("passed")
            failed_count = stdout.count("✘") + stdout.count("failed")

            description = f"Web 测试报告 - {sub_function.display_name}\n"
            description += f"执行时间: {duration:.2f}秒\n"
            if passed_count > 0 or failed_count > 0:
                description += f"通过: {passed_count} | 失败: {failed_count}"

            # 创建附件
            attachment = Attachment(
                entity_type=AttachmentEntityType.WEB_TEST_REPORT,
                entity_id=UUID(sub_function_id),
                project_id=sub_function.project_id,
                file_name=f"web-test-report-{timestamp}.zip",
                file_size=len(zip_bytes),
                content_type="application/zip",
                object_name=object_name,
                description=description,
                created_by="web-agent"
            )

            session.add(attachment)
            await session.commit()
            await session.refresh(attachment)

            print(f"[Web Report] 附件记录已创建: {attachment.id}")

            # 5. 清理临时 ZIP 文件
            try:
                zip_path.unlink()
                print(f"[Web Report] 临时 ZIP 文件已清理: {zip_path}")
            except Exception as e:
                print(f"[Web Report] 清理临时 ZIP 文件失败: {e}")

            # 6. 清理报告目录
            try:
                shutil.rmtree(report_path)
                print(f"[Web Report] 报告目录已清理: {report_path}")
            except Exception as e:
                print(f"[Web Report] 清理报告目录失败: {e}")

            return str(attachment.id)

    except Exception as e:
        print(f"[Web Report] 保存测试报告失败: {e}")
        import traceback
        traceback.print_exc()
        return None


@tool
async def midscene_web_drive(
    instruction: str,
    url: str,
    mode: str = "act",
    headless: bool = True,
    timeout_seconds: int = 180,
) -> dict:
    """AI 视觉兜底(火山引擎 Midscene):用自然语言在真实页面上推进/断言,返回截图与日志。

    使用时机(满足其一才允许调用):
    - run_webtest_suite 返回 midscene_available=true(同一目标 locator_assert 连续 ≥3 次,修复无果)
    - playwright 定位/交互已明确无法推进,且你已用 browser_snapshot 确认定位器写不出来
    不要用它替代 run_webtest_suite 跑正式用例;它的使命是"把当前这一步走过去 + 取证",
    拿到截图和日志后仍要 save_web_test_script 修回 python 脚本并复跑套件。

    Args:
        instruction: 自然语言指令,act 模式描述动作(如「点击右上角登录按钮,
            输入 admin@test.com/密码并提交,等待跳转到控制台」);assert 模式描述断言
        url: 目标页面地址(从哪个页面开始)
        mode: act=推进动作(默认) / assert=断言检查(失败即返回 success=false)
        headless: 无头模式(默认 True;调试时传 False 看浏览器界面)
        timeout_seconds: 单次执行超时(默认 180s;含模型调用,复杂指令可调大)

    Returns:
        dict: success、duration_seconds、finalUrl、screenshot_path、log、error
    """
    import asyncio

    from deeptutor.testlab_backend.services import midscene_service
    from deeptutor.testlab_backend.services.webtest_workspace import webtest_root

    status = midscene_service.bridge_status()
    if not status["installed"]:
        return {
            "success": False,
            "error": f"midscene 桥未安装({status['bridge_dir']})",
            "next_step": "在对话告知用户执行一次安装:cd backend/workspace/midscene-bridge && npm install,装好后重试;"
            "不要自己用 shell 装(需用户确认),也不要改用其他方式顶替",
        }
    if not status["model_configured"]:
        return {
            "success": False,
            "error": "未配置 Midscene 视觉模型凭证(MIDSCENE_MODEL_* 或 image_parser ARK)",
            "next_step": "在对话告知用户在 .env 配置 MIDSCENE_MODEL_API_KEY/BASE_URL/NAME"
            "(也可复用 image_parser 的火山 ARK 配置),配置后重试",
        }

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    shot = webtest_root() / "midscene-shots" / f"midscene_{ts}_{mode}.png"
    result = await asyncio.to_thread(
        midscene_service.run_web_action,
        mode=mode,
        instruction=instruction,
        url=url,
        headless=headless,
        screenshot_path=shot,
        timeout_s=int(timeout_seconds),
    )
    if result.get("success"):
        result["next_step"] = (
            "已用 AI 视觉推进成功:查看 screenshot_path 的截图与 log,"
            "据此把 python 脚本的定位器/断言改成真实可用内容,save_web_test_script 更新后 run_webtest_suite 复跑"
        )
    else:
        result["next_step"] = (
            "midscene 也未推进成功:看 error 判断是模型理解不了界面、页面本身异常还是凭证/环境问题;"
            "同一目标同一指令不要原样重试;调整 instruction 描述(更具体/拆步骤)再试,"
            "仍不行则停止,按人工介入格式向用户输出"
        )
    return result


@tool
async def get_test_execution_status(execution_id: str, wait_seconds: int = 0) -> dict:
    """读取 WebTestRun 的真实执行阶段和正式结果，不伪造进度或通过数。

    Args:
        execution_id: run_webtest_suite 返回的 run_id（不是套件 ID 或 WTR 编号）。
        wait_seconds: 本次最多等待 0–30 秒；终态立即返回，运行中不会重复发起执行。
    """
    import asyncio

    from deeptutor.testlab_backend.services.test_execution_aggregation import web_run_status

    try:
        run_id = UUID(execution_id)
    except (ValueError, AttributeError):
        return {"success": False, "error": "execution_id 必须是 run_webtest_suite 返回的 UUID"}
    if not isinstance(wait_seconds, int) or isinstance(wait_seconds, bool) or not 0 <= wait_seconds <= 30:
        return {"success": False, "error": "wait_seconds 必须是 0–30 的整数"}

    deadline = asyncio.get_running_loop().time() + wait_seconds
    async with async_session_factory() as session:
        while True:
            run = await session.get(WebTestRun, run_id)
            if run is None:
                return {"success": False, "execution_id": execution_id, "error": "Web 运行不存在"}
            from deeptutor.testlab_backend.services.web_case_runner import recover_web_runs
            recovered = await recover_web_runs(session)
            if recovered["recovered"]:
                await session.commit()
            await session.refresh(run)
            payload = web_run_status(run)
            if payload["status"] != "running" or asyncio.get_running_loop().time() >= deadline:
                return payload
            await asyncio.sleep(min(1.0, max(0.0, deadline - asyncio.get_running_loop().time())))
