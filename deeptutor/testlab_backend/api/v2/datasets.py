"""测试数据集路由

「API 测试 / Web 测试 / 性能测试」三模块共用的数据集管理:
- 手工新建 json / 纯文本数据集
- 上传 xlsx / csv,后端解析为 JSON 行数组(kind=table)
- 列表 / 详情 / 修改 / 删除;各模块 agent 经工具按 module 只读本模块数据
"""

import csv
import io
import json
from typing import Any, Optional
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, File, Form, HTTPException, Query, Response, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import desc, select

from deeptutor.testlab_backend.api.deps import CurrentUserIdDep, DbSessionDep
from deeptutor.testlab_backend.models.dataset import DATASET_KINDS, DATASET_MODULES, Dataset
from deeptutor.testlab_backend.models.project import Project

router = APIRouter()

# perf 长文档压测数据集需要装 8K-32K 字符的长 prompt,2000 条容量需 ~4MB;
# 通用 200K 只够小用例,perf 场景按真实负载放大
MAX_CONTENT_CHARS = 5_000_000

MODULE_LABELS = {"api": "API 测试", "web": "Web 测试", "perf": "性能测试（历史）", "perf_llm": "大模型性能", "perf_business": "常规业务性能", "android": "APP 测试"}
KIND_LABELS = {"json": "JSON", "text": "文本", "table": "表格"}


# ===================================================================== 请求体

class DatasetIn(BaseModel):
    module: str
    name: str = Field(min_length=1, max_length=200)
    kind: str = "json"
    content: str = Field(min_length=1)
    description: Optional[str] = Field(None, max_length=500)


class DatasetPatch(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    content: Optional[str] = Field(None, min_length=1)
    description: Optional[str] = Field(None, max_length=500)


# ===================================================================== 工具

async def _resolve_project(db, project_identifier: str) -> Project:
    result = await db.execute(select(Project).where(Project.identifier == project_identifier))
    project = result.scalar_one_or_none()
    if project is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"项目 {project_identifier} 不存在")
    return project


def _check_module(module: str) -> None:
    if module not in DATASET_MODULES:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"非法模块 {module},支持 {'/'.join(DATASET_MODULES)}",
        )


def _validate_structured(kind: str, content: str) -> int | None:
    """json 校验为合法 JSON;table 校验为对象数组。table 返回行数。"""
    if len(content) > MAX_CONTENT_CHARS:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"内容超过 {MAX_CONTENT_CHARS} 字符上限",
        )
    if kind == "json":
        try:
            json.loads(content)
        except json.JSONDecodeError as e:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, f"内容不是合法 JSON: {e}"
            )
        return None
    if kind == "table":
        try:
            rows = json.loads(content)
        except json.JSONDecodeError as e:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, f"内容不是合法 JSON: {e}"
            )
        if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "表格数据集内容必须是 JSON 行数组"
            )
        return len(rows)
    return None


def _dataset_out(d: Dataset, *, with_content: bool = False) -> dict[str, Any]:
    out = {
        "id": str(d.id),
        "module": d.module,
        "module_label": MODULE_LABELS.get(d.module, d.module),
        "name": d.name,
        "kind": d.kind,
        "kind_label": KIND_LABELS.get(d.kind, d.kind),
        "row_count": d.row_count,
        "source_filename": d.source_filename,
        "description": d.description,
        "content_chars": len(d.content or ""),
        "created_at": d.created_at.isoformat() if d.created_at else None,
        "updated_at": d.updated_at.isoformat() if d.updated_at else None,
    }
    if with_content:
        out["content"] = d.content
    return out


def _xlsx_to_rows(raw: bytes) -> list[dict[str, Any]]:
    try:
        import openpyxl
    except ImportError:
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR, "服务端未安装 openpyxl,无法解析 Excel"
        )
    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except Exception as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Excel 文件无法解析: {e}")
    sheet = wb.worksheets[0]
    rows_iter = sheet.iter_rows(values_only=True)
    try:
        header = next(rows_iter)
    except StopIteration:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Excel 内容为空")
    keys = [str(c).strip() if c is not None else f"col_{i + 1}" for i, c in enumerate(header)]
    if not any(k for k in keys):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Excel 首行(表头)为空")
    rows: list[dict[str, Any]] = []
    for r in rows_iter:
        row = {keys[i]: (r[i] if i < len(r) else None) for i in range(len(keys))}
        if any(v is not None and str(v).strip() != "" for v in row.values()):
            rows.append(row)
    return rows


def _csv_to_rows(raw: bytes) -> list[dict[str, Any]]:
    text = raw.decode("utf-8-sig", errors="replace")
    reader = csv.reader(io.StringIO(text))
    rows_raw = [row for row in reader if any(cell.strip() for cell in row)]
    if not rows_raw:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "CSV 内容为空")
    keys = [cell.strip() or f"col_{i + 1}" for i, cell in enumerate(rows_raw[0])]
    return [
        {keys[i]: (row[i].strip() if i < len(row) else "") for i in range(len(keys))}
        for row in rows_raw[1:]
    ]


