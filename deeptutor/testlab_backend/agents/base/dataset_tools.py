"""数据集工具(三模块 agent 共用)

每个测试模块的 agent 通过 make_dataset_tools(module) 装配本模块的工具:
- list_datasets: 列出本模块全部数据集(名称/形态/行数/说明)
- read_dataset: 读取指定数据集内容(超长截断)。Web 模块的结构化敏感字段
  替换为隔离浏览器可解析的公开别名；非 JSON 文本不承诺自动脱敏。
- save_dataset: 将表格/JSON/文本内容保存为本模块数据集(include_write=True 才装配)

模块隔离由工厂闭包写死,agent 无法越模块读写。
"""

import json
from typing import Any, Optional

from langchain_core.tools import tool
from sqlalchemy import select

from deeptutor.testlab_backend.config.database import get_db
from deeptutor.testlab_backend.models.dataset import DATASET_MODULES, Dataset
from deeptutor.testlab_backend.models.project import Project

_MODULE_LABELS = {"api": "API 测试", "web": "Web 测试", "perf": "性能测试", "perf_llm": "大模型性能", "perf_business": "常规业务性能", "android": "APP 测试"}
_READ_LIMIT = 50_000
_MAX_CONTENT_CHARS = 200_000  # 与 REST(datasets.py)上限一致
SECRET_ALIASES = {
    "password": "TESTLAB_DATA_PASSWORD", "passwd": "TESTLAB_DATA_PASSWORD",
    "pwd": "TESTLAB_DATA_PASSWORD", "密码": "TESTLAB_DATA_PASSWORD",
    "secret": "TESTLAB_DATA_SECRET", "token": "TESTLAB_DATA_TOKEN",
    "authorization": "TESTLAB_DATA_AUTHORIZATION",
    "api_key": "TESTLAB_DATA_API_KEY", "apikey": "TESTLAB_DATA_API_KEY",
}
_SECRET_FIELDS = tuple(SECRET_ALIASES)


def public_dataset_content(content: str, kind: str) -> tuple[str, bool]:
    """Allow test-data discovery without exposing credentials to the model.

    Account rows retain their username and password shape so a browser-only
    secret can be allocated later. Secret values never enter MCP arguments,
    persisted dsh calls or a generated Python source file. Non-authentication
    datasets retain their established read contract for the other agents.
    """
    try:
        parsed = json.loads(content)
    except (TypeError, json.JSONDecodeError):
        parsed = None
    if not isinstance(parsed, (dict, list)):
        return content, False
    # Playwright resolves these public names directly; decorative <[...]>
    # brackets would be treated as literal input rather than a secret alias.
    # Maintain the same field mapping as the trusted runtime file writer.
    aliases = SECRET_ALIASES
    found = False

    def mask(value):
        nonlocal found
        if isinstance(value, list):
            return [mask(item) for item in value]
        if not isinstance(value, dict):
            return value
        result = {}
        for key, item in value.items():
            normalized = str(key).strip().lower()
            if normalized in _SECRET_FIELDS:
                found = True
                result[key] = aliases[normalized]
            else:
                result[key] = mask(item)
        return result

    masked = mask(parsed)
    if not found:
        return content, False
    return json.dumps(masked, ensure_ascii=False), True


class DatasetSaveError(ValueError):
    """save_dataset_rows 的可预期失败(重名/非法内容),message 直接回给 agent。"""


