"""
API 端点管理路由

提供 OpenAPI 文档解析、端点查询、文件夹结构管理等功能
"""
"""
版权所有 (c) 2023-2026 北京慧测信息技术有限公司(但问智能) 保留所有权利。

本代码版权归北京慧测信息技术有限公司(但问智能)所有，仅用于学习交流目的，未经公司商业授权，
不得用于任何商业用途，包括但不限于商业环境部署、售卖或以任何形式进行商业获利。违者必究。

授权商业应用请联系微信：huice666
"""


import asyncio
import json
import logging
import re
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse
from uuid import UUID

import httpx
import yaml
# noqa  MC80OmFIVnBZMlhsa0pYb2phTTZSSGRIVmc9PToxYTRkZWQzZg==

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from deeptutor.testlab_backend.api.deps import CurrentUserIdDep, DbSessionDep
from deeptutor.testlab_backend.models.api_endpoint import APIEndpoint
from deeptutor.testlab_backend.models.folder import Folder
from deeptutor.testlab_backend.models.folder_type import FolderType
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.api_test import APITest, APITestRun
from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.security.permissions import can_edit_project, can_view_project
from deeptutor.testlab_backend.schemas.api_endpoint import (
    ContractApproval,
    APIEndpointResponse,
    APIEndpointCreate,
    APIEndpointUpdate,
    OpenAPIParseResult,
    OpenAPIUploadRequest
)
from deeptutor.testlab_backend.services.openapi_parser import OpenAPIParser
from deeptutor.testlab_backend.services.contract_service import ContractGateError, ContractService

logger = logging.getLogger(__name__)

router = APIRouter()


async def fetch_openapi_from_url(url: str) -> dict[str, Any]:
    """
    从远程 URL 获取 OpenAPI 文档。

    支持 JSON/YAML；如果误填 Swagger UI HTML 页面，会尝试自动发现真实文档地址。
    """

    def _parse_openapi_text(text: str) -> dict[str, Any] | None:
        try:
            result = json.loads(text)
            return result if isinstance(result, dict) else None
        except json.JSONDecodeError:
            pass

        try:
            result = yaml.safe_load(text)
            return result if isinstance(result, dict) else None
        except yaml.YAMLError:
            return None

    def _normalize_url(candidate: str, base_url: str) -> str:
        return candidate if urlparse(candidate).scheme else urljoin(base_url, candidate)

    def _discover_openapi_urls(html: str, page_url: str) -> list[str]:
        patterns = [
            r'url\s*:\s*["\']([^"\']+)["\']',
            r'configUrl\s*:\s*["\']([^"\']+)["\']',
            r'"url"\s*:\s*["\']([^"\']+)["\']',
            r'"configUrl"\s*:\s*["\']([^"\']+)["\']',
            r'href\s*=\s*["\']([^"\']+(?:openapi|swagger|api-docs|apispec)[^"\']*)["\']',
            r'src\s*=\s*["\']([^"\']+(?:openapi|swagger|api-docs|apispec)[^"\']*)["\']',
        ]
        discovered = []
        for pattern in patterns:
            for match in re.findall(pattern, html, flags=re.IGNORECASE):
                if match.startswith(("http://", "https://", "/", "./", "../")):
                    discovered.append(_normalize_url(match, page_url))

        parsed_url = urlparse(page_url)
        base_root = urlunparse((parsed_url.scheme, parsed_url.netloc, "", "", "", ""))
        discovered.extend([
            urljoin(base_root, "/openapi.json"),
            urljoin(base_root, "/swagger.json"),
            urljoin(base_root, "/v3/api-docs"),
            urljoin(base_root, "/apispec_1.json"),
            urljoin(base_root, "/api/swagger.json"),
        ])
        return list(dict.fromkeys(discovered))

    async def _fetch_and_parse(client: httpx.AsyncClient, candidate_url: str) -> dict[str, Any] | None:
        response = await client.get(candidate_url)
        response.raise_for_status()
        parsed = _parse_openapi_text(response.text)
        if parsed and "paths" in parsed:
            return parsed
        return None

    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            response = await client.get(url)
            response.raise_for_status()

            content_type = response.headers.get("content-type", "").lower()
            response_text = response.text

            parsed = _parse_openapi_text(response_text)
            if parsed and "paths" in parsed:
                return parsed

            if "text/html" in content_type.lower() or response_text.lstrip().lower().startswith("<!doctype html") or "<html" in response_text[:500].lower():
                tried_urls = []
                for candidate_url in _discover_openapi_urls(response_text, str(response.url)):
                    tried_urls.append(candidate_url)
                    try:
                        parsed_candidate = await _fetch_and_parse(client, candidate_url)
                        if parsed_candidate:
                            return parsed_candidate
                    except Exception:
                        continue

                preview = response_text[:200].replace("\n", "\\n")
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        "URL 返回的是 Swagger UI/HTML 页面，不是 OpenAPI 文档。"
                        f"响应预览: {preview}... "
                        f"已自动尝试候选文档地址: {tried_urls or '无'}。"
                        "请直接填写真实 OpenAPI 地址，例如 /openapi.json、/swagger.json 或 /v3/api-docs。"
                    )
                )

            preview = response_text[:200].replace("\n", "\\n")
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"URL 返回的内容不是有效 OpenAPI JSON/YAML 对象（Content-Type: {content_type or '未知'}）。"
                    f"响应预览: {preview}..."
                )
            )

    except httpx.HTTPStatusError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"无法从 URL 获取文档（HTTP {e.response.status_code} {e.response.reason_phrase}），请检查 URL 是否正确且可公开访问"
        )
    except httpx.ConnectError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"无法连接到 {url}，请检查网络或 URL 是否正确"
        )
    except httpx.TimeoutException:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"请求 {url} 超时（30秒），请检查服务器是否可达"
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"获取远程文档失败: {str(e)}"
        )


