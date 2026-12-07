"""性能测试路由

业务场景 CRUD + 压测执行(后台 async 任务) + 运行记录查询/取消/删除 + 主页三模块看板数据。
"""

import asyncio
import json
import re
import uuid as uuidlib
from types import SimpleNamespace
from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, or_, select

from deeptutor.testlab_backend.api.deps import CurrentUserIdDep, DbSessionDep
from deeptutor.testlab_backend.models.folder import Folder
from deeptutor.testlab_backend.models.perf_test import PERF_CATEGORIES, PerfRun, PerfScenario
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.services import perf_report, perf_runner, perf_script, perf_ssh, perf_sweep
from deeptutor.testlab_backend.services.scenario_order import next_scenario_position, reorder_scenario_group

router = APIRouter()

CATEGORY_LABELS = {"llm": "大模型测试", "agent": "智能体测试", "business": "常规业务性能测试"}


# ===================================================================== 请求体

class ScenarioIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    category: str
    description: Optional[str] = None
    config: dict = Field(default_factory=dict)
    thresholds: Optional[dict] = None
    folder_id: Optional[UUID] = None


class ScenarioOrderItem(BaseModel):
    id: str
    sort_order: str | None = None


class ScenarioOrderRequest(BaseModel):
    folder_id: str
    items: list[ScenarioOrderItem] = Field(min_length=2)


class ScenarioPatch(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    category: Optional[str] = None
    description: Optional[str] = None
    config: Optional[dict] = None
    thresholds: Optional[dict] = None
    folder_id: Optional[UUID] = None  # None=不修改, UUID=指定文件夹, 空串=移出文件夹


class RunCreate(BaseModel):
    scenario_id: UUID
    worker_id: Optional[UUID] = Field(None, description="本次必须显式选择的SSH压测机")
    group_id: Optional[str] = Field(None, max_length=36, description="批量执行分组 ID,同批场景共用")
    confirm_model_requests: bool = Field(False, description="产能框架本次发出真实模型请求的显式确认")


class BatchRunCreate(BaseModel):
    scenario_ids: list[UUID] = Field(min_length=1, description="本批执行的场景 ID 列表")
    worker_id: Optional[UUID] = Field(None, description="本批必须显式选择的SSH压测机")


class BackfillHoldIn(BaseModel):
    baseline_run_id: Optional[UUID] = None
    duration_seconds: int = 1800


async def _load_scenario_sweep(db, project: Project, scenario: PerfScenario,
                               baseline_run_id: Optional[UUID]) -> dict:
    """取该场景最近一次 sweep 组的运行集合 → 拐点分析结果(含逐档判定)"""
    rows = (
        await db.execute(
            select(PerfRun)
            .where(PerfRun.scenario_id == scenario.id)
            .order_by(desc(PerfRun.created_at))
        )
    ).scalars().all()
    # 新单运行 sweep(config.sweep.tiers)优先;旧分档组数据走分组退化路径
    tiers: list[dict] | None = None
    for r in rows:
        sweep = (r.config or {}).get("sweep") or {}
        if sweep.get("tiers") is not None or (
            (r.config or {}).get("scope") == "operation" and len((r.config or {}).get("selected_scenarios") or []) == 1
        ):
            tiers = perf_sweep.tiers_from_solo_run(r)
            break
    if tiers is None:
        tiers = perf_sweep.pick_latest_sweep_tiers(list(reversed(rows)))
    if len(tiers) < 2:
        raise HTTPException(status.HTTP_409_CONFLICT, "暂无足够档位数据(请先执行 sweep 场景)")
    baseline_ttft = None
    if baseline_run_id:
        base = await _get_run(db, project, baseline_run_id)
        bm = base.metrics or {}
        baseline_ttft = bm.get("ttft_p95_ms") or bm.get("ttft_avg_ms")
    return perf_sweep.analyze_tiers(tiers, baseline_ttft)


# ===================================================================== 序列化

def _scenario_out(s: PerfScenario) -> dict[str, Any]:
    return {
        "id": str(s.id),
        "identifier": s.identifier,
        "name": s.name,
        "category": s.category,
        "category_label": CATEGORY_LABELS.get(s.category, s.category),
        "description": s.description,
        "config": perf_runner.mask_config(s.category, s.config or {}),
        "thresholds": s.thresholds or {},
        "script_path": s.script_path,
        "folder_id": str(s.folder_id) if s.folder_id else None,
        "sort_order": s.sort_order,
        "created_at": s.created_at.isoformat() if s.created_at else None,
        "updated_at": s.updated_at.isoformat() if s.updated_at else None,
    }


def _live_snapshot(r: PerfRun) -> dict | None:
    if (r.config or {}).get("scope") == "operation":
        from deeptutor.testlab_backend.services import perf_operation
        return perf_operation.operation_snapshot(str(r.id))
    return perf_runner.live_snapshot(str(r.id))


def _run_out(r: PerfRun) -> dict[str, Any]:
    metrics = r.metrics or {}
    children = ((r.config or {}).get("scenarios") or metrics.get("scenarios") or [])
    return {
        "scope": (r.config or {}).get("scope") or ("group" if r.group_id else "scenario"),
        "scenario_count": len((r.config or {}).get("selected_scenarios") or []) or 1,
        "scenarios": children,
        "sweep_tiers": metrics.get("sweep_tiers") or [],
        "selected_categories": sorted({child.get("category") for child in children if child.get("category")}),
        "id": str(r.id),
        "identifier": r.identifier,
        "name": r.name,
        "category": r.category,
        "category_label": CATEGORY_LABELS.get(r.category, r.category),
        "status": r.status,
        "scenario_id": str(r.scenario_id) if r.scenario_id else None,
        "config": r.config or {},
        "worker": (r.config or {}).get("worker") or None,
        "worker_id": str(r.worker_id) if r.worker_id else None,
        "metrics": r.metrics,
        "failure_reasons": r.failure_reasons,
        "error_message": r.error_message,
        "duration_ms": r.duration_ms,
        "report_path": r.report_path,
        "group_id": r.group_id,
        "has_report": False,  # 调用处按项目 identifier 补算(perf_report.report_file 存在性)
        "started_at": r.started_at.isoformat() if r.started_at else None,
        "finished_at": r.finished_at.isoformat() if r.finished_at else None,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "live": None,
    }


async def _resolve_project(db, project_identifier: str) -> Project:
    project = (
        await db.execute(select(Project).where(Project.identifier == project_identifier))
    ).scalar_one_or_none()
    if not project:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"项目 {project_identifier} 不存在")
    return project