async def _name_exists(
    db, project_id: UUID, module: str, name: str, exclude_id: UUID | None = None
) -> bool:
    stmt = select(Dataset.id).where(
        Dataset.project_id == project_id,
        Dataset.module == module,
        Dataset.name == name,
    )
    if exclude_id is not None:
        stmt = stmt.where(Dataset.id != exclude_id)
    return (await db.execute(stmt)).first() is not None


# ===================================================================== 路由

@router.get("/projects/{project_identifier}/datasets")
async def list_datasets(
    project_identifier: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
    module: str = Query(..., description="模块: api/web/perf"),
    search: Optional[str] = Query(None),
    include_legacy_perf: bool = Query(False),
):
    _check_module(module)
    project = await _resolve_project(db, project_identifier)
    modules = [module]
    if include_legacy_perf and module in {"perf_llm", "perf_business"}:
        # Legacy rows have no category. Keep them readable, never move or guess
        # them into the new, separately written domain.
        modules.append("perf")
    stmt = select(Dataset).where(
        Dataset.project_id == project.id, Dataset.module.in_(modules)
    )
    if search:
        stmt = stmt.where(Dataset.name.ilike(f"%{search}%"))
    stmt = stmt.order_by(desc(Dataset.created_at))
    items = (await db.execute(stmt)).scalars().all()
    return {"items": [_dataset_out(d) for d in items], "total": len(items)}


@router.post("/projects/{project_identifier}/datasets", status_code=status.HTTP_201_CREATED)
async def create_dataset(
    project_identifier: str,
    body: DatasetIn,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    _check_module(body.module)
    if body.kind not in ("json", "text"):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "手工新建仅支持 json/text;表格数据请上传 excel/csv"
        )
    _validate_structured(body.kind, body.content)
    project = await _resolve_project(db, project_identifier)
    if await _name_exists(db, project.id, body.module, body.name):
        raise HTTPException(status.HTTP_409_CONFLICT, f"数据集「{body.name}」已存在")
    dataset = Dataset(
        project_id=project.id,
        module=body.module,
        name=body.name,
        kind=body.kind,
        content=body.content,
        description=body.description,
    )
    db.add(dataset)
    await db.commit()
    await db.refresh(dataset)
    return _dataset_out(dataset, with_content=True)


class RuntimeUpsertIn(BaseModel):
    module: str = Field(default="api")
    name: str = Field(min_length=1, max_length=200, description="运行时键名,如 运行时/企业账号")
    content: str = Field(description="JSON 字符串内容")
    description: Optional[str] = None


@router.post("/projects/{project_identifier}/datasets/runtime-upsert")
async def runtime_upsert_dataset(
    project_identifier: str,
    body: RuntimeUpsertIn,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    """运行时共享数据 upsert:创建类脚本产出的账号/token/id 按名存取,
    供后续场景/用例复用,消除重复创建冗余(2026-10-31 特性)"""
    if body.module not in DATASET_MODULES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"module 必须为 {DATASET_MODULES} 之一")
    project = await _resolve_project(db, project_identifier)
    try:
        parsed = json.loads(body.content)
    except json.JSONDecodeError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "content 必须是合法 JSON")
    normalized = json.dumps(parsed, ensure_ascii=False, indent=2)

    existing = (
        await db.execute(
            select(Dataset).where(
                Dataset.project_id == project.id,
                Dataset.module == body.module,
                Dataset.name == body.name.strip(),
            )
        )
    ).scalar_one_or_none()
    if existing:
        existing.content = normalized
        if body.description is not None:
            existing.description = body.description
        await db.commit()
        await db.refresh(existing)
        return _dataset_out(existing, with_content=True)

    dataset = Dataset(
        project_id=project.id,
        module=body.module,
        name=body.name.strip(),
        kind="json",
        content=normalized,
        description=body.description or "运行时共享数据(脚本产出,勿手改格式)",
    )
    db.add(dataset)
    await db.commit()
    await db.refresh(dataset)
    return _dataset_out(dataset, with_content=True)


@router.post("/projects/{project_identifier}/datasets/upload", status_code=status.HTTP_201_CREATED)
async def upload_dataset(
    project_identifier: str,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
    module: str = Form(...),
    name: str = Form(..., min_length=1, max_length=200),
    description: Optional[str] = Form(None),
    file: UploadFile = File(...),
):
    _check_module(module)
    filename = file.filename or ""
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in (".xlsx", ".csv"):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, f"仅支持上传 xlsx/csv 文件,收到 {ext or '(无扩展名)'}"
        )
    raw = await file.read()
    if not raw:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "文件内容为空")
    if len(raw) > 20 * 1024 * 1024:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "文件大小超过 20MB 限制")

    rows = _xlsx_to_rows(raw) if ext == ".xlsx" else _csv_to_rows(raw)
    if not rows:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "未解析到有效数据行")
    content = json.dumps(rows, ensure_ascii=False, default=str)
    _validate_structured("table", content)

    project = await _resolve_project(db, project_identifier)
    name = name.strip()
    if await _name_exists(db, project.id, module, name):
        raise HTTPException(status.HTTP_409_CONFLICT, f"数据集「{name}」已存在")
    dataset = Dataset(
        project_id=project.id,
        module=module,
        name=name,
        kind="table",
        content=content,
        row_count=len(rows),
        source_filename=filename,
        description=description,
    )
    db.add(dataset)
    await db.commit()
    await db.refresh(dataset)
    return _dataset_out(dataset, with_content=True)