@router.post("/upload-openapi", response_model=OpenAPIParseResult)
async def upload_openapi_schema(
    request: OpenAPIUploadRequest,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep
):
    """
    上传并解析 OpenAPI Schema 文件

    支持两种方式：
    1. 上传 JSON 文件内容
    2. 提供 OpenAPI 文档的 URL（自动获取）

    自动解析并创建对应的文件夹结构：
    - 按标签分组创建父文件夹（如 "Activities"）
    - 为每个端点创建子文件夹（如 "GET /api/v1/Activities"）
    - 提取完整的接口信息存储到数据库
    """
    project = await _resolve_project_or_404(db, request.project_identifier, current_user_id)

    # 2. 转换 parent_folder_id
    parent_id = request.parent_folder_id if request.parent_folder_id else None

    # 3. 获取 OpenAPI 内容
    openapi_spec = request.file_content

    # 如果提供的是 URL，则从远程获取
    if isinstance(openapi_spec, dict) and "url" in openapi_spec:
        url = openapi_spec["url"]
        try:
            openapi_spec = await fetch_openapi_from_url(url)
        except HTTPException:
            raise

    # 4. 验证是否为有效的 OpenAPI 文档
    if not isinstance(openapi_spec, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="文件内容必须是有效的 JSON 对象"
        )

    # 检查必需字段
    if "paths" not in openapi_spec:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="OpenAPI 文档必须包含 'paths' 字段"
        )

    # 5. 保存完整规格和已确认基线，先通过破坏性变更门禁再导入。
    from deeptutor.testlab_backend.services.contract_service import ContractGateError, ContractService
    try:
        spec_version, contract_check = await ContractService(db).prepare(
            project.id, current_user_id, openapi_spec,
            source=request.source, conversion_confirmed=request.conversion_confirmed,
            approvals=[approval.model_dump() for approval in request.approvals],
        )
    except ContractGateError as exc:
        await db.commit()  # 保留阻断审查原文，但不导入任何接口。
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.report) from exc

    parser = OpenAPIParser(db)
    try:
        result = await parser.parse_and_create_structure(
            project_id=project.id,
            parent_folder_id=parent_id,
            schema_file_id=None,  # 完整规格由 api_spec_versions 保存，不借用附件外键。
            openapi_spec=openapi_spec,
            user_id=current_user_id
        )
        await db.commit()

        return OpenAPIParseResult(**result, spec_version_id=spec_version.id, contract_check=contract_check)

    except Exception as e:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"解析 OpenAPI 文件失败: {str(e)}"
        )


_DOC_EXTS = (".json", ".yaml", ".yml", ".docx", ".pdf", ".txt", ".md")

# 接口文档转换链路的文本上限:整份长文档(5~10 万字)交给大模型一次转 OpenAPI,
# 比截断丢失章节更划算;上游代理超时已放宽到 10 分钟
_DOC_CONVERT_MAX_TEXT_CHARS = 120_000