async def _get_scenario(db, project: Project, scenario_id: UUID) -> PerfScenario:
    s = await db.get(PerfScenario, scenario_id)
    if not s or s.project_id != project.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "场景不存在")
    return s


async def _next_identifier(db, project_id: UUID, model, prefix: str) -> str:
    rows = (
        await db.execute(select(model.identifier).where(model.project_id == project_id))
    ).scalars().all()
    max_n = 0
    for ident in rows:
        m = re.match(rf"^{prefix}-(\d+)$", ident or "")
        if m:
            max_n = max(max_n, int(m.group(1)))
    return f"{prefix}-{max_n + 1:03d}"


def _validate_scenario_payload(category: str, config: dict):
    if category not in PERF_CATEGORIES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"category 必须为 {PERF_CATEGORIES} 之一")
    try:
        perf_runner.normalize_config(category, config)
    except perf_runner.PerfConfigError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e)) from e


async def _validate_profile_ref(db, project: Project, config: dict):
    """llm 场景引用环境档案时,档案必须存在且属于本项目"""
    pid = (config or {}).get("llm_env_profile_id")
    if not pid:
        return
    from deeptutor.testlab_backend.models.llm_env_profile import LlmEnvProfile

    try:
        p = await db.get(LlmEnvProfile, UUID(str(pid)))
    except (TypeError, ValueError):
        p = None
    if not p or p.project_id != project.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "引用的 LLM 环境档案不存在")


async def _validate_dataset_ref(db, project: Project, config: dict, category: str = "llm"):
    """场景引用数据集必须属于同一个性能域；未识别旧类别维持原兼容。"""
    dsid = (config or {}).get("dataset_id")
    if not dsid:
        return
    from deeptutor.testlab_backend.models.dataset import Dataset

    try:
        d = await db.get(Dataset, UUID(str(dsid)))
    except (TypeError, ValueError):
        d = None
    if not d or str(d.project_id) != str(project.id):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "引用的数据集不存在或不属于本项目")
    if category in ("llm", "business") and d.module not in {f"perf_{category}", "perf"}:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"数据集不属于{category}性能域，禁止跨域引用")


# ===================================================================== 主页看板