@router.get("/projects/{project_identifier}/datasets/{dataset_id}")
async def get_dataset(
    project_identifier: str,
    dataset_id: UUID,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await _resolve_project(db, project_identifier)
    result = await db.execute(
        select(Dataset).where(Dataset.id == dataset_id, Dataset.project_id == project.id)
    )
    dataset = result.scalar_one_or_none()
    if dataset is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "数据集不存在")
    return _dataset_out(dataset, with_content=True)


@router.patch("/projects/{project_identifier}/datasets/{dataset_id}")
async def update_dataset(
    project_identifier: str,
    dataset_id: UUID,
    body: DatasetPatch,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await _resolve_project(db, project_identifier)
    result = await db.execute(
        select(Dataset).where(Dataset.id == dataset_id, Dataset.project_id == project.id)
    )
    dataset = result.scalar_one_or_none()
    if dataset is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "数据集不存在")
    if body.name is not None and body.name != dataset.name:
        if await _name_exists(db, project.id, dataset.module, body.name, exclude_id=dataset.id):
            raise HTTPException(status.HTTP_409_CONFLICT, f"数据集「{body.name}」已存在")
        dataset.name = body.name
    if body.content is not None:
        rows = _validate_structured(dataset.kind, body.content)
        dataset.content = body.content
        if rows is not None:
            dataset.row_count = rows
    if body.description is not None:
        dataset.description = body.description
    await db.commit()
    await db.refresh(dataset)
    return _dataset_out(dataset, with_content=True)


def _table_columns(rows: list[dict[str, Any]]) -> list[str]:
    """行数组的列并集,按首次出现顺序。"""
    columns: list[str] = []
    for row in rows:
        for key in row:
            if key not in columns:
                columns.append(key)
    return columns


def _cell(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return value


def _attachment(filename: str) -> str:
    return f"attachment; filename*=utf-8''{quote(filename)}"


@router.get("/projects/{project_identifier}/datasets/{dataset_id}/export")
async def export_dataset(
    project_identifier: str,
    dataset_id: UUID,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
    format: str = Query(..., description="导出格式: table 用 csv/xlsx;json/text 用 raw"),
):
    """导出数据集为可下载文件:table → csv(utf-8-sig)/xlsx;json/text → 原文。"""
    project = await _resolve_project(db, project_identifier)
    result = await db.execute(
        select(Dataset).where(Dataset.id == dataset_id, Dataset.project_id == project.id)
    )
    dataset = result.scalar_one_or_none()
    if dataset is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "数据集不存在")

    fmt = format.lower()
    if dataset.kind == "table":
        if fmt not in ("csv", "xlsx"):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "表格数据集仅支持导出 csv/xlsx")
        rows = json.loads(dataset.content or "[]")
        columns = _table_columns(rows)
        if fmt == "csv":
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(columns)
            for row in rows:
                writer.writerow([_cell(row.get(c)) for c in columns])
            # utf-8-sig BOM 前缀,Excel 直接打开中文不乱码
            payload = ("\ufeff" + buf.getvalue()).encode("utf-8")
            return Response(
                content=payload,
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": _attachment(f"{dataset.name}.csv")},
            )
        try:
            import openpyxl
        except ImportError:
            raise HTTPException(
                status.HTTP_500_INTERNAL_SERVER_ERROR, "服务端未安装 openpyxl,无法导出 Excel"
            )
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "dataset"
        ws.append(columns)
        for row in rows:
            ws.append([_cell(row.get(c)) for c in columns])
        buf2 = io.BytesIO()
        wb.save(buf2)
        return Response(
            content=buf2.getvalue(),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": _attachment(f"{dataset.name}.xlsx")},
        )

    if fmt != "raw":
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "json/text 数据集仅支持 raw 原文导出"
        )
    ext = {"json": ".json", "text": ".txt"}.get(dataset.kind, ".txt")
    media = "application/json; charset=utf-8" if dataset.kind == "json" else "text/plain; charset=utf-8"
    return Response(
        content=(dataset.content or "").encode("utf-8"),
        media_type=media,
        headers={"Content-Disposition": _attachment(f"{dataset.name}{ext}")},
    )


@router.delete("/projects/{project_identifier}/datasets/{dataset_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_dataset(
    project_identifier: str,
    dataset_id: UUID,
    db: DbSessionDep,
    user_id: CurrentUserIdDep,
):
    project = await _resolve_project(db, project_identifier)
    result = await db.execute(
        select(Dataset).where(Dataset.id == dataset_id, Dataset.project_id == project.id)
    )
    dataset = result.scalar_one_or_none()
    if dataset is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "数据集不存在")
    await db.delete(dataset)
    await db.commit()