async def _resolve_openapi_spec(filename: str, raw: bytes, *, for_import: bool = False) -> dict[str, Any]:
    """按扩展名把上传文件转成 OpenAPI spec:json/yaml 直解,docx/pdf/txt/md 走 LLM 转换。"""
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if not raw:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="文件内容为空")

    if ext in (".json", ".yaml", ".yml"):
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="文件不是有效的 UTF-8 文本",
            )
        try:
            openapi_spec = json.loads(text)
        except json.JSONDecodeError:
            try:
                openapi_spec = yaml.safe_load(text)
            except yaml.YAMLError as e:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"文件不是有效的 JSON/YAML: {e}",
                )
    elif ext in (".docx", ".pdf", ".txt", ".md"):
        from deeptutor.testlab_backend.services.api_doc_converter import (
            DocumentConversionError,
            DocumentModelTimeoutError,
            convert_doc_text_to_openapi,
        )
        from deeptutor.testlab_backend.utils.exceptions import BadRequestException
        from deeptutor.testlab_backend.utils.file_parser import (
            DocumentVisionTimeoutError,
            extract_text_from_upload,
        )

        # Correlate preview failures without retaining the document, its path,
        # extracted text or model output. Extension and byte count are sufficient
        # to distinguish an extraction problem from a conversion problem.
        logger.info("接口文档解析开始: ext=%s bytes=%d", ext or "(none)", len(raw))
        try:
            extracted = await extract_text_from_upload(
                filename, raw,
                pdf_mode="vision" if ext == ".pdf" else "text",
                max_text_chars=_DOC_CONVERT_MAX_TEXT_CHARS,
            )
        except DocumentVisionTimeoutError as e:
            logger.error(
                "接口文档 PDF 视觉识别超时: ext=%s bytes=%d error_type=%s",
                ext, len(raw), type(e).__name__,
            )
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail=str(e),
            ) from e
        except BadRequestException as e:
            logger.warning(
                "接口文档文本抽取失败: ext=%s bytes=%d error_type=%s",
                ext, len(raw), type(e).__name__,
            )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=getattr(e, "message", str(e)),
            )
        except Exception as e:
            logger.error(
                "接口文档文本抽取异常: ext=%s bytes=%d error_type=%s",
                ext, len(raw), type(e).__name__,
            )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="文档文本读取失败，请检查文件格式、内容是否完整，或转换为可复制的文本后重试",
            ) from e
        logger.info(
            "接口文档文本抽取完成: ext=%s bytes=%d text_chars=%d truncated=%s",
            ext, len(raw), len(extracted.get("text", "")), bool(extracted.get("truncated")),
        )
        if extracted.get("truncated"):
            logger.warning("接口文档超长已截断后参与转换: text_chars=%d", len(extracted.get("text", "")))
        try:
            openapi_spec = await convert_doc_text_to_openapi(extracted["text"], filename)
        except DocumentModelTimeoutError as e:
            logger.error(
                "接口文档 AI 转换超时: ext=%s bytes=%d error_type=%s",
                ext, len(raw), type(e).__name__,
            )
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail=str(e),
            ) from e
        except DocumentConversionError as e:
            logger.error(
                "接口文档 AI 转换失败: ext=%s bytes=%d error_type=%s",
                ext, len(raw), type(e).__name__,
            )
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=str(e),
            )
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"不支持的文件类型 {ext or '(无扩展名)'},支持 json/yaml/docx/pdf/txt/md",
        )

    if not isinstance(openapi_spec, dict) or "paths" not in openapi_spec:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="文档内容不是有效的 OpenAPI 对象(缺少 paths 字段)",
        )
    if for_import:
        from deeptutor.testlab_backend.services.api_doc_refinement import required_path_parameters_missing

        missing = required_path_parameters_missing(openapi_spec)
        if missing:
            logger.warning("文档导入阻断: missing_required_path_parameters=%d", len(missing))
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"仍有 {len(missing)} 个必填 path 参数未补齐，请按预览提示完善后重试",
            )
    return openapi_spec


async def _resolve_project_or_404(
    db: AsyncSession, project_identifier: str, user_id: UUID, *, require_edit: bool = True,
) -> Project:
    project = (
        await db.execute(select(Project).where(Project.identifier == project_identifier))
    ).scalar_one_or_none()
    user = await db.get(User, user_id)
    allowed = bool(project and user and await (
        can_edit_project(db, user, project.id) if require_edit else can_view_project(db, user, project.id)
    ))
    if not project or not allowed:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="项目不存在或当前用户无权访问")
    return project


@router.post("/preview-api-doc-file")
async def preview_api_doc_file(
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
    project_identifier: str = Form(...),
    file: UploadFile = File(...),
):
    """
    预览接口文档转换结果(不落库)

    返回转换出的 OpenAPI spec 与逐接口完整度报告,供前端人工复核后再确认导入。
    """
    await _resolve_project_or_404(db, project_identifier, current_user_id, require_edit=True)
    filename = file.filename or ""
    openapi_spec = await _resolve_openapi_spec(filename, await file.read())

    from deeptutor.testlab_backend.services.api_doc_converter import analyze_openapi_coverage

    return {
        "filename": filename,
        "spec": openapi_spec,
        "quality": analyze_openapi_coverage(openapi_spec),
    }


def parse_multipart_approvals(approvals: list[str], approvals_json: str | None) -> list[dict[str, Any]]:
    """Accept one JSON array per field or repeated JSON objects from form clients."""
    try:
        from pydantic import TypeAdapter

        parsed = []
        for item in [*approvals, *([approvals_json] if approvals_json is not None else [])]:
            value = json.loads(item)
            if isinstance(value, dict):
                parsed.append(value)
            elif isinstance(value, list):
                if not all(isinstance(entry, dict) for entry in value):
                    raise ValueError("approvals 数组只能包含对象")
                parsed.extend(value)
            else:
                raise ValueError("approvals 必须是 JSON 对象或对象数组")
        return [TypeAdapter(ContractApproval).validate_python(item).model_dump() for item in parsed]
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"status": "blocked", "error": f"审批表单无效：{exc}"},
        ) from exc