@router.get("/projects/{project_identifier}/perf-overview")
async def get_perf_overview(
    project_identifier: str,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    """主页三模块看板:各类别场景数 / 运行总数 / 运行中 / 最近一次结果 / 最近 5 条运行"""
    project = await _resolve_project(db, project_identifier)
    pid = project.id

    scenario_counts = dict(
        (await db.execute(
            select(PerfScenario.category, func.count())
            .where(PerfScenario.project_id == pid)
            .group_by(PerfScenario.category)
        )).all()
    )
    all_runs = (
        await db.execute(
            select(PerfRun.id, PerfRun.category, PerfRun.config, PerfRun.status)
            .where(PerfRun.project_id == pid)
        )
    ).all()
    recent_rows = (
        await db.execute(
            select(PerfRun)
            .where(PerfRun.project_id == pid)
            .order_by(desc(PerfRun.created_at))
            .limit(60)
        )
    ).scalars().all()

    def _categories(row: Any) -> list[str]:
        """新混合父运行归入其实际选择的模块；历史原子运行保留原类别。"""
        config = getattr(row, "config", None) or {}
        if config.get("scope") == "operation":
            categories = {
                item.get("category") for item in config.get("selected_scenarios") or []
                if item.get("category") in PERF_CATEGORIES
            }
            if not categories:
                children = config.get("scenarios") or (getattr(row, "metrics", None) or {}).get("scenarios") or []
                categories = {
                    child.get("category") for child in children
                    if child.get("category") in PERF_CATEGORIES
                }
            if categories:
                return list(categories)
        return [row.category] if row.category in PERF_CATEGORIES else []

    run_counts = {category: 0 for category in PERF_CATEGORIES}
    running_counts = {category: 0 for category in PERF_CATEGORIES}
    by_cat: dict[str, list[PerfRun]] = {c: [] for c in PERF_CATEGORIES}
    for row in all_runs:
        for category in _categories(row):
            run_counts[category] += 1
            if row.status == "running":
                running_counts[category] += 1
    for r in recent_rows:
        for category in _categories(r):
            by_cat[category].append(r)

    def _brief(r: PerfRun) -> dict[str, Any]:
        m = r.metrics or {}
        return {
            "id": str(r.id),
            "identifier": r.identifier,
            "name": r.name,
            "status": r.status,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "duration_ms": r.duration_ms,
            "rps": m.get("rps"),
            "p95_ms": m.get("p95_ms"),
            "error_rate": m.get("error_rate"),
            "ttft_avg_ms": m.get("ttft_avg_ms"),
            "tokens_per_sec_avg": m.get("tokens_per_sec_avg"),
            "total_requests": m.get("total_requests"),
        }

    modules = {}
    for cat in PERF_CATEGORIES:
        runs = by_cat.get(cat, [])
        finished = [r for r in runs if r.status in ("completed", "failed")]
        modules[cat] = {
            "label": CATEGORY_LABELS[cat],
            "scenario_count": scenario_counts.get(cat, 0),
            "total_runs": run_counts.get(cat, 0),
            "running_count": running_counts.get(cat, 0),
            "last_run": _brief(finished[0]) if finished else None,
            "recent_runs": [_brief(r) for r in runs[:5]],
        }
    return {"modules": modules}


# ===================================================================== 场景 CRUD

@router.get("/projects/{project_identifier}/perf-scenarios")
async def list_scenarios(
    project_identifier: str,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
    category: Optional[str] = None,
    search: Optional[str] = None,
    folder_id: Optional[UUID] = None,
    unfiled: Optional[bool] = None,
):
    project = await _resolve_project(db, project_identifier)
    conds = [PerfScenario.project_id == project.id]
    if category:
        conds.append(PerfScenario.category == category)
    if folder_id:
        conds.append(PerfScenario.folder_id == folder_id)
    elif unfiled:
        conds.append(PerfScenario.folder_id.is_(None))
    if search:
        like = f"%{search}%"
        conds.append(or_(PerfScenario.name.ilike(like), PerfScenario.identifier.ilike(like)))
    rows = (
        await db.execute(
            select(PerfScenario).where(*conds).order_by(
                PerfScenario.sort_order.asc().nulls_last(),
                PerfScenario.created_at.desc(),
                PerfScenario.identifier,
                PerfScenario.id,
            )
        )
    ).scalars().all()
    return {"total": len(rows), "items": [_scenario_out(s) for s in rows]}


@router.put("/projects/{project_identifier}/perf-scenarios/order")
async def reorder_perf_scenarios(
    project_identifier: str,
    payload: ScenarioOrderRequest,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    return await reorder_scenario_group(
        db,
        model=PerfScenario,
        project_identifier=project_identifier,
        items=[item.model_dump(mode="json") for item in payload.items],
        scope="folder",
        folder_id=payload.folder_id,
    )


@router.post("/projects/{project_identifier}/perf-scenarios", status_code=status.HTTP_201_CREATED)
async def create_scenario(
    project_identifier: str,
    payload: ScenarioIn,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    project = await _resolve_project(db, project_identifier)
    _validate_scenario_payload(payload.category, payload.config)
    if payload.folder_id:
        folder = await db.get(Folder, payload.folder_id)
        if not folder or folder.project_id != project.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "目标文件夹不存在")
    await _validate_profile_ref(db, project, payload.config)
    await _validate_dataset_ref(db, project, payload.config, payload.category)
    s = PerfScenario(
        project_id=project.id,
        user_id=current_user_id,
        identifier=await _next_identifier(db, project.id, PerfScenario, "PS"),
        name=payload.name.strip(),
        category=payload.category,
        description=payload.description or None,
        config=payload.config,
        thresholds=payload.thresholds or None,
        folder_id=payload.folder_id or None,
    )
    s.sort_order = await next_scenario_position(db, model=PerfScenario, scene=s)
    db.add(s)
    await db.commit()
    await db.refresh(s)
    s.script_path = await perf_script.write_scenario_script(s, project.identifier)
    await db.commit()
    await db.refresh(s)
    return _scenario_out(s)


async def _get_run(db, project: Project, run_id: UUID) -> PerfRun:
    r = await db.get(PerfRun, run_id)
    if not r or r.project_id != project.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "运行记录不存在")
    return r


@router.patch("/projects/{project_identifier}/perf-scenarios/{scenario_id}")
async def update_scenario(
    project_identifier: str,
    scenario_id: UUID,
    payload: ScenarioPatch,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    project = await _resolve_project(db, project_identifier)
    s = await _get_scenario(db, project, scenario_id)

    new_category = payload.category or s.category
    if payload.config is not None:
        cfg = dict(payload.config)
        # 前端回显的是遮蔽后的 key:提交时若仍为 **** 开头则保留原值
        key = cfg.get("api_key")
        if isinstance(key, str) and key.startswith("****"):
            cfg["api_key"] = (s.config or {}).get("api_key", "")
        _validate_scenario_payload(new_category, cfg)
        await _validate_profile_ref(db, project, cfg)
        await _validate_dataset_ref(db, project, cfg, new_category)
        s.config = cfg
    if payload.name is not None:
        s.name = payload.name.strip()
    if payload.category is not None:
        if payload.category not in PERF_CATEGORIES:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"category 必须为 {PERF_CATEGORIES} 之一")
        s.category = payload.category
    if payload.description is not None:
        s.description = payload.description or None
    if payload.thresholds is not None:
        s.thresholds = payload.thresholds or None
    if (payload.folder_id is not None or payload.folder_id == "") and payload.folder_id != s.folder_id:
        target = payload.folder_id if payload.folder_id else None
        if target:
            folder = await db.get(Folder, target)
            if not folder or folder.project_id != project.id:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "目标文件夹不存在")
        s.folder_id = target
        await db.flush()
        s.sort_order = await next_scenario_position(db, model=PerfScenario, scene=s)
    await db.commit()
    await db.refresh(s)
    s.script_path = await perf_script.write_scenario_script(s, project.identifier)
    await db.commit()
    await db.refresh(s)
    return _scenario_out(s)


