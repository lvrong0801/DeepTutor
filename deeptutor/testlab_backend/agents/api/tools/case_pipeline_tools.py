"""
API Agent 的用例库管线生成工具

对话驱动的批量生成(对齐 Web 场景的 agent 原生交互):
- start_case_gen_task: 启动四阶段管线(接口调研→提取测试点→生成用例→生成脚本),立即返回任务 ID
- get_case_gen_progress: 游标式长轮询消费任务事件(wait≤45s),直至 complete/error/cancelled

与 REST /api-case-gen/tasks 共用同一进程内 APICaseTaskManager——
无论任务从 8002 路由还是本工具启动,事件天然可见,无需跨进程传递。
轮询时 last_event_id 随游标前进,天然规避 ToolLoopGuard 的同参数拦截。
"""

import asyncio
import json
import logging
import time
from typing import Any
from uuid import UUID

from langchain_core.tools import tool
from sqlalchemy import select

from deeptutor.testlab_backend.config.database import get_db
from deeptutor.testlab_backend.models.api_case import APICase
from deeptutor.testlab_backend.models.api_endpoint import APIEndpoint
from deeptutor.testlab_backend.models.api_scenario import APIScenario
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.services import api_case_pipeline as pipeline

logger = logging.getLogger(__name__)

# 分派到模型需要 user_id;对话场景没有登录用户上下文,沿用与 create_api_case 相同的项目创建者
_STAGE_LABELS = dict(pipeline.STAGES)


def _fail(message: str) -> str:
    return json.dumps({"success": False, "error": message}, ensure_ascii=False)


async def _resolve_project(db, project_identifier: str) -> Project | None:
    result = await db.execute(select(Project).where(Project.identifier == project_identifier))
    return result.scalar_one_or_none()


@tool
async def start_case_gen_task(
    project_identifier: str,
    mode: str,
    endpoint_ids: list[str] | None = None,
    notes: str | None = None,
    scenario_id: str | None = None,
) -> str:
    """启动 API 用例批量生成任务(四阶段管线:接口调研→提取测试点→生成用例→生成脚本)。

    批量生成(>5 条用例或全量/增量场景)一律走本工具,不要逐条 create_api_case。

    Args:
        project_identifier: 项目标识(如 "PR-1"),由运行时上下文注入,不要询问用户
        mode: 生成模式 single(每个接口独立用例) / combined(多接口组合场景用例) / incremental(只覆盖规格新增或已变更接口)
        endpoint_ids: 目标接口 ID 列表;incremental 模式下可省略,服务端自动补齐 change_status 为 new/changed 的接口
        notes: 用户补充要求(选填),会注入生成提示词
        scenario_id: 可选目标场景 ID(场景设计页「AI 生成测试」定向生成);
                     传入后全部用例落该场景,is_scenario=true,不再按名字重建场景实体

    Returns:
        含 task_id 的 JSON;随后必须用 get_case_gen_progress 轮询直至终态并向用户汇报结果
    """
    if mode not in ("single", "combined", "incremental"):
        return _fail(f"非法模式 {mode},允许: single/combined/incremental")
    ids = list(endpoint_ids or [])
    async for db in get_db():
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        if mode == "incremental" and not ids:
            rows = (
                await db.execute(
                    select(APIEndpoint.id).where(
                        APIEndpoint.project_id == project.id,
                        APIEndpoint.change_status.in_(["new", "changed"]),
                    ).order_by(APIEndpoint.path)
                )
            ).all()
            ids = [str(r[0]) for r in rows]
            if not ids:
                return _fail("没有新增或变更的接口需要生成用例")
        if not ids:
            return _fail("请先选择至少一个接口(可用 list_api_endpoints 查询)")
        rows = (
            await db.execute(
                select(APIEndpoint.id, APIEndpoint.method, APIEndpoint.path).where(
                    APIEndpoint.project_id == project.id,
                    APIEndpoint.id.in_(ids),
                )
            )
        ).all()
        if len(rows) != len(ids):
            return _fail("存在不属于本项目的接口 ID")
        payload: dict[str, Any] = {"endpoint_ids": ids, "mode": mode, "notes": notes}
        scenario_name: str | None = None
        scenario_folder_id: str | None = None
        if scenario_id:
            try:
                sid = UUID(scenario_id)
            except (TypeError, ValueError):
                return _fail(f"非法 scenario_id: {scenario_id}")
            scene = (
                await db.execute(
                    select(APIScenario).where(
                        APIScenario.id == sid, APIScenario.project_id == project.id
                    )
                )
            ).scalar_one_or_none()
            if not scene:
                return _fail(f"场景 {scenario_id} 不存在或不属于本项目")
            scenario_name = scene.name
            scenario_folder_id = str(scene.folder_id) if scene.folder_id else None
            payload["scenario_name"] = scenario_name
            payload["scenario_folder_id"] = scenario_folder_id

        info = await pipeline.create_task(project.id, project.created_by, payload)
        return json.dumps({
            "success": True,
            "data": {
                "task_id": info["id"],
                "mode": mode,
                "endpoint_count": len(ids),
                "endpoints": [f"{m} {p}" for _, m, p in rows],
                **({"scenario": {"id": scenario_id, "name": scenario_name,
                                 "folder_id": scenario_folder_id}} if scenario_name else {}),
                "message": "任务已启动。请立即用 get_case_gen_progress(task_id) 轮询进度直至 complete/error/cancelled,再向用户汇报。",
            },
        }, ensure_ascii=False)
    return _fail("数据库连接不可用")