@router.post("/upload-api-doc-file", response_model=OpenAPIParseResult)
async def upload_api_doc_file(
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
    project_identifier: str = Form(...),
    parent_folder_id: str | None = Form(None),
    file: UploadFile = File(...),
    conversion_confirmed: bool = Form(False),
    approvals: list[str] = Form(default=[]),
    approvals_json: str | None = Form(None),  # legacy field for older/multi-item clients
):
    """
    上传接口文档文件(multipart)并解析入库

    - .json/.yaml/.yml:按 OpenAPI/Swagger 直接解析
    - .docx/.pdf/.txt/.md:抽取文本后经 LLM 转换为 OpenAPI 3.0 再解析

    与 /upload-openapi 共用增量解析器,按 (method, path) 做新增/变更/移除标记。
    """
    project = await _resolve_project_or_404(db, project_identifier, current_user_id)
    filename = file.filename or ""
    openapi_spec = await _resolve_openapi_spec(filename, await file.read(), for_import=True)
    source = "llm" if filename.lower().endswith((".docx", ".pdf", ".txt", ".md")) else "openapi"
    try:
        # Keep typed validation outside the business transaction: malformed client
        # input must not persist a diagnostic OpenAPI revision or commit a session.
        parsed_approvals = parse_multipart_approvals(approvals, approvals_json)
        spec_version, contract_check = await ContractService(db).prepare(
            project.id, current_user_id, openapi_spec,
            source=source, conversion_confirmed=conversion_confirmed,
            approvals=parsed_approvals,
        )
    except (ContractGateError, ValueError, TypeError, json.JSONDecodeError) as exc:
        await db.commit()
        report = exc.report if isinstance(exc, ContractGateError) else {"status": "error", "error": str(exc)}
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=report) from exc

    parser = OpenAPIParser(db)
    try:
        result = await parser.parse_and_create_structure(
            project_id=project.id,
            parent_folder_id=UUID(parent_folder_id) if parent_folder_id else None,
            schema_file_id=None,
            openapi_spec=openapi_spec,
            user_id=current_user_id,
        )
        await db.commit()
        return OpenAPIParseResult(**result, spec_version_id=spec_version.id, contract_check=contract_check)
    except Exception as e:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"解析接口文档失败: {str(e)}",
        )


@router.get("/projects/{project_identifier}/api-endpoints", response_model=list[APIEndpointResponse])
async def list_api_endpoints(
    project_identifier: str,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
    folder_id: UUID | None = None,
    tag_group: str | None = None,
    change_status: str | None = None
):
    """
    查询项目的 API 端点列表

    支持按文件夹、标签分组或变更状态过滤
    """
    # 查询项目
    project_stmt = select(Project).where(
        Project.identifier == project_identifier
    )
    project_result = await db.execute(project_stmt)
    project = project_result.scalar_one_or_none()
# pylint: disable  MS80OmFIVnBZMlhsa0pYb2phTTZSSGRIVmc9PToxYTRkZWQzZg==

    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"项目 {project_identifier} 不存在"
        )

    # 构建查询
    endpoint_stmt = select(APIEndpoint).where(
        APIEndpoint.project_id == project.id
    )

    if folder_id:
        endpoint_stmt = endpoint_stmt.where(APIEndpoint.folder_id == folder_id)

    if tag_group:
        endpoint_stmt = endpoint_stmt.where(APIEndpoint.tag_group == tag_group)

    if change_status:
        endpoint_stmt = endpoint_stmt.where(APIEndpoint.change_status == change_status)

    endpoint_stmt = endpoint_stmt.order_by(
        APIEndpoint.tag_group,
        APIEndpoint.sort_order,
        APIEndpoint.path
    )

    # 执行查询
    endpoint_result = await db.execute(endpoint_stmt)
    endpoints = endpoint_result.scalars().all()

    return endpoints


@router.get("/api-endpoints/{endpoint_id}", response_model=APIEndpointResponse)
async def get_api_endpoint(
    endpoint_id: UUID,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep
):
    """获取 API 端点的详细信息"""
    endpoint_stmt = select(APIEndpoint).where(APIEndpoint.id == endpoint_id)
    endpoint_result = await db.execute(endpoint_stmt)
    endpoint = endpoint_result.scalar_one_or_none()

    if not endpoint:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"端点 {endpoint_id} 不存在"
        )

    return endpoint


@router.post("/api-endpoints", response_model=APIEndpointResponse)
async def create_api_endpoint(
    create_data: dict,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep
):
    """手工创建 API 端点"""
    # 获取项目
    project_identifier = create_data.get("project_identifier")
    project_stmt = select(Project).where(
        Project.identifier == project_identifier
    )
    project_result = await db.execute(project_stmt)
    project = project_result.scalar_one_or_none()

    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"项目 {project_identifier} 不存在"
        )

    # 创建端点
    endpoint = APIEndpoint(
        project_id=project.id,
        folder_id=create_data.get("folder_id"),
        display_name=create_data.get("display_name"),
        path=create_data.get("path"),
        method=create_data.get("method"),
        summary=create_data.get("summary"),
        description=create_data.get("description"),
        tag_group=create_data.get("tag_group"),
        parameters=create_data.get("parameters"),
        request_body=create_data.get("request_body"),
        responses=create_data.get("responses"),
        sort_order=0,
        total_test_cases=0,
        total_test_runs=0,
        last_run_status=None,
        api_test_ids=[],
    )

    db.add(endpoint)
    await db.commit()
    await db.refresh(endpoint)

    return endpoint