@router.delete("/projects/{project_identifier}/perf-scenarios/{scenario_id}")
async def delete_scenario(
    project_identifier: str,
    scenario_id: UUID,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    project = await _resolve_project(db, project_identifier)
    s = await _get_scenario(db, project, scenario_id)
    running = (
        await db.execute(
            select(func.count()).select_from(PerfRun).where(
                PerfRun.scenario_id == s.id, PerfRun.status == "running"
            )
        )
    ).scalar_one()
    if running:
        raise HTTPException(status.HTTP_409_CONFLICT, "该场景有正在执行的压测,请先取消运行")
    perf_script.delete_scenario_script(s.script_path)
    await db.delete(s)
    await db.commit()
    return {"deleted": True, "identifier": s.identifier}


@router.get("/projects/{project_identifier}/perf-scenarios/{scenario_id}/script")
async def get_scenario_script(
    project_identifier: str,
    scenario_id: UUID,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    project = await _resolve_project(db, project_identifier)
    s = await _get_scenario(db, project, scenario_id)
    if not s.script_path:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "该场景尚未生成脚本")
    path = perf_script.script_abspath(s.script_path)
    if not path.exists():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "脚本文件已丢失,请重新保存场景触发再生成")
    # business 类别是 locustfile.py + perf_test.py 套件,目录下全部 .py 一并返回
    files = [
        {"name": p.name, "content": p.read_text(encoding="utf-8")}
        for p in sorted(path.parent.glob("*.py"), key=lambda p: (p.name != perf_script.SCRIPT_NAME, p.name))
    ]
    return {"script_path": s.script_path, "content": path.read_text(encoding="utf-8"), "files": files}


