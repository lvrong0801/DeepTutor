"""
Web 测试成果物管理工具

用于保存和查询 Web 子功能相关的测试成果物：
- 测试计划 (test_plan)
- 测试用例 (test_case)
- 测试脚本 (test_script)
- 测试报告 (test_report)
"""
"""
版权所有 (c) 2023-2026 北京慧测信息技术有限公司(但问智能) 保留所有权利。

本代码版权归北京慧测信息技术有限公司(但问智能)所有，仅用于学习交流目的，未经公司商业授权，
不得用于任何商业用途，包括但不限于商业环境部署、售卖或以任何形式进行商业获利。违者必究。

授权商业应用请联系微信：huice666
"""


import asyncio
import hashlib
import json
import os
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional
from uuid import UUID, uuid4
from datetime import datetime, timezone

from langchain_core.tools import tool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.models.attachment import Attachment, AttachmentEntityType
from deeptutor.testlab_backend.models.web_function import WebSubFunction
from deeptutor.testlab_backend.models.web_test import WebTest, WebTestRun
from deeptutor.testlab_backend.config.minio_client import MinIOClient
from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.config.settings import settings


def _content_version(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _html_report_bytes(raw: bytes) -> bytes | None:
    """Accept only a complete HTML document, not XML/JSON or a loose fragment."""
    if not raw or len(raw) > 128 * 1024 * 1024 or b"\x00" in raw:
        return None
    try:
        document = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    from html.parser import HTMLParser

    class DocumentParser(HTMLParser):
        void_tags = {"area", "base", "br", "col", "embed", "hr", "img", "input",
                     "link", "meta", "param", "source", "track", "wbr"}
        raw_text_tags = {"script", "style"}

        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.stack = []
            self.html_count = 0
            self.html_closed = False
            self.body_seen = False
            self.body_depth = None
            self.valid = True

        def handle_decl(self, decl):
            # An XML declaration is not a substitute for an HTML document.
            if not self.stack and decl.casefold() != "doctype html":
                self.valid = False

        def handle_starttag(self, tag, attrs):
            self._start(tag, self_closing=False)

        def handle_startendtag(self, tag, attrs):
            self._start(tag, self_closing=True)

        def _start(self, tag, *, self_closing):
            tag = tag.casefold()
            if not self.valid or self.html_closed:
                self.valid = False
                return
            if tag == "html":
                if self.html_count or self.stack:
                    self.valid = False
                    return
                self.html_count += 1
            elif not self.stack:
                self.valid = False
                return
            if tag == "body" and self.stack == ["html"] and self.body_depth is None:
                self.body_seen = True
                self.body_depth = len(self.stack)
            if self.stack and self.stack[-1] in self.raw_text_tags:
                self.valid = False
                return
            if not self_closing and tag not in self.void_tags:
                self.stack.append(tag)
                if tag in self.raw_text_tags:
                    self.set_cdata_mode(tag)

        def handle_endtag(self, tag):
            if not self.valid:
                return
            tag = tag.casefold()
            if tag in self.void_tags or not self.stack or self.stack[-1] != tag:
                self.valid = False
                return
            self.stack.pop()
            if tag in self.raw_text_tags:
                self.clear_cdata_mode()
            if tag == "body":
                self.body_depth = None
            if tag == "html":
                self.html_closed = True

    parser = DocumentParser()
    try:
        parser.feed(document)
        parser.close()
    except Exception:
        return None
    complete = (
        parser.valid and parser.html_count == 1 and parser.html_closed
        and not parser.stack
    )
    return raw if complete else None


def _invalid_html_report() -> dict:
    return {
        "success": False,
        "code": "invalid_html_report",
        "error": "报告必须是包含 HTML 根元素的有效 UTF-8 HTML；JUnit XML、JSON 或仅命名为 .html 的文件均不能保存为 Allure 大报告。本次未上传、未修改报告指针或附件记录。",
        "hint": "请保存正式执行生成的 allure-reports/{project}/{run}/index.html；原始逐用例结果请使用 /junit 专用下载接口，不要传给报告工具。",
    }


def _script_conflict(current_version: str) -> dict:
    return {
        "success": False,
        "error": "脚本已由其他执行者更新，本次修改未覆盖任何附件、本地套件或用例库记录",
        "code": "script_version_conflict",
        "current_version": current_version,
        "hint": "局部修复：重新调用 get_artifact_content 获取最新内容和 content_version，在最新稿上合并修改。整套重建：重新读取并留存最新稿，确认完整新稿满足重建范围后，用新的 content_version 保存。禁止拿旧版本号直接重试。",
    }



def _acquire_script_lock(handle, deadline: float) -> None:
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        while True:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("等待脚本保存锁超时；本次未修改任何内容")
                time.sleep(0.05)
    else:
        import fcntl

        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("等待脚本保存锁超时；本次未修改任何内容")
                time.sleep(0.05)


@asynccontextmanager
async def _script_save_lock(object_name: str, timeout: float = 30.0):
    """Serialize script saves across this host's cooperating worker processes."""
    lock_dir = Path(tempfile.gettempdir()) / "deeptutor-web-script-locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(object_name.encode("utf-8")).hexdigest()
    lock_path = lock_dir / f"{key}.lock"
    handle = await asyncio.to_thread(lock_path.open, "a+b")
    locked = False
    try:
        await asyncio.to_thread(_acquire_script_lock, handle, time.monotonic() + timeout)
        locked = True
        yield
    finally:
        try:
            if locked:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            await asyncio.to_thread(handle.close)


def _resolve_workspace_path(file_path: str) -> Path:
    """
    解析文件路径，支持 MCP workspace 中的相对路径

    Args:
        file_path: 文件路径（可以是绝对路径或相对路径）

    Returns:
        解析后的绝对路径
    """
    path = Path(file_path)

    # 获取 Web workspace 根目录
    workspace_root = Path(settings.web_mcp_workspace_root).resolve()

    # 在 Windows 上，以 / 开头的路径不是真正的绝对路径（没有盘符）
    # 应该被当作相对路径处理，避免解析到 C:\
    if os.name == 'nt':  # Windows
        # 将 / 开头的路径当作相对路径
        if file_path.startswith('/') or file_path.startswith('\\'):
            # 去掉开头的 / 或 \
            file_path = file_path.lstrip('/\\')
            path = Path(file_path)

    # 如果是绝对路径，直接返回
    if path.is_absolute():
        return path

    # 检查文件是否在当前工作目录存在
    if path.exists():
        return path.resolve()

    # 尝试在 workspace 目录中查找
    workspace_path = workspace_root / path
    if workspace_path.exists():
        return workspace_path

    # 尝试在 MCP 输出目录中查找（MCP 工具可能使用环境变量指定的目录）
    mcp_output_root = settings.web_mcp_root
    if mcp_output_root:
        mcp_path = Path(mcp_output_root) / path
        if mcp_path.exists():
            return mcp_path

    # 如果都找不到，返回 workspace 路径（让调用方处理错误）
    return workspace_root / path

# fmt: off  MC80OmFIVnBZMlhsa0pYb2phTTZZMEZaY2c9PTo3NzQyM2M4Mw==

@tool
async def save_web_test_plan(
    sub_function_id: str,
    plan_path: Optional[str] = None,
    test_plan: Optional[dict] = None,
    plan_content: Optional[str] = None,
    plan_format: str = "markdown",
    project_identifier: str = ""
) -> dict:
    """
    保存 Web 子功能的测试计划到 MinIO

    支持三种方式提供测试计划内容：
    1. 通过 plan_path 指定由 web_planner 生成的测试计划文件路径
    2. 通过 test_plan 直接提供测试计划字典（JSON 格式）
    3. 通过 plan_content 直接提供测试计划内容（Markdown/字符串）

    Args:
        sub_function_id: Web 子功能 ID
        plan_path: 测试计划文件路径（由 web_planner 生成），如 "./web-test-plan.md"
        test_plan: 测试计划内容（字典格式），包含：
            - test_scenarios: 测试场景列表
            - coverage: 覆盖率分析
            - priority: 优先级评估
            - estimated_time: 预估测试时间
        plan_content: 测试计划内容（Markdown/字符串格式），可选
        plan_format: 计划格式（markdown, json），默认为 markdown
        project_identifier: 项目标识符

    Returns:
        dict: 包含 attachment_id 和 file_path 的字典
    """
    # 验证 sub_function_id 是否为有效的 UUID
    try:
        sub_function_uuid = UUID(sub_function_id)
    except (ValueError, AttributeError):
        return {"error": f"Invalid sub_function_id format: {sub_function_id}. Must be a valid UUID."}

    # 获取测试计划内容
    plan_bytes = None
    content_type = None
    file_extension = None

    if plan_path:
        # 从 web_planner 生成的文件读取
        try:
            # 使用智能路径解析
            plan_file = _resolve_workspace_path(plan_path)
            if not plan_file.exists():
                return {
                    "error": f"Test plan file not found: {plan_path}",
                    "hint": f"Resolved path: {plan_file}",
                    "tried_paths": [
                        f"Current: {Path(plan_path).resolve()}",
                        f"Workspace: {Path(settings.web_workspace_root).resolve() / plan_path}",
                        f"MCP: {os.environ.get('WEB_WORKSPACE_ROOT', 'Not set')}"
                    ]
                }
            plan_content = plan_file.read_text(encoding='utf-8')
            plan_bytes = plan_content.encode('utf-8')

            # 根据文件扩展名确定格式
            if plan_file.suffix in ['.md', '.markdown']:
                plan_format = "markdown"
                content_type = "text/markdown"
                file_extension = "md"
            elif plan_file.suffix == '.json':
                plan_format = "json"
                content_type = "application/json"
                file_extension = "json"
            else:
                # 默认使用 markdown
                content_type = "text/markdown"
                file_extension = "md"
        except Exception as e:
            return {"error": f"Failed to read test plan file: {str(e)}"}
    elif test_plan:
        # 从字典生成 JSON
        plan_json = json.dumps(test_plan, ensure_ascii=False, indent=2)
        plan_bytes = plan_json.encode('utf-8')
        content_type = "application/json"
        file_extension = "json"
        plan_format = "json"
    elif plan_content:
        # 直接使用提供的内容
        plan_bytes = plan_content.encode('utf-8')
        if plan_format == "json":
            content_type = "application/json"
            file_extension = "json"
        else:
            content_type = "text/markdown"
            file_extension = "md"
    else:
        return {"error": "Either plan_path, test_plan, or plan_content must be provided"}

    async with async_session_factory() as session:
        # 查询 sub_function
        sub_function_stmt = select(WebSubFunction).where(
            WebSubFunction.id == sub_function_uuid
        )
        sub_function_result = await session.execute(sub_function_stmt)
        sub_function = sub_function_result.scalar_one_or_none()

        if not sub_function:
            return {"error": f"Sub-function {sub_function_id} not found"}

        # 生成 MinIO 对象名称
        object_name = f"web-tests/{project_identifier}/sub-functions/{sub_function_id}/test-plan.{file_extension}"

        # 上传到 MinIO
        MinIOClient.upload_bytes(
            object_name=object_name,
            data=plan_bytes,
            content_type=content_type
        )

        # 检查是否已存在相同的附件
        existing_stmt = select(Attachment).where(
            Attachment.object_name == object_name
        )
        existing_result = await session.execute(existing_stmt)
        existing_attachment = existing_result.scalar_one_or_none()

        # 生成文件名和描述
        file_name = f"test-plan-{sub_function.display_name}.{file_extension}"
        format_desc = "Markdown" if plan_format == "markdown" else "JSON"
        description = f"Web 子功能 {sub_function.display_name} 的测试计划 ({format_desc})"
# fmt: off  MS80OmFIVnBZMlhsa0pYb2phTTZZMEZaY2c9PTo3NzQyM2M4Mw==

        if existing_attachment:
            # 更新现有附件
            existing_attachment.file_size = len(plan_bytes)
            existing_attachment.content_type = content_type
            existing_attachment.file_name = file_name
            existing_attachment.description = description
            existing_attachment.updated_at = datetime.now()
            attachment = existing_attachment
        else:
            # 创建新附件记录
            attachment = Attachment(
                entity_type=AttachmentEntityType.WEB_TEST_PLAN,
                entity_id=sub_function_uuid,
                project_id=sub_function.project_id,
                file_name=file_name,
                file_size=len(plan_bytes),
                content_type=content_type,
                object_name=object_name,
                description=description,
                created_by="web-agent"
            )
            session.add(attachment)

        await session.commit()
        await session.refresh(attachment)

        return {
            "success": True,
            "attachment_id": str(attachment.id),
            "file_path": object_name,
            "format": plan_format,
            "file_extension": file_extension,
            "message": f"测试计划已保存 ({format_desc})"
        }


def _validate_complete_test_cases(test_cases: object) -> dict | None:
    """Reject malformed full replacements before touching shared persistence."""
    if isinstance(test_cases, str) or not isinstance(test_cases, list):
        return {
            "success": False, "code": "invalid_test_cases_payload",
            "error": "test_cases 必须是完整的用例对象数组，不能传字符串、JSON 文本、单个对象或截断内容；本次未修改任何用例、附件或数据库记录",
            "hint": "请直接传 [{\"name\": \"用例名称\"}, ...]。需要从文件读取时先完整解析 JSON 再传数组，不要二次序列化。",
        }
    invalid_index = next(
        (index for index, case in enumerate(test_cases) if not isinstance(case, dict)), None,
    )
    if invalid_index is not None:
        return {
            "success": False, "code": "invalid_test_case_item",
            "error": f"test_cases[{invalid_index}] 不是用例对象；本次未修改任何内容。每项必须是字典，不能是字符串或数组",
        }
    try:
        json.dumps(test_cases, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError, OverflowError) as error:
        return {
            "success": False, "code": "unserializable_test_case",
            "error": f"用例含不支持 JSON 保存的内容（{type(error).__name__}）；本次未修改任何内容",
        }
    return None


@tool
async def save_web_test_cases(
    sub_function_id: str,
    test_cases: list[dict],
    project_identifier: str
) -> dict:
    """
    保存 Web 子功能的测试用例到 MinIO

    Args:
        sub_function_id: Web 子功能 ID
        test_cases: 测试用例列表，每个用例包含：
            - name: 用例名称
            - description: 用例描述
            - steps: 测试步骤
            - expected_result: 预期结果
            - priority: 优先级
            - page_elements: 涉及的页面元素
        project_identifier: 项目标识符

    Returns:
        dict: 包含 attachment_id 和 file_path 的字典
    """
    invalid = _validate_complete_test_cases(test_cases)
    if invalid is not None:
        return invalid
    # 验证 sub_function_id 是否为有效的 UUID
    try:
        sub_function_uuid = UUID(sub_function_id)
    except (ValueError, AttributeError):
        return {"error": f"Invalid sub_function_id format: {sub_function_id}. Must be a valid UUID."}

    async with async_session_factory() as session:
        # 查询 sub_function
        sub_function_stmt = select(WebSubFunction).where(
            WebSubFunction.id == sub_function_uuid
        )
        sub_function_result = await session.execute(sub_function_stmt)
        sub_function = sub_function_result.scalar_one_or_none()

        if not sub_function:
            return {"error": f"Sub-function {sub_function_id} not found"}

        # 序列化测试用例
        cases_json = json.dumps(test_cases, ensure_ascii=False, indent=2)
        cases_bytes = cases_json.encode('utf-8')

        # 生成 MinIO 对象名称
        object_name = f"web-tests/{project_identifier}/sub-functions/{sub_function_id}/test-cases.json"

        # 上传到 MinIO
        MinIOClient.upload_bytes(
            object_name=object_name,
            data=cases_bytes,
            content_type="application/json"
        )

        # 检查是否已存在相同的附件
        existing_stmt = select(Attachment).where(
            Attachment.object_name == object_name
        )
        existing_result = await session.execute(existing_stmt)
        existing_attachment = existing_result.scalar_one_or_none()

        previous_size = existing_attachment.file_size if existing_attachment else None

        if existing_attachment:
            # 更新现有附件
            existing_attachment.file_size = len(cases_bytes)
            existing_attachment.description = f"Web 子功能 {sub_function.display_name} 的测试用例（共 {len(test_cases)} 个）"
            existing_attachment.updated_at = datetime.now()
            attachment = existing_attachment
        else:
            # 创建新附件记录
            attachment = Attachment(
                entity_type=AttachmentEntityType.WEB_TEST_CASE,
                entity_id=sub_function_uuid,
                project_id=sub_function.project_id,
                file_name=f"test-cases-{sub_function.display_name}.json",
                file_size=len(cases_bytes),
                content_type="application/json",
                object_name=object_name,
                description=f"Web 子功能 {sub_function.display_name} 的测试用例（共 {len(test_cases)} 个）",
                created_by="web-agent"
            )
            session.add(attachment)

        # test-cases.json 是当前完整用例集的整体覆盖，不是追加写入。
        sub_function.total_test_cases = len(test_cases)
        sub_function.updated_at = datetime.now(timezone.utc)

        await session.commit()
        await session.refresh(attachment)

        result = {
            "success": True,
            "attachment_id": str(attachment.id),
            "file_path": object_name,
            "test_cases_count": len(test_cases),
            "message": f"已保存 {len(test_cases)} 个测试用例"
        }
        if previous_size and previous_size >= 2000 and len(cases_bytes) < previous_size * 0.7:
            result["warning"] = (
                f"⚠️ 本次写入 {len(cases_bytes)} 字节,仅为已存在版本的 "
                f"{round(len(cases_bytes) / previous_size * 100)}%(原 {previous_size} 字节)。"
                "本工具是整体覆盖写入:疑似上下文被截断导致用例丢失。若非有意删改,先 "
                f"get_artifact_content(attachment_id='{attachment.id}') 取回当前完整版本,"
                "在原有用例基础上增量合并后再整体保存。"
            )
        return result


@tool
async def save_web_test_script(
    sub_function_id: str,
    script_path: Optional[str] = None,
    script_content: Optional[str] = None,
    script_language: str = "python",
    script_format: str = "playwright",
    project_identifier: str = "",
    expected_version: Optional[str] = None,
) -> dict:
    """
    保存 Web 子功能的测试脚本

    ⚠️ 若目的是「执行/继续已生成的套件」,不要调用本工具:先 find_web_test 拿
    web_test_id,再 run_webtest_suite。版本冲突后按用途处理：
    局部修复须读取最新版本，在最新稿上合并必要修改；整套重建须重新读取
    并留存最新稿，确认完整新稿满足重建范围后，用新的 content_version 保存。
    重复保存用于「局部修复后沉淀新版本」或「用户明确要求重新探索并整套
    重建后整份替换当前版本」；后者先留存旧稿，再更新完整用例集与完整脚本。
    修改已有脚本必须携带 expected_version；不能用省略或伪造版本绕开保护。

    - python(默认):python+playwright+pytest+allure 四件套,额外落盘为
      workspace/webtest 套件并登记/更新 WebTest 用例库记录,返回 web_test_id
    - typescript(存量):只写 MinIO 成果物,不登记用例库

    支持两种方式提供脚本内容：
    1. 通过 script_path 指定由 web_generator 生成的脚本文件路径
    2. 通过 script_content 直接提供脚本内容

    Args:
        sub_function_id: Web 子功能 ID
        script_path: 脚本文件路径（由 web_generator 生成）
        script_content: 脚本内容（代码），可选
        script_language: 脚本语言（如: python, typescript, javascript）
        script_format: 脚本格式（如: playwright, cypress, selenium）
        project_identifier: 项目标识符
        expected_version: 修改已有脚本时必填，为 get_artifact_content 返回的 content_version；不一致时拒绝覆盖
            用户明确要求重新探索并整套重建时也是整份替换：先留存旧稿，再按此版本保存完整新稿

    Returns:
        dict: 包含 attachment_id、file_path 和 content_version 的字典
    """
    # 验证 sub_function_id 是否为有效的 UUID
    try:
        sub_function_uuid = UUID(sub_function_id)
    except (ValueError, AttributeError):
        return {"error": f"Invalid sub_function_id format: {sub_function_id}. Must be a valid UUID."}

    # 2026-11-11 实案:漏传时 object_name 变成 web-tests//sub-functions...(双斜杠),
    # 报的是底层对象存储的 "Object name" 错,模型看不懂原因。入口直接拦。
    if not project_identifier.strip():
        return {"error": "project_identifier 是必填参数(项目标识符,如 PR-1),系统提示词的「运行时上下文」里已注入当前值,取那个值重试即可。"}

    # 获取脚本内容
    if script_path:
        # 从 web_generator 生成的文件读取
        try:
            # 使用智能路径解析
            script_file = _resolve_workspace_path(script_path)
            if not script_file.exists():
                return {
                    "error": f"Script file not found: {script_path}",
                    "hint": f"Resolved path: {script_file}",
                    "tried_paths": [
                        f"Current: {Path(script_path).resolve()}",
                        f"Workspace: {Path(settings.web_workspace_root).resolve() / script_path}",
                        f"MCP: {os.environ.get('WEB_WORKSPACE_ROOT', 'Not set')}"
                    ]
                }
            script_content = script_file.read_text(encoding='utf-8')
        except Exception as e:
            return {"error": f"Failed to read script file: {str(e)}"}
    elif not script_content:
        return {"error": "Either script_path or script_content must be provided"}

    async with async_session_factory() as session:
        # 查询 sub_function
        sub_function_stmt = select(WebSubFunction).where(
            WebSubFunction.id == sub_function_uuid
        )
        sub_function_result = await session.execute(sub_function_stmt)
        sub_function = sub_function_result.scalar_one_or_none()

        if not sub_function:
            return {"error": f"Sub-function {sub_function_id} not found"}

        # 确定文件扩展名
        extension = {
            "typescript": "ts",
            "javascript": "js",
            "python": "py",
            "java": "java",
        }.get(script_language, "txt")
# pragma: no cover  Mi80OmFIVnBZMlhsa0pYb2phTTZZMEZaY2c9PTo3NzQyM2M4Mw==

        # 生成 MinIO 对象名称
        object_name = f"web-tests/{project_identifier}/sub-functions/{sub_function_id}/test-script.{extension}"

        script_bytes = script_content.encode('utf-8')
        async with _script_save_lock(object_name):
            existing_stmt = select(Attachment).where(
                Attachment.object_name == object_name
            )
            existing_result = await session.execute(existing_stmt)
            existing_attachment = existing_result.scalar_one_or_none()

            if existing_attachment and expected_version is None:
                await session.rollback()
                return {
                    "success": False,
                    "error": "修改已有脚本必须携带 expected_version；本次未覆盖任何内容",
                    "code": "script_version_required",
                    "hint": "先用 get_artifact_content 读取最新脚本和 content_version，在最新版本上修改后携带 expected_version 保存",
                }
            if expected_version is not None:
                try:
                    previous_bytes = (
                        await asyncio.to_thread(MinIOClient.download_file, object_name)
                        if existing_attachment else b""
                    )
                except Exception as exc:
                    await session.rollback()
                    return {"error": f"保存前无法核对当前脚本版本：{exc}", "code": "script_version_unavailable"}
                if _content_version(previous_bytes) != expected_version:
                    await session.rollback()
                    return _script_conflict(_content_version(previous_bytes))

            previous_size = existing_attachment.file_size if existing_attachment else None
            await asyncio.to_thread(
                MinIOClient.upload_bytes,
                object_name=object_name,
                data=script_bytes,
                content_type="text/plain",
            )

# type: ignore  My80OmFIVnBZMlhsa0pYb2phTTZZMEZaY2c9PTo3NzQyM2M4Mw==

            # 记录旧版本大小便于提示退化；版本一致性以实际内容哈希为准。
            if existing_attachment:
                existing_attachment.file_size = len(script_bytes)
                existing_attachment.description = f"Web 子功能 {sub_function.display_name} 的测试脚本 ({script_format} - {script_language})"
                existing_attachment.updated_at = datetime.now()
                attachment = existing_attachment
            else:
                attachment = Attachment(
                    entity_type=AttachmentEntityType.WEB_TEST_SCRIPT,
                    entity_id=sub_function_uuid,
                    project_id=sub_function.project_id,
                    file_name=f"test-script.{extension}",
                    file_size=len(script_bytes),
                    content_type="text/plain",
                    object_name=object_name,
                    description=f"Web 子功能 {sub_function.display_name} 的测试脚本 ({script_format} - {script_language})",
                    created_by="web-agent"
                )
                session.add(attachment)

            suite_info = {}
            if script_language == "python":
                suite_info = await _register_web_suite(session, sub_function, script_content)
                if "error" in suite_info:
                    raise RuntimeError(suite_info["error"])
            else:
                await session.commit()
            await session.refresh(attachment)

            result = {
                "success": True,
                "attachment_id": str(attachment.id),
                "file_path": object_name,
                "content_version": _content_version(script_bytes),
                "language": script_language,
                "format": script_format,
                "message": "测试脚本已保存"
            }

            if previous_size and previous_size >= 2000 and len(script_bytes) < previous_size * 0.7:
                result["warning"] = (
                    f"⚠️ 本次写入 {len(script_bytes)} 字节,仅为已存在版本的 "
                    f"{round(len(script_bytes) / previous_size * 100)}%(原 {previous_size} 字节)。"
                    "疑似上下文被截断后凭印象重生成导致内容退化:若非有意大幅删改,先 "
                    f"get_artifact_content(attachment_id='{attachment.id}') 取回当前完整版本,"
                    "在完整版本上增量补充缺失用例后再整体保存,不要分段重写。"
                )

            result.update(suite_info)
            if script_language == "python":
                result["message"] += ",已沉淀 workspace/webtest 套件并登记用例库"

            return result


async def _register_web_suite(
    session: AsyncSession, sub_function: WebSubFunction, script_content: str
) -> dict:
    """python 四件套脚本:落盘 workspace/webtest 套件 + upsert WebTest 用例库记录。"""
    from deeptutor.testlab_backend.models.project import Project
    from deeptutor.testlab_backend.models.web_function import WebFunction
    from deeptutor.testlab_backend.services.webtest_workspace import save_suite_script

    project = await session.get(Project, sub_function.project_id)
    if not project:
        return {"error": f"项目不存在: {sub_function.project_id}"}

    existing = (
        await session.execute(
            select(WebTest).where(
                WebTest.project_id == sub_function.project_id,
                WebTest.sub_function_id == sub_function.id,
                WebTest.script_language == "python",
            )
        )
    ).scalars().first()

    wt_identifier = (
        existing.identifier
        if existing
        else f"WT-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{uuid4().hex[:4].upper()}"
    )
    _, rel_path = save_suite_script(
        project.identifier, wt_identifier, sub_function.display_name, script_content
    )

    base_url = None
    if sub_function.function_id:
        func = await session.get(WebFunction, sub_function.function_id)
        base_url = func.base_url if func else None

    if existing:
        existing.name = f"{sub_function.display_name} 自动化测试"
        existing.script_path = rel_path
        # 运行配置已校准的套件地址是执行真源；重存脚本不能被旧功能地址覆盖。
        # 需要换环境时显式更新 WebTest，而不是借保存脚本隐式改地址。
        existing.base_url = existing.base_url or base_url
        web_test = existing
    else:
        web_test = WebTest(
            project_id=sub_function.project_id,
            folder_id=sub_function.folder_id,
            function_id=sub_function.function_id,
            sub_function_id=sub_function.id,
            identifier=wt_identifier,
            name=f"{sub_function.display_name} 自动化测试",
            base_url=base_url,
            script_path=rel_path,
            script_format="playwright",
            script_language="python",
            generated_by_agent="web_agent",
        )
        session.add(web_test)

    await session.commit()
    await session.refresh(web_test)
    return {
        "web_test_id": str(web_test.id),
        "identifier": web_test.identifier,
        "suite_path": rel_path,
    }


@tool
async def get_web_sub_function_artifacts(
    sub_function_id: str,
    artifact_type: Optional[str] = None
) -> dict:
    """
    获取 Web 子功能的测试成果物列表

    Args:
        sub_function_id: Web 子功能 ID
        artifact_type: 成果物类型过滤（可选）:
            - WEB_TEST_PLAN: 测试计划
            - WEB_TEST_CASE: 测试用例
            - WEB_TEST_SCRIPT: 测试脚本
            - WEB_TEST_REPORT: 测试报告

    Returns:
        dict: 成果物列表，包含类型、文件名、描述、创建时间等信息
    """
    # 验证 sub_function_id 是否为有效的 UUID
    try:
        sub_function_uuid = UUID(sub_function_id)
    except (ValueError, AttributeError) as e:
        return {"error": f"Invalid sub_function_id format: {sub_function_id}. Must be a valid UUID."}

    async with async_session_factory() as session:
        # 构建查询
        stmt = select(Attachment).where(
            Attachment.entity_id == sub_function_uuid
        )

        # 按类型过滤
        if artifact_type:
            try:
                entity_type = AttachmentEntityType[artifact_type]
                stmt = stmt.where(Attachment.entity_type == entity_type)
            except KeyError:
                return {"error": f"Invalid artifact_type: {artifact_type}"}

        # 执行查询
        result = await session.execute(stmt)
        attachments = result.scalars().all()

        # 格式化返回
        artifacts = []
        for attachment in attachments:
            artifacts.append({
                "id": str(attachment.id),
                "type": attachment.entity_type.value,
                "file_name": attachment.file_name,
                "description": attachment.description,
                "file_size": attachment.file_size,
                "content_type": attachment.content_type,
                "object_name": attachment.object_name,
                "created_at": attachment.created_at.isoformat() if attachment.created_at else None,
            })

        return {
            "success": True,
            "sub_function_id": sub_function_id,
            "artifacts": artifacts,
            "total": len(artifacts)
        }


@tool
async def save_web_test_report(
    test_run_id: str,
    report_path: Optional[str] = None,
    report_content: Optional[str] = None,
    screenshots: Optional[list[str]] = None,
    project_identifier: str = ""
) -> dict:
    """
    保存 Web 测试执行报告到 MinIO

    Args:
        test_run_id: 测试运行 ID
        report_path: 报告文件路径（可选）
        report_content: 报告内容（UTF-8 HTML，不接受 JUnit XML 或 JSON），可选
        screenshots: 截图文件路径列表，可选
        project_identifier: 项目标识符

    Returns:
        dict: 包含 attachment_id 和 file_path 的字典
    """
    # Reject input races before touching the persistent run. The caller must
    # not pay an unnecessary DB lookup or write on an invalid report request.
    if report_path and report_content:
        return {"success": False, "code": "report_input_conflict",
                "error": "report_path 与 report_content 只能提供一项，本次未上传或修改运行记录"}
    if (report_path or report_content) and not project_identifier:
        return {"success": False, "code": "report_project_mismatch",
                "error": "保存报告必须显式提供运行所属的项目标识，本次未上传或修改运行记录"}
    # 验证 test_run_id 是否为有效的 UUID
    try:
        run_uuid = UUID(test_run_id)
    except (ValueError, AttributeError):
        return {"error": f"Invalid test_run_id format: {test_run_id}. Must be a valid UUID."}

    async with async_session_factory() as session:
        # 查询 test run
        run_stmt = select(WebTestRun).where(
            WebTestRun.id == run_uuid
        )
        run_result = await session.execute(run_stmt)
        test_run = run_result.scalar_one_or_none()

        if not test_run:
            return {"error": f"Test run {test_run_id} not found"}

        report_object_name = None
        screenshot_dir = None
        attachment_id = None

        # 保存报告
        if report_path or report_content:
            if report_path:
                try:
                    report_file = _resolve_workspace_path(report_path)
                    if not report_file.is_file():
                        return {"error": f"Report file not found: {report_path}"}
                    report_bytes = _html_report_bytes(report_file.read_bytes())
                except Exception as e:
                    return {"success": False, "error": f"Failed to read report file: {str(e)}"}
            else:
                report_bytes = _html_report_bytes(report_content.encode('utf-8'))
            if report_bytes is None:
                return _invalid_html_report()

            # 归档仅属于该运行的报告；数据库中的 report_path 始终是正式执行器
            # 写入的本地 Allure 相对路径，不能改成 MinIO 对象名。
            from deeptutor.testlab_backend.models.project import Project
            project = await session.get(Project, test_run.project_id)
            if project is None or (project_identifier and project.identifier != project_identifier):
                return {"success": False, "code": "report_project_mismatch",
                        "error": "报告项目与运行所属项目不符，本次未上传或修改运行记录"}
            # Keep true Allure HTML distinct from legacy report.html objects,
            # some of which contain XML even though their old MIME says HTML.
            report_object_name = f"web-tests/{project.identifier}/runs/{test_run_id}/report-allure.html"
            try:
                await asyncio.to_thread(
                    MinIOClient.upload_bytes,
                    object_name=report_object_name,
                    data=report_bytes,
                    content_type="text/html; charset=utf-8",
                )
            except Exception as error:
                await session.rollback()
                return {"success": False, "code": "report_storage_failed",
                        "error": f"HTML 报告归档失败：{error}；本次未修改运行报告指针"}

            existing_stmt = select(Attachment).where(
                Attachment.entity_type == AttachmentEntityType.WEB_TEST_REPORT,
                Attachment.entity_id == run_uuid,
                Attachment.object_name == report_object_name,
            )
            attachment = (await session.execute(existing_stmt)).scalar_one_or_none()
            if attachment is None:
                attachment = Attachment(
                    entity_type=AttachmentEntityType.WEB_TEST_REPORT,
                    entity_id=run_uuid,
                    project_id=test_run.project_id,
                    file_name=f"test-report-{test_run.identifier}.html",
                    object_name=report_object_name,
                    created_by="web-agent",
                )
                session.add(attachment)
            attachment.file_size = len(report_bytes)
            attachment.content_type = "text/html; charset=utf-8"
            attachment.description = f"Web 测试运行 {test_run.identifier} 的 HTML 报告"
            attachment.updated_at = datetime.now(timezone.utc)
            await session.flush()
            attachment_id = str(attachment.id)

        # 保存截图
        if screenshots:
            screenshot_dir = f"web-tests/{project_identifier}/runs/{test_run_id}/screenshots"
            for idx, screenshot_path in enumerate(screenshots):
                try:
                    screenshot_file = _resolve_workspace_path(screenshot_path)
                    if not screenshot_file.exists():
                        continue

                    screenshot_bytes = screenshot_file.read_bytes()
                    screenshot_name = f"screenshot-{idx + 1}{screenshot_file.suffix}"
                    screenshot_object_name = f"{screenshot_dir}/{screenshot_name}"

                    MinIOClient.upload_bytes(
                        object_name=screenshot_object_name,
                        data=screenshot_bytes,
                        content_type="image/png"
                    )
                except Exception as e:
                    # 记录错误但继续处理其他截图
                    print(f"Warning: Failed to save screenshot {screenshot_path}: {e}")

        # 本地 Allure 路径是报告接口的权威指针；附件归档不得覆盖。
        if screenshot_dir:
            test_run.screenshots_path = screenshot_dir
        test_run.updated_at = datetime.now(timezone.utc)

        await session.commit()

        return {
            "success": True,
            "attachment_id": attachment_id,
            "report_path": report_object_name,
            "screenshots_path": screenshot_dir,
            "message": "测试报告已保存"
        }


@tool
async def get_artifact_content(
    attachment_id: str
) -> dict:
    """
    获取附件内容

    Args:
        attachment_id: 附件 ID

    Returns:
        dict: 包含文件内容和元数据的字典
    """
    async with async_session_factory() as session:
        # 查询附件
        stmt = select(Attachment).where(
            Attachment.id == UUID(attachment_id)
        )
        result = await session.execute(stmt)
        attachment = result.scalar_one_or_none()

        if not attachment:
            return {"error": f"Attachment {attachment_id} not found"}

        # 从 MinIO 下载文件
        try:
            content_bytes = await asyncio.to_thread(
                MinIOClient.download_file, attachment.object_name
            )
            content = content_bytes.decode('utf-8')

            return {
                "success": True,
                "attachment_id": str(attachment.id),
                "type": attachment.entity_type.value,
                "file_name": attachment.file_name,
                "content": content,
                "content_type": attachment.content_type,
                "content_version": _content_version(content_bytes),
                "version_algorithm": "sha256",
                "created_at": attachment.created_at.isoformat() if attachment.created_at else None,
            }
        except Exception as e:
            return {"error": f"Failed to download file: {str(e)}"}