def _format_event(frame: dict[str, Any]) -> str | None:
    etype = frame.get("type")
    if etype == "stage_start":
        return f"[阶段开始] {_STAGE_LABELS.get(frame.get('stage'), frame.get('label'))}"
    if etype == "stage_end":
        return f"[阶段完成] {_STAGE_LABELS.get(frame.get('stage'), frame.get('label'))}({frame.get('count', 0)} 个)"
    if etype == "case":
        return f"[用例] {frame.get('case_no')} {frame.get('title')}({frame.get('priority')})"
    if etype == "script":
        return f"[脚本] {frame.get('case_no')} → {frame.get('script_path')}"
    if etype == "summary":
        return (
            f"[汇总] 接口 {frame.get('endpoints')} 个 → 测试点 {frame.get('points')} 个 → "
            f"用例 {frame.get('cases')} 条 → 脚本 {frame.get('scripts')} 个"
        )
    if etype == "error":
        return f"[错误] {frame.get('message')}"
    if etype == "cancelled":
        return "[已取消]"
    return None


@tool
async def get_case_gen_progress(task_id: str, wait_seconds: int = 25) -> str:
    """获取用例生成任务的最新进展(游标式:上次看到哪条事件由工具内部记忆,无需传参管理)。

    Args:
        task_id: start_case_gen_task 返回的任务 ID
        wait_seconds: 本次调用的最长等待秒数(1-45);等待期间出现新事件会立即返回,超时返回等待前的最新状态

    Returns:
        含 status(new_events 文本列表)/last_seq/is_terminal 的 JSON;
        is_terminal=false 时继续轮询,is_terminal=true 后向用户汇报最终汇总与用例编号
    """
    wait_seconds = max(1, min(wait_seconds, 45))
    entry = pipeline.task_manager.get(task_id)
    if not entry:
        # 内存丢失(进程重启)时回落到落库状态,把真实死因还给调用方(2026-10-31 实案)
        from deeptutor.testlab_backend.services import case_gen_state

        try:
            state = await case_gen_state.read_task_state(task_id)
        except Exception:  # noqa: BLE001
            state = None
        if state is None:
            return _fail(f"任务 {task_id} 不存在(内存与落库均无记录)")
        if state["status"] == "running":
            # running 但内存无人知 → 一定死在上个进程里;扶正并回报取消,不再让 agent 空转
            await case_gen_state.finish_task_state(task_id, "cancelled", "进程重启自动取消")
            state = {**state, "status": "cancelled", "error": "进程重启自动取消"}
        return json.dumps({
            "success": True,
            "data": {
                "task_id": task_id,
                "task_status": state["status"],
                "is_terminal": True,
                "last_seq": None,
                "new_events": [
                    f"[终态] 内存中无此任务(进程已重启),落库状态={state['status']}"
                    + (f"({state['error']})" if state.get("error") else "")
                ],
                "error": state.get("error"),
                "message": "该任务已终止。已取得的部分用例保留;如需继续,请用 incremental 模式重启补齐。",
            },
        }, ensure_ascii=False)

    cursor_key = f"_cursor_{task_id}"
    last = getattr(get_case_gen_progress, cursor_key, 0)

    # 长轮询:有新事件/终态/超时任一满足即返回
    deadline = time.monotonic() + wait_seconds
    while entry.seq <= last and pipeline.task_manager.has_runner(task_id):
        if time.monotonic() >= deadline:
            break
        await asyncio.sleep(0.5)

    new_frames = [frame for seq, frame in entry.events if seq > last]
    lines = [line for frame in new_frames if (line := _format_event(frame))]
    setattr(get_case_gen_progress, cursor_key, entry.seq)

    is_terminal = bool(
        entry.events and entry.events[-1][1].get("type") in pipeline.TERMINAL_EVENTS
    ) and not pipeline.task_manager.has_runner(task_id)
    info = entry.info
    data: dict[str, Any] = {
        "task_id": task_id,
        "task_status": info.get("status"),
        "is_terminal": is_terminal,
        "last_seq": entry.seq,
        "new_events": lines or ["(本段等待期内无新事件,任务仍在运行)"],
    }
    if is_terminal:
        for _seq, frame in entry.events:
            if frame.get("type") == "summary":
                data["summary"] = _format_event(frame)
        if info.get("error"):
            data["error"] = info["error"]
        if hasattr(get_case_gen_progress, cursor_key):
            delattr(get_case_gen_progress, cursor_key)
        if data.get("task_status") == "done":
            data["message"] = "任务已完成。请把汇总与场景/用例编号列表如实汇报给用户,提醒到「API 测试 → 场景设计」查看新场景。"
    return json.dumps({"success": True, "data": data}, ensure_ascii=False)