@router.get("/projects/{project_identifier}/perf-scenarios/{scenario_id}/sweep-analysis")
async def get_sweep_analysis(
    project_identifier: str,
    scenario_id: UUID,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
    baseline_run_id: Optional[UUID] = None,
):
    """sweep 扫荡拐点分析:三选一规则找拐点,产出拐点并发 N / 峰值 tokens/s / 生产水位 0.7N"""
    project = await _resolve_project(db, project_identifier)
    s = await _get_scenario(db, project, scenario_id)
    result = await _load_scenario_sweep(db, project, s, baseline_run_id)
    result["scenario"] = {"id": str(s.id), "identifier": s.identifier, "name": s.name}
    return result


@router.post("/projects/{project_identifier}/perf-scenarios/{scenario_id}/sweep-backfill-hold",
             status_code=status.HTTP_201_CREATED)
async def sweep_backfill_hold(
    project_identifier: str,
    scenario_id: UUID,
    payload: BackfillHoldIn,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    """一键驻点回填:按拐点 ×0.7 生成生产水位场景(时长默认 1800s,error_rate_max 0.5)"""
    project = await _resolve_project(db, project_identifier)
    s = await _get_scenario(db, project, scenario_id)
    result = await _load_scenario_sweep(db, project, s, payload.baseline_run_id)
    if not result["found"]:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "未检测到拐点——当前扫档未触顶,请上调最高档重新执行 sweep 后再回填",
        )

    cfg = dict(s.config or {})
    cfg["concurrency"] = result["waterline_concurrency"]
    cfg["duration_seconds"] = payload.duration_seconds
    _validate_scenario_payload(s.category, cfg)

    thresholds = dict(s.thresholds or {})
    thresholds.setdefault("error_rate_max", 0.5)
    if payload.baseline_run_id:
        base = await _get_run(db, project, payload.baseline_run_id)
        base_ttft_avg = (base.metrics or {}).get("ttft_avg_ms")
        if base_ttft_avg:
            thresholds.setdefault("ttft_ms_max", round(float(base_ttft_avg) * 1.5, 1))

    knee_row = next((t for t in result["tiers"] if t["concurrency"] == result["knee_concurrency"]), {})
    hold = PerfScenario(
        project_id=project.id,
        user_id=current_user_id,
        identifier=await _next_identifier(db, project.id, PerfScenario, "PS"),
        name=f"{s.name} · 驻点@并发{result['waterline_concurrency']}",
        category=s.category,
        description=(
            f"由 {s.identifier} 扫荡自动回填:拐点并发 {result['knee_concurrency']}"
            f"({knee_row.get('identifier') or '-'})×0.7 = 生产水位并发 {result['waterline_concurrency']};"
            f"时长 {payload.duration_seconds}s 长稳验证,取数剔除前 5 分钟爬坡段"
        ),
        config=cfg,
        thresholds=thresholds,
    )
    db.add(hold)
    await db.commit()
    await db.refresh(hold)
    hold.script_path = await perf_script.write_scenario_script(hold, project.identifier)
    await db.commit()
    await db.refresh(hold)
    return _scenario_out(hold)


# ===================================================================== 执行与运行记录

@router.post("/projects/{project_identifier}/perf-runs", status_code=status.HTTP_201_CREATED)
async def create_run(
    project_identifier: str,
    payload: RunCreate,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    project = await _resolve_project(db, project_identifier)
    if payload.worker_id is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "执行前必须选择压测机")
    from deeptutor.testlab_backend.services.perf_workers import resolve_worker
    worker = await resolve_worker(db, project, payload.worker_id, lock=True)
    scenario = await _get_scenario(db, project, payload.scenario_id)
    from deeptutor.testlab_backend.services import perf_capacity
    if perf_capacity.is_capacity(scenario.config) and not payload.confirm_model_requests:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "产能极限场景需要本次明确确认后才允许推送并发出真实模型请求")
    if not perf_capacity.is_capacity(scenario.config) and (scenario.config or {}).get("engine") == perf_capacity.ENGINE:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "产能引擎仅允许大模型类别")

    running = (
        await db.execute(
            select(func.count()).select_from(PerfRun).where(PerfRun.status == "running")
        )
    ).scalar_one()
    if running >= 3:
        raise HTTPException(status.HTTP_409_CONFLICT, "已有 3 个压测在运行,请等待完成或先取消")

    try:
        result, _ = await perf_runner.start_runs(db, project, [scenario], worker=worker)
    except perf_runner.PerfConfigError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    except perf_ssh.RemoteExecutionError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    run = await _get_run(db, project, UUID(result["run_id"]))
    return {**_run_out(run), "scope": "operation", "run_id": result["run_id"]}