@router.get("/projects/{project_identifier}/folder-structure")
async def get_api_folder_structure(
    project_identifier: str,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep
):
    """
    获取项目的 API 文件夹结构

    返回树形结构的文件夹列表，包含端点统计信息
    """
    # 查询项目
    project_stmt = select(Project).where(
        Project.identifier == project_identifier
    )
    project_result = await db.execute(project_stmt)
    project = project_result.scalar_one_or_none()

    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"项目 {project_identifier} 不存在"
        )
# type: ignore  Mi80OmFIVnBZMlhsa0pYb2phTTZSSGRIVmc9PToxYTRkZWQzZg==

    # 查询根文件夹
    folder_stmt = select(Folder).where(
        Folder.project_id == project.id,
        Folder.folder_type == FolderType.API_TEST,
        Folder.parent_id.is_(None)
    ).order_by(Folder.name)

    folder_result = await db.execute(folder_stmt)
    root_folders = folder_result.scalars().all()

    # 递归构建文件夹树
    async def build_folder_tree(folder: Folder) -> dict[str, Any]:
        # 查询该文件夹下的端点数量
        endpoint_count_stmt = select(APIEndpoint).where(
            APIEndpoint.folder_id == folder.id
        )
        endpoint_count_result = await db.execute(endpoint_count_stmt)
        endpoint_count = len(endpoint_count_result.scalars().all())
# pragma: no cover  My80OmFIVnBZMlhsa0pYb2phTTZSSGRIVmc9PToxYTRkZWQzZg==

        return {
            "id": str(folder.id),
            "name": folder.name,
            "description": folder.description,
            "folder_type": folder.folder_type.value,
            "endpoint_count": endpoint_count,
            "parent_id": str(folder.parent_id) if folder.parent_id else None,
            "children": [await build_folder_tree(child) for child in folder.children]
        }

    folder_tree = []
    for folder in root_folders:
        folder_tree.append(await build_folder_tree(folder))

    return {
        "project_identifier": project_identifier,
        "folder_type": "api_test",
        "folder_tree": folder_tree
    }


@router.patch("/api-endpoints/{endpoint_id}", response_model=APIEndpointResponse)
async def update_api_endpoint(
    endpoint_id: UUID,
    update_data: APIEndpointUpdate,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep
):
    """更新 API 端点信息"""
    endpoint_stmt = select(APIEndpoint).where(APIEndpoint.id == endpoint_id)
    endpoint_result = await db.execute(endpoint_stmt)
    endpoint = endpoint_result.scalar_one_or_none()

    if not endpoint:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"端点 {endpoint_id} 不存在"
        )

    # 更新字段
    update_dict = update_data.model_dump(exclude_unset=True)
    for field, value in update_dict.items():
        setattr(endpoint, field, value)

    await db.commit()
    await db.refresh(endpoint)

    return endpoint


@router.delete("/api-endpoints/{endpoint_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_api_endpoint(
    endpoint_id: UUID,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep
):
    """删除 API 端点"""
    endpoint_stmt = select(APIEndpoint).where(APIEndpoint.id == endpoint_id)
    endpoint_result = await db.execute(endpoint_stmt)
    endpoint = endpoint_result.scalar_one_or_none()

    if not endpoint:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"端点 {endpoint_id} 不存在"
        )

    await db.delete(endpoint)
    await db.commit()

    return None


@router.get("/api-endpoints/{endpoint_id}/test-scripts")
async def get_endpoint_test_scripts(
    endpoint_id: UUID,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep
):
    """
    获取 API 端点关联的测试脚本列表
    """
    # 查询端点
    endpoint_stmt = select(APIEndpoint).where(APIEndpoint.id == endpoint_id)
    endpoint_result = await db.execute(endpoint_stmt)
    endpoint = endpoint_result.scalar_one_or_none()

    if not endpoint:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"端点 {endpoint_id} 不存在"
        )

    # 获取关联的测试脚本
    api_test_ids = endpoint.api_test_ids or []
    if not api_test_ids:
        return {
            "endpoint_id": str(endpoint_id),
            "test_scripts": []
        }

    # 查询测试脚本详情
    test_scripts_stmt = select(APITest).where(
        APITest.id.in_(api_test_ids)
    )
    test_scripts_result = await db.execute(test_scripts_stmt)
    test_scripts = test_scripts_result.scalars().all()

    return {
        "endpoint_id": str(endpoint_id),
        "test_scripts": [
            {
                "id": str(script.id),
                "name": script.name,
                "identifier": script.identifier,
                "script_format": script.script_format,
                "script_language": script.script_language,
                "total_endpoints": script.total_endpoints,
                "total_scenarios": script.total_scenarios,
                "created_at": script.created_at.isoformat() if script.created_at else None,
                "updated_at": script.updated_at.isoformat() if script.updated_at else None,
            }
            for script in test_scripts
        ]
    }


