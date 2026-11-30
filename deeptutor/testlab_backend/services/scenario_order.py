"""场景整组排序的单一事务协议。

请求数组的排列是目标顺序；每项携带拖动前的位置作为并发版本。
不把当前分页或搜索结果当作完整分组保存。
"""

from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.models.folder import Folder
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.utils.exceptions import (
    BadRequestException,
    ConflictException,
    NotFoundException,
)


class ScenarioOrderConflict(ConflictException):
    """场景分组成员或位置已变化，客户端必须重新加载。"""


def _previous_position(value: Any) -> int | None:
    """非空位置与 Web 一致使用十进制字符串；空位置仅用于性能历史数据。"""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("position must be a string or null")
    position = int(value)
    if position < 0 or str(position) != value:
        raise ValueError("position must be a canonical non-negative integer")
    return position


async def next_scenario_position(
    session: AsyncSession, *, model: type[Any], scene: Any,
    scope: Literal["folder", "project"] = "folder",
) -> int:
    """新增/移入场景追加到相同排序范围的末尾；调用方在同一事务内提交。"""
    project = (await session.execute(
        select(Project).where(Project.id == scene.project_id).with_for_update()
    )).scalar_one()
    conditions = [model.project_id == project.id]
    if scope == "folder" and hasattr(model, "folder_id"):
        if scene.folder_id is not None:
            folder = await session.get(Folder, scene.folder_id)
            if not folder or folder.project_id != project.id:
                raise BadRequestException("场景目标文件夹不属于当前项目")
        conditions.append(model.folder_id == scene.folder_id)
    # 移入前调用方先把当前场景归属刷入事务，避免把旧组中跨项目/跨组的位置算进新组。
    exclude_id = getattr(scene, "id", None)
    if exclude_id is not None:
        conditions.append(model.id != exclude_id)
    sort_column = model.sort_order.asc().nulls_last() if model.sort_order.nullable else model.sort_order.asc()
    order_columns: list[Any] = [sort_column]
    if hasattr(model, "created_at"):
        order_columns.append(model.created_at.desc())
    if hasattr(model, "identifier"):
        order_columns.append(model.identifier)
    order_columns.append(model.id)
    destinations = list((await session.execute(
        select(model)
        .where(*conditions)
        .order_by(*order_columns)
        .with_for_update()
    )).scalars().all())
    # 项目锁串行化新增、移动和整组排序。先锁真实组员再取最大值，
    # 不在 PostgreSQL 聚合查询上使用不受支持的 FOR UPDATE。
    # 旧位置为 NULL（或重复 0）的成员维持原显示顺序，再补齐连续编号，
    # 新成员必然排在这些成员后面，而不会因 NULLS LAST 顶到最前。
    for position, row in enumerate(destinations, start=1):
        row.sort_order = position
    return len(destinations) + 1


async def reorder_scenario_group(
    session: AsyncSession,
    *,
    model: type[Any],
    project_identifier: str,
    items: list[dict[str, str | None]],
    scope: Literal["folder", "project"],
    folder_id: str | None = None,
) -> dict[str, Any]:
    """锁定并校验一个完整分组，一次提交连续位置；不修改任何其他字段。"""
    if scope == "folder":
        if not folder_id:
            raise BadRequestException("文件夹排序必须明确指定 folder_id")
    elif folder_id is not None:
        raise BadRequestException("项目完整列表排序不能指定 folder_id")
    if len(items) < 2:
        raise BadRequestException("至少需要两个场景才能排序")

    parsed: list[tuple[UUID, int | None]] = []
    try:
        folder_uuid = UUID(folder_id) if folder_id is not None else None
        for item in items:
            position = _previous_position(item["sort_order"])
            if position is None and not model.__table__.c.sort_order.nullable:
                raise ValueError("this scenario has no null position")
            parsed.append((UUID(item["id"]), position))
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise BadRequestException("场景 ID 或排序位置格式无效") from exc

    by_id = {str(scene_id): position for scene_id, position in parsed}
    if len(by_id) != len(parsed):
        raise BadRequestException("排序列表包含重复场景")

    # 固定先锁项目、再锁本组场景，其他项目的场景永远不在查询范围内。
    project = (
        await session.execute(
            select(Project)
            .where(Project.identifier == project_identifier)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not project:
        raise NotFoundException(resource_type="项目", resource_id=project_identifier)

    if folder_uuid is not None:
        folder = await session.get(Folder, folder_uuid)
        if not folder or folder.project_id != project.id:
            raise NotFoundException(resource_type="文件夹", resource_id=folder_id)

    conditions = [model.project_id == project.id]
    if scope == "folder":
        conditions.append(model.folder_id == folder_uuid)

    sort_column = model.sort_order
    if sort_column.nullable:
        sort_column = sort_column.asc().nulls_last()
    order_columns: list[Any] = [sort_column]
    if hasattr(model, "created_at"):
        order_columns.append(model.created_at.desc())
    if hasattr(model, "identifier"):
        order_columns.append(model.identifier)
    order_columns.append(model.id)

    scenes = list(
        (
            await session.execute(
                select(model)
                .where(*conditions)
                .order_by(*order_columns)
                .with_for_update()
            )
        ).scalars().all()
    )
    if len(scenes) != len(items) or {str(scene.id) for scene in scenes} != set(by_id):
        await session.rollback()
        raise ScenarioOrderConflict("场景已被新增、删除或移动，请刷新后重试排序")

    expected = {str(scene.id): scene.sort_order for scene in scenes}
    if any(position != expected[scene_id] for scene_id, position in by_id.items()):
        await session.rollback()
        raise ScenarioOrderConflict("场景顺序已被其他操作修改，请刷新后重试")

    destinations = {scene.id: scene for scene in scenes}
    ordered = [destinations[scene_id] for scene_id, _ in parsed]
    for position, scene in enumerate(ordered, start=1):
        scene.sort_order = position
    try:
        await session.commit()
    except Exception:
        await session.rollback()
        raise

    return {
        "items": [
            {"id": str(scene.id), "sort_order": scene.sort_order}
            for scene in ordered
        ],
        "scope": scope,
    }