@router.post("/projects/{project_identifier}/perf-runs/batch", status_code=status.HTTP_201_CREATED)
async def create_runs_batch(
    project_identifier: str,
    payload: BatchRunCreate,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    """批量启动多个场景:共享一个 group_id,报告页按组聚合为一条运行记录"""
    project = await _resolve_project(db, project_identifier)
    if payload.worker_id is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "执行前必须选择压测机")
    from deeptutor.testlab_backend.services.perf_workers import resolve_worker
    worker = await resolve_worker(db, project, payload.worker_id, lock=True)
    scenarios = []
    for sid in payload.scenario_ids:
        scenarios.append(await _get_scenario(db, project, sid))
    if any((scenario.config or {}).get("engine") == "capacity_framework" for scenario in scenarios):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "产能框架请单独执行并在运行按钮中确认本批模型请求，不支持混入批量执行")

    try:
        result, _ = await perf_runner.start_runs(db, project, scenarios, worker=worker)
    except perf_runner.PerfConfigError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    except perf_ssh.RemoteExecutionError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    run = await _get_run(db, project, UUID(result["run_id"]))
    item = {**_run_out(run), "scope": "operation", "run_id": result["run_id"]}
    return {"group_id": result["run_id"], "run_id": result["run_id"], "total": len(scenarios),
            "scenario_count": len(scenarios), "items": [item], "run": item}


def _derive_group_status(runs: list[PerfRun]) -> str:
    """组的展示状态:全部完成 completed;有运行/排队 running;有失败/错误 failed;已取消 cancelled"""
    sts = {r.status for r in runs}
    if sts <= {"completed"}:
        return "completed"
    if sts & {"running", "pending"}:
        return "running"
    if sts & {"failed", "error"}:
        return "failed"
    if sts <= {"cancelled", "completed"}:
        return "cancelled"
    return "completed"


def _group_entry(project_identifier: str, gid: str, runs: list[PerfRun]) -> dict[str, Any]:
    """把同组 runs 合并成一条列表记录;children 保留各场景 run 供弹窗展开"""
    runs_sorted = sorted(runs, key=lambda x: x.created_at or x.started_at or x.id.bytes)
    first = runs_sorted[0]
    total = len(runs_sorted)
    completed = sum(1 for r in runs_sorted if r.status == "completed")
    failed = sum(1 for r in runs_sorted if r.status in ("failed", "error"))
    skipped = sum(1 for r in runs_sorted if r.status == "cancelled")
    running = sum(1 for r in runs_sorted if r.status == "running")
    pending = sum(1 for r in runs_sorted if r.status == "pending")

    children: list[dict[str, Any]] = []
    for r in runs_sorted:
        item = _run_out(r)
        item["live"] = _live_snapshot(r)
        item["has_report"] = r.status not in {"running", "pending"}
        children.append(item)

    dur_ms = [r.duration_ms for r in runs_sorted if r.duration_ms]
    created = max((r.created_at for r in runs_sorted if r.created_at), default=None)
    name = first.name
    if total > 1:
        # 去掉单条 run 的时间戳后缀,组成组名
        base = re.sub(r"\s*·\s*\d{2}-\d{2} \d{2}:\d{2}:\d{2}\s*$", "", first.name)
        name = f"{base} 等 {total} 个场景 · 批量执行"
    has_any_report = all(c["has_report"] for c in children)
    return {
        "id": f"group-{gid}",
        "group_id": gid,
        "identifier": first.identifier + (f" 等 {total} 条" if total > 1 else ""),
        "name": name,
        "category": first.category,
        "category_label": CATEGORY_LABELS.get(first.category, first.category),
        "status": _derive_group_status(runs_sorted),
        "scenario_id": first.scenario_id and str(first.scenario_id),
        "is_group": True,
        "total": total,
        "completed": completed,
        "failed": failed,
        "skipped": skipped,
        "running": running,
        "pending": pending,
        "duration_ms": max(dur_ms) if dur_ms else None,
        "created_at": created.isoformat() if created else None,
        "children": children,
        "has_report": has_any_report,
        "error_message": next((r.error_message for r in runs_sorted if r.error_message), None),
    }