@router.get("/api-endpoints/{endpoint_id}/test-runs")
async def get_endpoint_test_runs(
    endpoint_id: UUID,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
    limit: int = 10
):
    """
    获取 API 端点的测试执行报告

    返回最近的测试运行记录
    """
    # 查询端点
    endpoint_stmt = select(APIEndpoint).where(APIEndpoint.id == endpoint_id)
    endpoint_result = await db.execute(endpoint_stmt)
    endpoint = endpoint_result.scalar_one_or_none()

    if not endpoint:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"端点 {endpoint_id} 不存在"
        )

    # 获取关联的测试脚本
    api_test_ids = endpoint.api_test_ids or []
    if not api_test_ids:
        return {
            "endpoint_id": str(endpoint_id),
            "test_runs": [],
            "total_runs": 0,
            "last_run_status": endpoint.last_run_status
        }

    # 查询测试运行记录（按时间倒序）
    test_runs_stmt = select(APITestRun).where(
        APITestRun.api_test_id.in_(api_test_ids)
    ).order_by(APITestRun.created_at.desc()).limit(limit)

    test_runs_result = await db.execute(test_runs_stmt)
    test_runs = test_runs_result.scalars().all()

    # 统计总运行次数
    count_stmt = select(APITestRun).where(
        APITestRun.api_test_id.in_(api_test_ids)
    )
    count_result = await db.execute(count_stmt)
    total_runs = len(count_result.scalars().all())

    return {
        "endpoint_id": str(endpoint_id),
        "test_runs": [
            {
                "id": str(run.id),
                "status": run.status,
                "total_scenarios": run.total_tests,
                "passed_scenarios": run.passed_tests,
                "failed_scenarios": run.failed_tests,
                "skipped_scenarios": run.skipped_tests,
                "duration": (run.duration_ms / 1000) if run.duration_ms else None,
                "created_at": run.created_at.isoformat() if run.created_at else None,
            }
            for run in test_runs
        ],
        "total_runs": total_runs,
        "last_run_status": endpoint.last_run_status
    }


@router.get("/api-endpoints/{endpoint_id}/artifacts")
async def get_endpoint_artifacts_api(
    endpoint_id: UUID,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
    artifact_type: str | None = None
):
    """
    获取 API 端点的测试成果物列表
    """
    try:
        # 查询端点
        endpoint_stmt = select(APIEndpoint).where(APIEndpoint.id == endpoint_id)
        endpoint_result = await db.execute(endpoint_stmt)
        endpoint = endpoint_result.scalar_one_or_none()

        if not endpoint:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"端点 {endpoint_id} 不存在"
            )

        # 导入 Attachment 模型
        from deeptutor.testlab_backend.models.attachment import Attachment, AttachmentEntityType

        # 只查询 API 测试相关的成果物类型
        api_test_artifact_types = [
            AttachmentEntityType.API_TEST_PLAN,
            AttachmentEntityType.API_TEST_CASE,
            AttachmentEntityType.API_TEST_SCRIPT,
            AttachmentEntityType.API_TEST_REPORT,
        ]

        # 构建查询 - 只查询 API 测试成果物
        stmt = select(Attachment).where(
            Attachment.entity_id == endpoint_id,
            Attachment.entity_type.in_(api_test_artifact_types)
        )

        # 按类型过滤（可选）
        if artifact_type:
            try:
                entity_type = AttachmentEntityType[artifact_type]
                stmt = stmt.where(Attachment.entity_type == entity_type)
            except KeyError:
                pass

        # 执行查询
        result = await db.execute(stmt)
        attachments = result.scalars().all()

        print(f"[API Endpoints] Found {len(attachments)} artifacts for endpoint {endpoint_id}")

        # 格式化返回
        artifacts = []
        for attachment in attachments:
            artifact_data = {
                "id": str(attachment.id),
                "type": attachment.entity_type.value.upper(),
                "file_name": attachment.file_name,
                "description": attachment.description,
                "file_size": attachment.file_size,
                "content_type": attachment.content_type,
                "object_name": attachment.object_name,
                "stale": attachment.stale,
                "created_at": attachment.created_at.isoformat() if attachment.created_at else None,
            }
            print(f"[API Endpoints] Artifact: {artifact_data['type']} - {artifact_data['file_name']}")
            artifacts.append(artifact_data)

        print(f"[API Endpoints] Returning {len(artifacts)} artifacts")

        return {
            "success": True,
            "endpoint_id": str(endpoint_id),
            "artifacts": artifacts,
            "total": len(artifacts)
        }

    except HTTPException:
        raise
    except Exception as e:
        import traceback
        import logging
        logger = logging.getLogger(__name__)
        logger.error(f"Error fetching artifacts for endpoint {endpoint_id}: {str(e)}")
        logger.error(f"Traceback: {traceback.format_exc()}")

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"获取成果物失败: {str(e)}"
        )