async def save_dataset_rows(
    db,
    *,
    project_id,
    module: str,
    name: str,
    rows: list[dict[str, Any]],
    description: Optional[str] = None,
    overwrite: bool = False,
) -> Dataset:
    """把 JSON 行数组保存为指定模块的 table 数据集;重名时按 overwrite 覆盖。"""
    name = name.strip()
    if not name:
        raise DatasetSaveError("数据集名称不能为空")
    if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        raise DatasetSaveError("表格内容必须是 JSON 行数组(对象列表,键为表头)")
    if not rows:
        raise DatasetSaveError("没有可保存的数据行")
    content = json.dumps(rows, ensure_ascii=False, default=str)
    if len(content) > _MAX_CONTENT_CHARS:
        raise DatasetSaveError(
            f"内容超过 {_MAX_CONTENT_CHARS} 字符上限({len(content)}),请精简列或分批保存"
        )
    existing = (
        await db.execute(
            select(Dataset).where(
                Dataset.project_id == project_id,
                Dataset.module == module,
                Dataset.name == name,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        if not overwrite:
            raise DatasetSaveError(
                f"数据集「{name}」已存在;如需覆盖请先向用户确认,再以 overwrite=true 重试"
            )
        existing.kind = "table"
        existing.content = content
        existing.row_count = len(rows)
        if description is not None:
            existing.description = description
        await db.commit()
        await db.refresh(existing)
        return existing
    dataset = Dataset(
        project_id=project_id,
        module=module,
        name=name,
        kind="table",
        content=content,
        row_count=len(rows),
        description=description,
    )
    db.add(dataset)
    await db.commit()
    await db.refresh(dataset)
    return dataset


def make_dataset_tools(module: str, include_write: bool = False) -> list:
    """生成绑定指定模块的 list/read/(可选)save_dataset 工具组。"""
    if module not in DATASET_MODULES:
        raise ValueError(f"非法数据集模块: {module}")
    label = _MODULE_LABELS[module]

    def _fail(message: str) -> str:
        return json.dumps({"success": False, "error": message}, ensure_ascii=False)

    async def _project_id(db, project_identifier: str):
        project = (
            await db.execute(
                select(Project).where(Project.identifier == project_identifier)
            )
        ).scalar_one_or_none()
        return project.id if project else None

    @tool
    async def list_datasets(project_identifier: str) -> str:
        """列出当前项目在本测试模块下的全部数据集(名称/形态/表格行数/内容大小/说明)。

        Args:
            project_identifier: 项目标识(如 "PR-1"),由运行时上下文注入,不要询问用户

        返回 JSON: items=[{id, name, kind(json/text/table), row_count, content_chars, description}]。
        需要数据集内容时再按 name 调 read_dataset。
        """
        async for db in get_db():
            project_id = await _project_id(db, project_identifier)
            if project_id is None:
                return _fail(f"项目 {project_identifier} 不存在")
            stmt = (
                select(Dataset)
                .where(Dataset.project_id == project_id, Dataset.module == module)
                .order_by(Dataset.created_at)
            )
            items = (await db.execute(stmt)).scalars().all()
            return json.dumps(
                {
                    "success": True,
                    "total": len(items),
                    "items": [
                        {
                            "id": str(d.id),
                            "name": d.name,
                            "kind": d.kind,
                            "row_count": d.row_count,
                            "content_chars": len(d.content or ""),
                            "description": d.description,
                        }
                        for d in items
                    ],
                    "module": module,
                },
                ensure_ascii=False,
            )

    @tool
    async def read_dataset(project_identifier: str, dataset_name: str) -> str:
        """按名称读取本测试模块某个数据集的内容。

        Args:
            project_identifier: 项目标识,由运行时上下文注入,不要询问用户
            dataset_name: 数据集名称(来自 list_datasets 返回的 name)

        返回 JSON: {kind, row_count, content};内容超长会截断并标记 truncated。
        kind=table 时 content 是 JSON 行数组(对象列表,键为表头)。
        """
        async for db in get_db():
            project_id = await _project_id(db, project_identifier)
            if project_id is None:
                return _fail(f"项目 {project_identifier} 不存在")
            dataset = (
                await db.execute(
                    select(Dataset).where(
                        Dataset.project_id == project_id,
                        Dataset.module == module,
                        Dataset.name == dataset_name.strip(),
                    )
                )
            ).scalar_one_or_none()
            if dataset is None:
                return _fail(
                    f"数据集「{dataset_name}」不存在,先用 list_datasets 查看本模块可用数据集"
                )
            # Mask the complete structured payload before truncation. Truncating
            # raw JSON first would make parsing fail and could disclose a credential.
            public_content, masked = (
                public_dataset_content(dataset.content or "", dataset.kind)
                if module == "web" else (dataset.content or "", False)
            )
            truncated = len(public_content) > _READ_LIMIT
            if truncated:
                public_content = public_content[:_READ_LIMIT]
            return json.dumps(
                {
                    "success": True,
                    "name": dataset.name,
                    "kind": dataset.kind,
                    "row_count": dataset.row_count,
                    "source_filename": dataset.source_filename,
                    "content": public_content,
                    "truncated": truncated,
                    **({"credentials_masked": True, "credential_handling":
                        "结构化敏感值仅以 TESTLAB_DATA_* 公开别名表示。密码填写 TESTLAB_DATA_PASSWORD；token、authorization、api_key 分别有独立别名。仅指定浏览器账号行会进入隔离浏览器私有配置。禁止输出或复制私有凭据。",
                        "browser_secret_name": "TESTLAB_DATA_PASSWORD",
                        } if masked else {}),
                },
                ensure_ascii=False,
            )

    list_datasets.name = "list_datasets"
    list_datasets.description = (
        f"列出当前项目在{label}模块下的全部测试数据集(名称/形态/表格行数/内容大小/说明)。"
        "Args: project_identifier=项目标识(运行时注入,不要询问用户)。"
        "需要先列后读,读内容用 read_dataset。"
    )
    read_dataset.name = "read_dataset"
    read_dataset.description = (
        f"按名称读取{label}模块某个数据集的内容(kind=table 时为 JSON 行数组)。"
        + ("结构化敏感字段显示为 TESTLAB_DATA_* 别名；非 JSON 文本不承诺自动脱敏。"
           if module == "web" else "")
        + "Args: project_identifier=项目标识(运行时注入);dataset_name=数据集名称(来自 list_datasets)。"
        f"内容超 {_READ_LIMIT} 字符截断并标记 truncated。"
    )
    tools = [list_datasets, read_dataset]

    if include_write:

        @tool
        async def save_dataset(
            project_identifier: str,
            dataset_name: str,
            rows_json: str,
            description: Optional[str] = None,
            overwrite: bool = False,
        ) -> str:
            """把 JSON 行数组保存为本模块的表格数据集(保存后在数据集页可见/可导出 excel/csv)。

            Args:
                project_identifier: 项目标识,由运行时上下文注入,不要询问用户
                dataset_name: 数据集名称(如 "创建的用户账号"),重名会被拒,确认覆盖后传 overwrite=True
                rows_json: JSON 行数组字符串,对象列表、键即表头,
                    如 '[{"username":"u1","password":"p1"},{"username":"u2","password":"p2"}]'
                description: 备注说明(可选)
                overwrite: 同名数据集存在时是否覆盖(默认 False,覆盖前先征得用户确认)
            """
            async for db in get_db():
                project_id = await _project_id(db, project_identifier)
                if project_id is None:
                    return _fail(f"项目 {project_identifier} 不存在")
                try:
                    rows = json.loads(rows_json)
                except json.JSONDecodeError as e:
                    return _fail(f"rows_json 不是合法 JSON: {e}")
                try:
                    dataset = await save_dataset_rows(
                        db,
                        project_id=project_id,
                        module=module,
                        name=dataset_name,
                        rows=rows,
                        description=description,
                        overwrite=overwrite,
                    )
                except DatasetSaveError as e:
                    return _fail(str(e))
                return json.dumps(
                    {
                        "success": True,
                        "dataset": {
                            "id": str(dataset.id),
                            "name": dataset.name,
                            "kind": dataset.kind,
                            "row_count": dataset.row_count,
                        },
                        "message": (
                            f"已保存 {dataset.row_count} 行到数据集「{dataset.name}」,"
                            "可在数据集页查看,并导出为 excel/csv"
                        ),
                    },
                    ensure_ascii=False,
                )

        save_dataset.name = "save_dataset"
        save_dataset.description = (
            f"把 JSON 行数组保存为{label}模块的表格数据集(页面可见,支持导出 excel/csv)。"
            "Args: project_identifier=项目标识(运行时注入);dataset_name=数据集名称;"
            "rows_json=JSON 行数组字符串(对象列表,键即表头);description 可选;"
            "overwrite=同名时是否覆盖(覆盖前先征得用户确认)。"
            "典型场景:批量造数后把生成的账号/参数等入参落盘为数据集。"
        )
        tools.append(save_dataset)

    return tools