@router.get("/projects/{project_identifier}/perf-runs")
async def list_runs(
    project_identifier: str,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
    category: Optional[str] = None,
    status_filter: Optional[str] = Query(None, alias="status"),
    search: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
):
    project = await _resolve_project(db, project_identifier)
    conds = [PerfRun.project_id == project.id]
    if category and category not in {"llm", "business"}:
        conds.append(PerfRun.category == category)
    if status_filter:
        conds.append(PerfRun.status == status_filter)
    if search:
        like = f"%{search}%"
        conds.append(or_(PerfRun.name.ilike(like), PerfRun.identifier.ilike(like)))

    # 拉满全部符合的记录后在内存中按 group_id 聚合(报告页条数常远小于单 run 总数,
    # 分页大小按"聚合后的记录"计,避免一页塞满同组 child)
    rows = (
        await db.execute(
            select(PerfRun)
            .where(*conds)
            .order_by(desc(func.coalesce(PerfRun.created_at, PerfRun.started_at)))
            .limit(2000)
        )
    ).scalars().all()

    grouped: dict[str, list[PerfRun]] = {}
    ungrouped: list[PerfRun] = []
    for r in rows:
        if r.group_id:
            grouped.setdefault(r.group_id, []).append(r)
        else:
            ungrouped.append(r)

    if category in {"llm", "business"}:
        from deeptutor.testlab_backend.services.perf_domains import run_domains
        grouped = {gid: members for gid, members in grouped.items()
                   if category in run_domains(members[0])}
        ungrouped = [row for row in ungrouped if category in run_domains(row)]
    entries: list[dict[str, Any]] = []
    for gid, runs in grouped.items():
        entries.append(_group_entry(project.identifier, gid, runs))
    for r in ungrouped:
        item = _run_out(r)
        item["live"] = _live_snapshot(r)
        item["has_report"] = r.status not in {"running", "pending"}
        item["is_group"] = False
        item["total"] = 1
        item["children"] = [dict(item, live=None)]
        entries.append(item)

    def _entry_ts(e: dict[str, Any]) -> str:
        return e.get("created_at") or ""

    entries.sort(key=_entry_ts, reverse=True)
    total = len(entries)
    slice_ = entries[(page - 1) * page_size: page * page_size]
    return {"total": total, "page": page, "page_size": page_size, "items": slice_}