def _raise_attachment_storage_error(error: Exception, attachment_id: UUID) -> None:
    """Keep a missing object distinguishable from a storage outage."""
    from deeptutor.testlab_backend.config.minio_client import MinIOError

    if isinstance(error, MinIOError) and (
        error.code == "NoSuchKey"
        or "the specified key does not exist" in str(error).lower()
        or "minio object not found" in str(error).lower()
        or str(error).lower() == "missing"
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="附件内容已不存在或未完成保存，请重新生成或上传；不会用其他文件替代。",
        ) from error
    if isinstance(error, MinIOError):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="附件存储暂不可用，请稍后重试。",
        ) from error
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=f"附件 {attachment_id} 读取失败",
    ) from error


@router.get("/attachments/{attachment_id}/content")
async def get_attachment_content_api(
    attachment_id: UUID,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep
):
    """
    获取附件内容（文本文件）
    """
    from deeptutor.testlab_backend.models.attachment import Attachment
    from deeptutor.testlab_backend.config.minio_client import MinIOClient

    # 查询附件
    stmt = select(Attachment).where(Attachment.id == attachment_id)
    result = await db.execute(stmt)
    attachment = result.scalar_one_or_none()

    if not attachment:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"附件 {attachment_id} 不存在"
        )

    # 从 MinIO 下载文件
    try:
        content_bytes = MinIOClient.download_file(attachment.object_name)
        content = content_bytes.decode('utf-8')

        return {
            "success": True,
            "attachment_id": str(attachment.id),
            "type": attachment.entity_type.value,
            "file_name": attachment.file_name,
            "content": content,
            "content_type": attachment.content_type,
            "created_at": attachment.created_at.isoformat() if attachment.created_at else None,
        }
    except Exception as e:
        _raise_attachment_storage_error(e, attachment_id)


@router.get("/attachments/{attachment_id}/download")
async def download_attachment_api(
    attachment_id: UUID,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep
):
    """
    下载附件文件
    """
    from fastapi.responses import StreamingResponse
    from deeptutor.testlab_backend.models.attachment import Attachment
    from deeptutor.testlab_backend.config.minio_client import MinIOClient
    import io

    # 查询附件
    stmt = select(Attachment).where(Attachment.id == attachment_id)
    result = await db.execute(stmt)
    attachment = result.scalar_one_or_none()

    if not attachment:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"附件 {attachment_id} 不存在"
        )

    # 从 MinIO 下载文件
    try:
        content_bytes = MinIOClient.download_file(attachment.object_name)

        from deeptutor.testlab_backend.api.v2.attachments import attachment_disposition

        return StreamingResponse(
            io.BytesIO(content_bytes),
            media_type=attachment.content_type or "application/octet-stream",
            headers={
                "Content-Disposition": attachment_disposition(attachment.file_name),
                "Content-Length": str(len(content_bytes)),
            }
        )
    except Exception as e:
        _raise_attachment_storage_error(e, attachment_id)


@router.get("/attachments/{attachment_id}/report-viewer")
async def get_report_viewer_url(
    attachment_id: UUID,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep
):
    """
    获取测试报告查看器 URL

    对于 ZIP 格式的测试报告，解压并返回 index.html 的访问路径
    """
    from deeptutor.testlab_backend.models.attachment import Attachment, AttachmentEntityType
    from deeptutor.testlab_backend.config.minio_client import MinIOClient
    import zipfile
    import io
    import tempfile
    import shutil
    from pathlib import Path

    # 查询附件
    stmt = select(Attachment).where(Attachment.id == attachment_id)
    result = await db.execute(stmt)
    attachment = result.scalar_one_or_none()

    if not attachment:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"附件 {attachment_id} 不存在"
        )

    # 只处理测试报告类型（支持 API 和 Web 测试报告）
    if attachment.entity_type not in [AttachmentEntityType.API_TEST_REPORT, AttachmentEntityType.WEB_TEST_REPORT]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="只支持查看测试报告"
        )

    # 从 MinIO 下载 ZIP 文件
    try:
        zip_bytes = MinIOClient.download_file(attachment.object_name)

        # 创建临时目录
        temp_dir = Path(tempfile.gettempdir()) / "test-reports" / str(attachment_id)
        temp_dir.mkdir(parents=True, exist_ok=True)

        # 解压 ZIP 文件
        with zipfile.ZipFile(io.BytesIO(zip_bytes), 'r') as zip_ref:
            zip_ref.extractall(temp_dir)

        # 查找 index.html
        index_html = temp_dir / "index.html"
        if not index_html.exists():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="报告中未找到 index.html"
            )

        # 返回临时目录路径和附件 ID
        return {
            "success": True,
            "attachment_id": str(attachment_id),
            "report_path": str(temp_dir),
            "index_url": f"/api/v2/attachments/{attachment_id}/report-files/index.html"
        }
    except zipfile.BadZipFile:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="无效的 ZIP 文件"
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"处理报告失败: {str(e)}"
        )


