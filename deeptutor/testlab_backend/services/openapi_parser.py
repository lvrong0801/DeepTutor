"""
OpenAPI Schema 解析服务

负责解析 OpenAPI/Swagger 文档并生成对应的文件夹结构和端点定义
"""
"""
版权所有 (c) 2023-2026 北京慧测信息技术有限公司(但问智能) 保留所有权利。

本代码版权归北京慧测信息技术有限公司(但问智能)所有，仅用于学习交流目的，未经公司商业授权，
不得用于任何商业用途，包括但不限于商业环境部署、售卖或以任何形式进行商业获利。违者必究。

授权商业应用请联系微信：huice666
"""


import hashlib
import json
from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.models.api_endpoint import APIEndpoint
from deeptutor.testlab_backend.models.attachment import Attachment, AttachmentEntityType
from deeptutor.testlab_backend.models.folder import Folder
from deeptutor.testlab_backend.models.folder_type import FolderType

# 变更状态
STATUS_NEW = "new"
STATUS_UNCHANGED = "unchanged"
STATUS_CHANGED = "changed"
STATUS_REMOVED = "removed"


def compute_spec_hash(endpoint_data: dict[str, Any]) -> str:
    """
    计算接口规格哈希

    只覆盖影响测试语义的字段；summary/description 视为装饰性内容不参与。
    """
    canonical = json.dumps(
        {
            "parameters": endpoint_data.get("parameters") or [],
            "request_body": endpoint_data.get("request_body"),
            "responses": endpoint_data.get("responses") or {},
            "security": endpoint_data.get("security"),
            "deprecated": endpoint_data.get("deprecated", False),
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class OpenAPIParser:
    """OpenAPI Schema 解析器（增量模式：按 method+path 与存量比对）"""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def parse_and_create_structure(
        self,
        project_id: UUID,
        parent_folder_id: UUID | None,
        schema_file_id: UUID,
        openapi_spec: dict[str, Any],
        user_id: UUID
    ) -> dict[str, Any]:
        """
        解析 OpenAPI Spec，增量创建/更新文件夹与端点

        以 (method, path) 为唯一键与存量端点比对：
        - new：文档中新出现的接口，新建端点
        - unchanged：规格哈希一致，仅刷新摘要/描述等装饰性字段
        - changed：规格哈希变化，更新规格字段并标记；关联成果物置 stale
        - removed：存量端点不在新文档中，保留端点并标记；关联成果物置 stale

        Returns:
            包含文件夹、端点列表与 diff 摘要的字典
        """
        # 提取基本信息
        info = openapi_spec.get("info", {})
        title = info.get("title", "API")
        version = info.get("version", "1.0.0")

        # 提取所有路径
        paths = openapi_spec.get("paths", {})
# pragma: no cover  MC80OmFIVnBZMlhsa0pYb2phTTZOMHRzYUE9PToyMzEzODhhMQ==

        # 按标签分组端点
        endpoints_by_tag = self._group_endpoints_by_tag(paths)

        # 加载项目存量端点，按 (method, path) 索引
        existing_stmt = select(APIEndpoint).where(APIEndpoint.project_id == project_id)
        existing_result = await self.db.execute(existing_stmt)
        existing_by_key: dict[tuple[str, str], APIEndpoint] = {
            (ep.method, ep.path): ep for ep in existing_result.scalars().all()
        }
        seen_keys: set[tuple[str, str]] = set()

        result = {
            "schema_title": title,
            "schema_version": version,
            "total_endpoints": sum(len(endpoints) for endpoints in endpoints_by_tag.values()),
            "total_tags": len(endpoints_by_tag),
            "tag_folders": [],
            "endpoints": [],
            "removed_endpoints": [],
            "diff": {STATUS_NEW: 0, STATUS_CHANGED: 0, STATUS_UNCHANGED: 0, STATUS_REMOVED: 0},
            "summary": {}
        }
# type: ignore  MS80OmFIVnBZMlhsa0pYb2phTTZOMHRzYUE9PToyMzEzODhhMQ==

        for tag_name, endpoints in sorted(endpoints_by_tag.items()):
            tag_folder = await self._get_or_create_tag_folder(
                project_id=project_id,
                parent_folder_id=parent_folder_id,
                tag_name=tag_name
            )
            result["tag_folders"].append({
                "folder_id": str(tag_folder.id),
                "folder_name": tag_name,
                "endpoint_count": len(endpoints)
            })

            for endpoint_data in endpoints:
                key = (endpoint_data["method"], endpoint_data["path"])
                seen_keys.add(key)

                endpoint_folder = await self._get_or_create_endpoint_folder(
                    project_id=project_id,
                    parent_folder_id=tag_folder.id,
                    endpoint_data=endpoint_data
                )

                existing = existing_by_key.get(key)
                new_hash = compute_spec_hash(endpoint_data)

                if existing is None:
                    endpoint = await self._create_endpoint(
                        project_id=project_id,
                        folder_id=endpoint_folder.id,
                        endpoint_data=endpoint_data,
                        schema_file_id=schema_file_id,
                        tag_name=tag_name,
                        spec_hash=new_hash
                    )
                else:
                    endpoint = existing
                    if existing.spec_hash is None:
                        # 迁移期存量数据无哈希：直接采纳，视为未变
                        status = STATUS_UNCHANGED
                    elif existing.spec_hash != new_hash:
                        status = STATUS_CHANGED
                    else:
                        status = STATUS_UNCHANGED
                    await self._update_endpoint(
                        endpoint=endpoint,
                        endpoint_data=endpoint_data,
                        folder_id=endpoint_folder.id,
                        tag_name=tag_name,
                        spec_hash=new_hash,
                        change_status=status
                    )
                    if status == STATUS_CHANGED:
                        await self._mark_endpoint_artifacts_stale(endpoint.id)

                result["diff"][endpoint.change_status] += 1
                result["endpoints"].append({
                    "endpoint_id": str(endpoint.id),
                    "display_name": endpoint.display_name,
                    "folder_name": (endpoint.custom_config or {}).get("folder_name", ""),
                    "method": endpoint.method,
                    "path": endpoint.path,
                    "summary": endpoint.summary,
                    "folder_id": str(endpoint.folder_id),
                    "tag_group": tag_name,
                    "change_status": endpoint.change_status
                })

        # 文档中已移除的端点：保留数据，标记 removed，成果物置 stale
        for key, endpoint in existing_by_key.items():
            if key in seen_keys:
                continue
            endpoint.change_status = STATUS_REMOVED
            await self._mark_endpoint_artifacts_stale(endpoint.id)
            result["diff"][STATUS_REMOVED] += 1
            result["removed_endpoints"].append({
                "endpoint_id": str(endpoint.id),
                "display_name": endpoint.display_name,
                "method": endpoint.method,
                "path": endpoint.path,
                "change_status": STATUS_REMOVED
            })

        diff = result["diff"]
        result["summary"] = {
            "message": f"解析完成：{title} v{version}",
            "folders": len(result["tag_folders"]),
            "endpoints_total": result["total_endpoints"],
            "endpoints_new": diff[STATUS_NEW],
            "endpoints_changed": diff[STATUS_CHANGED],
            "endpoints_unchanged": diff[STATUS_UNCHANGED],
            "endpoints_removed": diff[STATUS_REMOVED],
        }

        return result

    def _group_endpoints_by_tag(self, paths: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
        """
        按标签分组端点

        Args:
            paths: OpenAPI paths 对象

        Returns:
            {tag_name: [endpoint_data, ...]}
        """
        endpoints_by_tag: dict[str, list[dict[str, Any]]] = {}

        for path, path_item in paths.items():
            # 遍历该路径的所有 HTTP 方法
            for method, method_spec in path_item.items():
                if method.lower() not in ["get", "post", "put", "delete", "patch", "options", "head", "trace"]:
                    continue

                # 提取标签（如果没有标签，则使用 "Other"）
                tags = method_spec.get("tags", ["Other"])
                primary_tag = tags[0] if tags else "Other"

                # 构建端点数据
                endpoint_data = {
                    "path": path,
                    "method": method.upper(),
                    "summary": method_spec.get("summary"),
                    "description": method_spec.get("description"),
                    "parameters": method_spec.get("parameters", []),
                    "request_body": method_spec.get("requestBody"),
                    "responses": method_spec.get("responses", {}),
                    "security": method_spec.get("security"),
                    "tags": tags,
                    "deprecated": method_spec.get("deprecated", False),
                    "operation_id": method_spec.get("operationId")
                }

                # 添加到分组
                if primary_tag not in endpoints_by_tag:
                    endpoints_by_tag[primary_tag] = []
                endpoints_by_tag[primary_tag].append(endpoint_data)
# pylint: disable  Mi80OmFIVnBZMlhsa0pYb2phTTZOMHRzYUE9PToyMzEzODhhMQ==

        return endpoints_by_tag

    async def _get_or_create_tag_folder(
        self,
        project_id: UUID,
        parent_folder_id: UUID | None,
        tag_name: str
    ) -> Folder:
        """获取或创建标签文件夹（如 "Activities"），按 project+parent+name 去重"""
        stmt = select(Folder).where(
            Folder.project_id == project_id,
            Folder.name == tag_name,
            Folder.folder_type == FolderType.API_TEST,
            Folder.parent_id.is_(None) if parent_folder_id is None else Folder.parent_id == parent_folder_id
        )
        result = await self.db.execute(stmt)
        folder = result.scalars().first()
        if folder:
            return folder

        folder = Folder(
            project_id=project_id,
            parent_id=parent_folder_id,
            name=tag_name,
            description=f"API endpoints for {tag_name}",
            folder_type=FolderType.API_TEST
        )
        self.db.add(folder)
        await self.db.flush()
        return folder

    async def _get_or_create_endpoint_folder(
        self,
        project_id: UUID,
        parent_folder_id: UUID,
        endpoint_data: dict[str, Any]
    ) -> Folder:
        """获取或创建端点子文件夹（如 "GET-Activities"），按 parent+name 去重"""
        folder_name = self._build_folder_name(endpoint_data)

        stmt = select(Folder).where(
            Folder.project_id == project_id,
            Folder.parent_id == parent_folder_id,
            Folder.name == folder_name,
            Folder.folder_type == FolderType.API_TEST
        )
        result = await self.db.execute(stmt)
        folder = result.scalars().first()
        if folder:
            return folder

        folder = Folder(
            project_id=project_id,
            parent_id=parent_folder_id,
            name=folder_name,
            description=endpoint_data.get("summary") or endpoint_data.get("description", ""),
            folder_type=FolderType.API_TEST
        )
        self.db.add(folder)
        await self.db.flush()
        return folder

    def _build_folder_name(self, endpoint_data: dict[str, Any]) -> str:
        """从路径提取资源名并拼出文件夹名，如 GET-Activities"""
        path = endpoint_data["path"]
        method = endpoint_data["method"]
        path_parts = path.strip("/").split("/")
        resource_name = path_parts[-1].replace("{", "").replace("}", "") if path_parts else "Unknown"
        return f"{method}-{resource_name}"
# pragma: no cover  My80OmFIVnBZMlhsa0pYb2phTTZOMHRzYUE9PToyMzEzODhhMQ==

    async def _create_endpoint(
        self,
        project_id: UUID,
        folder_id: UUID,
        endpoint_data: dict[str, Any],
        schema_file_id: UUID | None,
        tag_name: str,
        spec_hash: str
    ) -> APIEndpoint:
        """创建新端点（change_status=new）"""
        path = endpoint_data["path"]
        method = endpoint_data["method"]
        folder_name = self._build_folder_name(endpoint_data)
        resource_name = folder_name.split("-", 1)[1]

        endpoint = APIEndpoint(
            project_id=project_id,
            folder_id=folder_id,
            display_name=f"{method} {path}",
            path=path,
            method=method,
            summary=endpoint_data.get("summary"),
            description=endpoint_data.get("description"),
            schema_file_id=schema_file_id,
            parameters=endpoint_data.get("parameters"),
            request_body=endpoint_data.get("request_body"),
            responses=endpoint_data.get("responses"),
            security=endpoint_data.get("security"),
            tags=endpoint_data.get("tags"),
            tag_group=tag_name,
            custom_config={
                "deprecated": endpoint_data.get("deprecated", False),
                "operation_id": endpoint_data.get("operation_id"),
                "resource_name": resource_name,
                "folder_name": folder_name
            },
            sort_order=self._get_method_sort_order(method),
            spec_hash=spec_hash,
            change_status=STATUS_NEW
        )
        self.db.add(endpoint)
        await self.db.flush()
        return endpoint

    async def _update_endpoint(
        self,
        endpoint: APIEndpoint,
        endpoint_data: dict[str, Any],
        folder_id: UUID,
        tag_name: str,
        spec_hash: str,
        change_status: str
    ) -> None:
        """
        刷新存量端点

        装饰性字段（摘要/描述/标签/分组/归位）无条件更新；
        规格字段与哈希仅在 changed 时变化（哈希无论如何都会重写为最新值）。
        """
        endpoint.folder_id = folder_id
        endpoint.summary = endpoint_data.get("summary")
        endpoint.description = endpoint_data.get("description")
        endpoint.tags = endpoint_data.get("tags")
        endpoint.tag_group = tag_name
        endpoint.sort_order = self._get_method_sort_order(endpoint.method)

        endpoint.parameters = endpoint_data.get("parameters")
        endpoint.request_body = endpoint_data.get("request_body")
        endpoint.responses = endpoint_data.get("responses")
        endpoint.security = endpoint_data.get("security")

        custom_config = dict(endpoint.custom_config or {})
        custom_config["deprecated"] = endpoint_data.get("deprecated", False)
        custom_config["operation_id"] = endpoint_data.get("operation_id")
        endpoint.custom_config = custom_config

        endpoint.spec_hash = spec_hash
        endpoint.change_status = change_status
        await self.db.flush()

    async def _mark_endpoint_artifacts_stale(self, endpoint_id: UUID) -> None:
        """将端点关联的测试计划/用例/脚本成果物标记为已过期"""
        stmt = (
            update(Attachment)
            .where(
                Attachment.entity_id == endpoint_id,
                Attachment.entity_type.in_([
                    AttachmentEntityType.API_TEST_PLAN,
                    AttachmentEntityType.API_TEST_CASE,
                    AttachmentEntityType.API_TEST_SCRIPT,
                ]),
                Attachment.stale.is_(False)
            )
            .values(stale=True)
        )
        await self.db.execute(stmt)

    def _get_method_sort_order(self, method: str) -> int:
        """
        获取 HTTP 方法的排序顺序

        顺序：GET -> POST -> PUT -> PATCH -> DELETE -> 其他
        """
        order = {
            "GET": 0,
            "POST": 1,
            "PUT": 2,
            "PATCH": 3,
            "DELETE": 4
        }
        return order.get(method.upper(), 99)