@router.get("/projects/{project_identifier}/perf-runs/{run_id}")
async def get_run(
    project_identifier: str,
    run_id: UUID,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    project = await _resolve_project(db, project_identifier)
    r = await _get_run(db, project, run_id)
    item = _run_out(r)
    item["live"] = _live_snapshot(r)
    item["has_report"] = r.status not in {"running", "pending"}
    return item


@router.get("/projects/{project_identifier}/perf-runs/{run_id}/report")
async def get_run_report(
    project_identifier: str,
    run_id: str,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
    download: bool = False,
    format: str = Query("html", pattern="^(html|markdown|json|csv)$", description="报告导出格式"),
):
    """查看离线 HTML，或导出同一快照的 HTML / Markdown / JSON / 19 项 CSV。

    group-<UUID> 是批量报告页公开使用的父记录；单记录路径保持兼容。
    补建只格式化已保存的结果，绝不触发压测或模型请求。
    """
    from deeptutor.testlab_backend.services import perf_capacity, perf_report_artifacts
    project = await _resolve_project(db, project_identifier)
    if run_id.startswith("group-"):
        try:
            gid = str(UUID(run_id.removeprefix("group-")))
        except ValueError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "批量运行记录不存在") from exc
        children = list((await db.execute(select(PerfRun).where(
            PerfRun.project_id == project.id, PerfRun.group_id == gid,
        ).order_by(PerfRun.created_at.asc()))).scalars().all())
        if not children:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "批量运行记录不存在")
        r = next((child for child in children if (child.config or {}).get("scope") == "operation"), None)
        if r is None:
            # Legacy atomic batches have no persisted parent row. Build a read-only
            # view for the report URL; never add an ORM object to the session or
            # invent an aggregate measurement from child summaries.
            child_docs = [{
                "identifier": child.identifier, "name": child.name, "category": child.category,
                "scenario_identifier": (child.config or {}).get("scenario_identifier"),
                "metrics": child.metrics or {}, "status": child.status,
                "config": child.config or {},
            } for child in children]
            r = SimpleNamespace(
                id=f"group-{gid}", group_id=gid, project_id=project.id,
                identifier=f"PFR-BATCH-{gid[:8]}", name=f"批量执行 · {len(children)} 个场景",
                category=children[0].category, status="completed", scenario_id=None,
                config={"scope": "operation", "scenarios": child_docs, "_report_view_only": True},
                metrics={}, report_path=None, duration_ms=max((c.duration_ms or 0) for c in children) or None,
                failure_reasons=[], error_message=next((c.error_message for c in children if c.error_message), None),
                started_at=None, finished_at=None, created_at=None,
            )
        active = any(child.status in {"running", "pending"} for child in children)
        has_capacity = any(perf_capacity.is_capacity(child.config or {}) for child in children)
    else:
        try:
            r = await _get_run(db, project, UUID(run_id))
        except ValueError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "运行记录不存在") from exc
        active = r.status in {"running", "pending"}
        saved_children = (r.config or {}).get("scenarios") or (r.metrics or {}).get("scenarios") or []
        has_capacity = any(perf_capacity.is_capacity(child.get("config") or {}) for child in saved_children) or perf_capacity.is_capacity(r.config or {})
    if active:
        raise HTTPException(status.HTTP_409_CONFLICT, "运行尚未结束；测试报告在执行收尾时生成")
    children = (r.config or {}).get("scenarios") or (r.metrics or {}).get("scenarios") or []
    if has_capacity:
        published = await asyncio.to_thread(perf_capacity.publish_source_report, r, project.identifier, children)
        source = perf_report_artifacts.report_dir_for(r, project.identifier)
        if published and (source / perf_report_artifacts.REPORT_FORMATS[format][0]).is_file():
            path = source / perf_report_artifacts.REPORT_FORMATS[format][0]
            content = await asyncio.to_thread(path.read_bytes)
            media = perf_report_artifacts.REPORT_FORMATS[format][1]
        else:
            raise HTTPException(status.HTTP_404_NOT_FOUND,
                                "该次容量扫描缺少源报告或所选导出文件；请检查证据回收，不以摘要替代原始测量")
    else:
        scenario = await db.get(PerfScenario, r.scenario_id) if r.scenario_id else None
        selected = (r.config or {}).get("selected_scenarios") or []
        snapshot = {
            "name": scenario.name if scenario else next((item.get("name") for item in children if isinstance(item, dict)), r.name),
            "identifier": scenario.identifier if scenario else next((item.get("scenario_identifier") for item in children if isinstance(item, dict)), ""),
            "config": (scenario.config if scenario else next((item.get("config") for item in selected if isinstance(item, dict)), r.config)) or {},
        }
        try:
            content, media, _, _ = await asyncio.to_thread(
                perf_report_artifacts.stored_or_backfilled_report,
                r, snapshot, project.identifier, format,
            )
        except (OSError, TypeError, ValueError, RuntimeError) as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                f"无法从该运行快照补建测试报告: {exc}") from exc
    filename = f"{r.identifier}-性能报告.{perf_report_artifacts.REPORT_FORMATS[format][2]}"
    headers = {"Content-Disposition": perf_report_artifacts.safe_download_name(filename)} if download else {}
    return Response(content=content, media_type=media, headers=headers)


@router.post("/projects/{project_identifier}/perf-runs/{run_id}/cancel")
async def cancel_run(
    project_identifier: str,
    run_id: UUID,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    project = await _resolve_project(db, project_identifier)
    r = await _get_run(db, project, run_id)
    if r.status != "running":
        raise HTTPException(status.HTTP_409_CONFLICT, "该运行已结束,无法取消")
    if (r.config or {}).get("scope") == "operation":
        from deeptutor.testlab_backend.services.test_execution_aggregation import cancel, wait
        cancelled = await cancel(str(r.id))
        await wait(str(r.id))
    else:
        cancelled = await perf_runner.cancel_run(str(r.id))
    await db.refresh(r)
    return {"cancelled": bool(cancelled), "identifier": r.identifier, "status": r.status}


@router.delete("/projects/{project_identifier}/perf-runs/{run_id}")
async def delete_run(
    project_identifier: str,
    run_id: UUID,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    project = await _resolve_project(db, project_identifier)
    r = await _get_run(db, project, run_id)
    if r.status == "running":
        raise HTTPException(status.HTTP_409_CONFLICT, "运行中的记录禁止删除,请先取消")
    import shutil

    from deeptutor.testlab_backend.services.allure_report import resolve_report_file, run_results_dir

    report_file = resolve_report_file(r.report_path, "perftest") if r.report_path else None
    report_dir = report_file.parent if report_file else None
    await db.delete(r)
    await db.commit()
    # 磁盘清理失败不影响记录已删除的事实
    shutil.rmtree(run_results_dir(project.identifier, r.identifier, "perftest"), ignore_errors=True)
    if report_dir:
        shutil.rmtree(report_dir, ignore_errors=True)
    perf_report.delete_run_report(project.identifier, r.identifier)
    return {"deleted": True, "identifier": r.identifier}