@router.get("/attachments/{attachment_id}/report-files/{file_path:path}")
async def get_report_file(
    attachment_id: UUID,
    file_path: str,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep
):
    """
    获取测试报告中的文件

    从解压后的临时目录中读取文件并返回
    """
    from fastapi.responses import FileResponse, HTMLResponse
    from pathlib import Path
    import tempfile
    import mimetypes

    # 构建文件路径
    temp_dir = Path(tempfile.gettempdir()) / "test-reports" / str(attachment_id)
    target_file = temp_dir / file_path

    # 安全检查：确保文件在临时目录内
    try:
        target_file = target_file.resolve()
        temp_dir = temp_dir.resolve()
        if not str(target_file).startswith(str(temp_dir)):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="访问被拒绝"
            )
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="访问被拒绝"
        )

    # 检查文件是否存在
    if not target_file.exists() or not target_file.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"文件不存在: {file_path}"
        )

    # 确定 MIME 类型
    mime_type, _ = mimetypes.guess_type(str(target_file))
    if mime_type is None:
        mime_type = "application/octet-stream"

    # 对于 HTML 文件，读取内容并使用 HTMLResponse 返回，避免浏览器下载
    if mime_type == "text/html":
        with open(target_file, 'r', encoding='utf-8') as f:
            html_content = f.read()
        return HTMLResponse(content=html_content)

    # 对于其他文件，使用 FileResponse 但不设置 filename，让浏览器根据 MIME 类型处理
    return FileResponse(
        path=str(target_file),
        media_type=mime_type
    )


@router.put("/attachments/{attachment_id}/content")
async def update_attachment_content_api(
    attachment_id: UUID,
    content_data: dict,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep
):
    """
    更新附件内容
    """
    from deeptutor.testlab_backend.models.attachment import Attachment
    from deeptutor.testlab_backend.config.minio_client import MinIOClient

    # 查询附件
    stmt = select(Attachment).where(Attachment.id == attachment_id)
    result = await db.execute(stmt)
    attachment = result.scalar_one_or_none()

    if not attachment:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"附件 {attachment_id} 不存在"
        )

    uploaded = False
    original_content = None
    try:
        content = content_data.get("content", "")
        if not isinstance(content, str):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="附件内容必须是文本",
            )
        content_bytes = content.encode('utf-8')
        if attachment.entity_type.value == "web_test_case":
            from deeptutor.testlab_backend.models.web_function import WebSubFunction
            from deeptutor.testlab_backend.services.web_test_case_stats import (
                count_web_test_cases,
            )

            try:
                count_web_test_cases(content_bytes)
            except (ValueError, UnicodeDecodeError) as exc:
                # 先校验再覆盖。无效 JSON 不能替换可执行用例，也不能被统计为零。
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"测试用例 JSON 无效，原附件未修改: {exc}",
                ) from exc
            sub_function = await db.get(WebSubFunction, attachment.entity_id)
            if sub_function is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="用例所属场景不存在，原附件未修改",
                )

        # 原对象在覆盖前暂时保存在本请求内，数据库失败时尽力恢复，不写备份附件。
        original_content = await asyncio.to_thread(
            MinIOClient.download_file, attachment.object_name
        )
        await asyncio.to_thread(
            MinIOClient.upload_bytes,
            object_name=attachment.object_name,
            data=content_bytes,
            content_type=attachment.content_type,
        )
        uploaded = True

        attachment.file_size = len(content_bytes)
        await db.commit()
        await db.refresh(attachment)
        if attachment.entity_type.value == "web_test_case":
            # 当前附件可能不是同场景的唯一附件，统一重算完整附件集合，而非只算本附件。
            from deeptutor.testlab_backend.models.web_function import WebSubFunction
            from deeptutor.testlab_backend.services.web_test_case_stats import (
                sync_sub_function_case_counts,
            )

            sub_function = await db.get(WebSubFunction, attachment.entity_id)
            if sub_function is None:
                raise RuntimeError("用例所属场景已不存在，无法同步完整用例统计")
            counts = await sync_sub_function_case_counts(db, [sub_function])
            if counts.get(attachment.entity_id) is None:
                raise RuntimeError("用例附件已保存，但完整用例集合暂无法核验")
            await db.commit()

        return {
            "success": True,
            "message": "附件内容已更新",
            "attachment_id": str(attachment.id),
            "file_size": len(content_bytes)
        }
    except Exception as e:
        await db.rollback()
        detail = f"更新附件失败: {e}"
        if uploaded and original_content is not None:
            try:
                await asyncio.to_thread(
                    MinIOClient.upload_bytes,
                    object_name=attachment.object_name,
                    data=original_content,
                    content_type=attachment.content_type,
                )
            except Exception as restore_error:
                logger.exception("Restoring attachment %s failed", attachment_id)
                detail += f"；原对象恢复失败，需按附件 ID {attachment_id} 人工核对: {restore_error}"
        if isinstance(e, HTTPException):
            raise
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=detail,
        ) from e