@tool
async def generate_cases_for_api_scenario(
    project_identifier: str,
    scenario_name: str,
    strategy: str = "existing",
    endpoint_ids: list[str] | None = None,
    notes: str | None = None,
) -> str:
    """一步式:为「场景设计」页某场景批量补满测试用例(场景定向生成任务)。

    与 start_case_gen_task 的区别:本工具自动完备接口选定、场景实体对齐与
    三策略分支(existing/merge/new),LLM 不必先 query_api_scenarios 再手工拼场景绑定。

    Args:
        project_identifier: 项目标识(如 "PR-1"),由运行时上下文注入,不要询问用户
        scenario_name: 目标场景名(已存在则直接用;不存在则先以该名创建场景实体再生成)
        strategy: existing=补场景既有接口的用例;merge=场景合并场景(扩散到项目内未覆盖接口);
                  new=生成当前场景未覆盖的新业务链路用例(scope=scenario)
        endpoint_ids: 显式指定接口;未指定时按策略自动选择
        notes: 用户补充要求(选填),会注入生成提示词

    Returns:
        含 task_id 的 JSON;随后必须用 get_case_gen_progress 轮询直至终态并向用户汇报结果
    """
    if strategy not in ("existing", "merge", "new"):
        return _fail(f"非法 strategy {strategy},允许: existing/merge/new")
    async for db in get_db():
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")

        name = (scenario_name or "").strip()
        if not name:
            return _fail("scenario_name 不能为空")

        # --- 1. 锚定场景实体(无则建) ---
        scene = (
            await db.execute(
                select(APIScenario).where(
                    APIScenario.project_id == project.id, APIScenario.name == name
                )
            )
        ).scalar_one_or_none()
        if not scene:
            scene = APIScenario(project_id=project.id, name=name)
            db.add(scene)
            await db.flush()
            await db.commit()

        # --- 2. 接口范围 ---
        if endpoint_ids:
            try:
                uuids = [UUID(x) for x in endpoint_ids]
            except (TypeError, ValueError):
                return _fail("endpoint_ids 含非法 UUID")
            rows = (
                await db.execute(
                    select(APIEndpoint.id).where(
                        APIEndpoint.project_id == project.id,
                        APIEndpoint.id.in_(uuids),
                    )
                )
            ).scalars().all()
            ids = [str(x) for x in rows]
        elif strategy == "new":
            rows = (
                await db.execute(
                    select(APIEndpoint.id).where(APIEndpoint.project_id == project.id)
                )
            ).scalars().all()
            ids = [str(x) for x in rows]
        else:
            rows = (
                await db.execute(
                    select(APICase.endpoint_ids).where(
                        APICase.project_id == project.id, APICase.scenario == name
                    )
                )
            ).scalars().all()
            ep_set: set[str] = set()
            for arr in rows:
                for x in arr or []:
                    ep_set.add(str(x))
            if strategy == "merge":
                more = (
                    await db.execute(
                        select(APIEndpoint.id).where(APIEndpoint.project_id == project.id)
                    )
                ).scalars().all()
                ep_set.update(str(x) for x in more)
            if not ep_set:
                rows2 = (
                    await db.execute(
                        select(APIEndpoint.id).where(APIEndpoint.project_id == project.id)
                    )
                ).scalars().all()
                ep_set = {str(x) for x in rows2}
            if not ep_set:
                return _fail("项目内暂无接口,请先在「API 测试 → 接口管理」导入 OpenAPI")
            ids = sorted(ep_set)

        if not ids:
            return _fail("没有可用于生成用例的接口")

        payload: dict[str, Any] = {
            "endpoint_ids": ids,
            "mode": "single" if strategy != "new" else "combined",
            "notes": (notes or "").strip() or None,
            "scenario_name": name,
            "scenario_folder_id": str(scene.folder_id) if scene.folder_id else None,
        }
        if strategy == "new":
            payload["notes"] = (
                f"本次目标是为「{name}」生成未覆盖的新场景链路用例——优先选项目内未在该场景出现过的接口,"
                "按基本流+备选流串成跨接口业务流程,scope=scenario。"
                + (f"\n用户补充:{notes.strip()}" if notes else "")
            ).strip()

        info = await pipeline.create_task(project.id, project.created_by, payload)
        return json.dumps({
            "success": True,
            "data": {
                "task_id": info["id"],
                "strategy": strategy,
                "scenario": {"id": str(scene.id), "name": name},
                "endpoint_count": len(ids),
                "message": "任务已启动。请立即用 get_case_gen_progress(task_id) 轮询进度直至 complete/error/cancelled,再向用户汇报。",
            },
        }, ensure_ascii=False)
    return _fail("数据库连接不可用")
