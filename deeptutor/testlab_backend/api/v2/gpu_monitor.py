"""GPU 监控 API 路由

提供监控配置管理和数据查询接口。
"""

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select, desc

from deeptutor.testlab_backend.api.deps import CurrentUserIdDep, DbSessionDep
from deeptutor.testlab_backend.api.v2.perf_tests import _resolve_project
from deeptutor.testlab_backend.models.gpu_monitor import GPUMonitorConfig, GPUMonitorSnapshot
from deeptutor.testlab_backend.models.perf_test import PerfRun
from deeptutor.testlab_backend.services.gpustack_monitor import GPUstackMonitor, set_monitor, get_monitor

router = APIRouter()


# ========== 配置管理 ==========

async def _assert_run_domain(db, project, run_id: UUID, category: Optional[str]) -> None:
    if category not in {None, "llm", "business"}:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "非法性能监控类别")
    if not category:
        return
    run = await db.get(PerfRun, run_id)
    from deeptutor.testlab_backend.services.perf_domains import run_domains
    if not run or run.project_id != project.id or category not in run_domains(run):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "该运行不属于当前性能域")


class MonitorConfigCreate(BaseModel):
    """创建监控配置请求"""
    name: Optional[str] = Field(None, max_length=100, description="配置名称")
    api_base_url: str = Field(..., max_length=500, description="GPUstack API 地址")
    api_key: Optional[str] = Field(None, max_length=500, description="API 密钥")
    collection_interval: int = Field(5, ge=1, le=60, description="采集间隔（秒）")
    description: Optional[str] = Field(None, max_length=500, description="配置说明")
    category: Optional[str] = None


class MonitorConfigUpdate(BaseModel):
    """更新监控配置请求"""
    name: Optional[str] = Field(None, max_length=100)
    api_base_url: Optional[str] = Field(None, max_length=500)
    api_key: Optional[str] = Field(None, max_length=500)
    collection_interval: Optional[int] = Field(None, ge=1, le=60)
    enabled: Optional[bool] = None
    description: Optional[str] = Field(None, max_length=500)
    category: Optional[str] = None


class MonitorConfigResponse(BaseModel):
    """监控配置响应"""
    id: str
    project_id: str
    name: Optional[str]
    api_base_url: str
    collection_interval: int
    enabled: bool
    description: Optional[str]
    created_at: str
    updated_at: str
    category: Optional[str] = None

    class Config:
        from_attributes = True


@router.get("/projects/{project_identifier}/gpu-monitor/configs")
async def list_monitor_configs(
    project_identifier: str,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
    category: Optional[str] = None,
):
    """列出项目的所有监控配置"""
    project = await _resolve_project(db, project_identifier)
    
    result = await db.execute(
        select(GPUMonitorConfig)
        .where(GPUMonitorConfig.project_id == project.id)
        .order_by(desc(GPUMonitorConfig.created_at))
    )
    configs = result.scalars().all()
    if category:
        if category not in {"llm", "business"}:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "非法性能监控类别")
        configs = [config for config in configs if config.category == category]

    return {
        "total": len(configs),
        "items": [
            {
                "id": str(c.id),
                "project_id": str(c.project_id),
                "name": c.name,
                "api_base_url": c.api_base_url,
                "collection_interval": c.collection_interval,
                "enabled": c.enabled,
                "description": c.description,
                "category": c.category,
                "created_at": c.created_at.isoformat() if c.created_at else None,
                "updated_at": c.updated_at.isoformat() if c.updated_at else None,
            }
            for c in configs
        ],
    }


@router.post(
    "/projects/{project_identifier}/gpu-monitor/configs",
    status_code=status.HTTP_201_CREATED,
)
async def create_monitor_config(
    project_identifier: str,
    payload: MonitorConfigCreate,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    """创建监控配置"""
    project = await _resolve_project(db, project_identifier)
    if payload.category not in {None, "llm", "business"}:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "非法性能监控类别")

    config = GPUMonitorConfig(
        project_id=project.id,
        name=payload.name,
        api_base_url=payload.api_base_url,
        api_key=payload.api_key,
        collection_interval=payload.collection_interval,
        description=payload.description,
        category=payload.category,
        enabled=True,
    )

    db.add(config)
    await db.commit()
    await db.refresh(config)

    return {
        "id": str(config.id),
        "project_id": str(config.project_id),
        "name": config.name,
        "api_base_url": config.api_base_url,
        "collection_interval": config.collection_interval,
        "enabled": config.enabled,
        "description": config.description,
        "category": config.category,
        "created_at": config.created_at.isoformat() if config.created_at else None,
        "updated_at": config.updated_at.isoformat() if config.updated_at else None,
    }


@router.patch("/projects/{project_identifier}/gpu-monitor/configs/{config_id}")
async def update_monitor_config(
    project_identifier: str,
    config_id: UUID,
    payload: MonitorConfigUpdate,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    """更新监控配置"""
    project = await _resolve_project(db, project_identifier)

    result = await db.execute(
        select(GPUMonitorConfig)
        .where(
            GPUMonitorConfig.id == config_id,
            GPUMonitorConfig.project_id == project.id,
        )
    )
    config = result.scalar_one_or_none()

    if not config:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "配置不存在")

    # Existing rows retain NULL. New rows cannot switch their category while
    # already associated with active collection.
    if payload.category is not None and payload.category not in {"llm", "business"}:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "非法性能监控类别")
    # 更新字段
    for field_name, value in payload.model_dump(exclude_unset=True).items():
        if value is not None:
            setattr(config, field_name, value)

    await db.commit()
    await db.refresh(config)

    return {
        "id": str(config.id),
        "project_id": str(config.project_id),
        "name": config.name,
        "api_base_url": config.api_base_url,
        "collection_interval": config.collection_interval,
        "enabled": config.enabled,
        "description": config.description,
        "category": config.category,
        "created_at": config.created_at.isoformat() if config.created_at else None,
        "updated_at": config.updated_at.isoformat() if config.updated_at else None,
    }


@router.delete("/projects/{project_identifier}/gpu-monitor/configs/{config_id}")
async def delete_monitor_config(
    project_identifier: str,
    config_id: UUID,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    """删除监控配置"""
    project = await _resolve_project(db, project_identifier)

    result = await db.execute(
        select(GPUMonitorConfig)
        .where(
            GPUMonitorConfig.id == config_id,
            GPUMonitorConfig.project_id == project.id,
        )
    )
    config = result.scalar_one_or_none()

    if not config:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "配置不存在")

    await db.delete(config)
    await db.commit()

    return {"deleted": True, "id": str(config_id)}


# ========== 监控数据查询 ==========


@router.get("/projects/{project_identifier}/gpu-monitor/snapshots")
async def list_monitor_snapshots(
    project_identifier: str,
    perf_run_id: UUID,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
    limit: int = 100,
    category: Optional[str] = None,
):
    """查询性能测试运行的 GPU 监控快照"""
    project = await _resolve_project(db, project_identifier)
    await _assert_run_domain(db, project, perf_run_id, category)

    result = await db.execute(
        select(GPUMonitorSnapshot)
        .where(
            GPUMonitorSnapshot.perf_run_id == perf_run_id,
        )
        .order_by(GPUMonitorSnapshot.snapshot_time)
        .limit(limit)
    )
    snapshots = result.scalars().all()

    return {
        "total": len(snapshots),
        "items": [
            {
                "id": str(s.id),
                "perf_run_id": str(s.perf_run_id),
                "snapshot_time": s.snapshot_time,
                "gpu_metrics": s.gpu_metrics,
                "model_metrics": s.model_metrics,
                "cluster_summary": s.cluster_summary,
            }
            for s in snapshots
        ],
    }


@router.get("/projects/{project_identifier}/gpu-monitor/report/{perf_run_id}")
async def get_monitor_report(
    project_identifier: str,
    perf_run_id: UUID,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
    category: Optional[str] = None,
):
    """获取性能测试运行的 GPU 监控报告数据"""
    project = await _resolve_project(db, project_identifier)
    await _assert_run_domain(db, project, perf_run_id, category)

    result = await db.execute(
        select(GPUMonitorSnapshot)
        .where(
            GPUMonitorSnapshot.perf_run_id == perf_run_id,
        )
        .order_by(GPUMonitorSnapshot.snapshot_time)
    )
    snapshots = result.scalars().all()

    if not snapshots:
        return {"error": "无监控数据", "snapshots": []}

    # 聚合统计
    gpu_stats = _aggregate_gpu_stats(snapshots)
    model_stats = _aggregate_model_stats(snapshots)

    return {
        "collection_period": {
            "start_time": snapshots[0].snapshot_time,
            "end_time": snapshots[-1].snapshot_time,
            "duration_seconds": snapshots[-1].snapshot_time - snapshots[0].snapshot_time,
            "total_snapshots": len(snapshots),
        },
        "gpu_statistics": gpu_stats,
        "model_statistics": model_stats,
        "cluster_summary": snapshots[-1].cluster_summary if snapshots else {},
        "snapshots": [
            {
                "timestamp": s.snapshot_time,
                "gpu_count": len(s.gpu_metrics),
                "model_count": len(s.model_metrics),
            }
            for s in snapshots
        ],
    }


def _aggregate_gpu_stats(snapshots: list[GPUMonitorSnapshot]) -> dict:
    """聚合 GPU 统计信息"""
    if not snapshots:
        return {}

    # 按 GPU ID 分组
    gpu_data: dict[str, list] = {}
    for snapshot in snapshots:
        for gpu in snapshot.gpu_metrics:
            gpu_id = gpu.get("gpu_id", "unknown")
            if gpu_id not in gpu_data:
                gpu_data[gpu_id] = []
            gpu_data[gpu_id].append(gpu)

    stats = {}
    for gpu_id, metrics in gpu_data.items():
        utilizations = [m.get("utilization", 0) for m in metrics]
        memory_utils = [m.get("memory_utilization", 0) for m in metrics]
        temps = [m.get("temperature", 0) for m in metrics]

        stats[gpu_id] = {
            "utilization_avg": sum(utilizations) / len(utilizations) if utilizations else 0,
            "utilization_max": max(utilizations) if utilizations else 0,
            "memory_utilization_avg": sum(memory_utils) / len(memory_utils) if memory_utils else 0,
            "memory_utilization_max": max(memory_utils) if memory_utils else 0,
            "temperature_avg": sum(temps) / len(temps) if temps else 0,
            "temperature_max": max(temps) if temps else 0,
        }

    return stats


def _aggregate_model_stats(snapshots: list[GPUMonitorSnapshot]) -> dict:
    """聚合模型统计信息"""
    if not snapshots:
        return {}

    # 按模型名分组
    model_data: dict[str, list] = {}
    for snapshot in snapshots:
        for model in snapshot.model_metrics:
            model_name = model.get("model_name", "unknown")
            if model_name not in model_data:
                model_data[model_name] = []
            model_data[model_name].append(model)

    stats = {}
    for model_name, metrics in model_data.items():
        rpms = [m.get("requests_per_minute", 0) for m in metrics]
        tgrs = [m.get("token_generation_rate", 0) for m in metrics]
        ttft_p95s = [m.get("ttft_p95_ms") for m in metrics if m.get("ttft_p95_ms")]
        tpots = [m.get("tpot_ms") for m in metrics if m.get("tpot_ms")]
        kv_utils = [m.get("kv_cache_utilization") for m in metrics if m.get("kv_cache_utilization")]

        stats[model_name] = {
            "requests_per_minute_avg": sum(rpms) / len(rpms) if rpms else 0,
            "requests_per_minute_max": max(rpms) if rpms else 0,
            "token_generation_rate_avg": sum(tgrs) / len(tgrs) if tgrs else 0,
            "ttft_p95_avg": sum(ttft_p95s) / len(ttft_p95s) if ttft_p95s else None,
            "tpot_avg": sum(tpots) / len(tpots) if tpots else None,
            "kv_cache_utilization_avg": sum(kv_utils) / len(kv_utils) if kv_utils else None,
        }

    return stats


# ========== 监控控制 ==========


class StartMonitorRequest(BaseModel):
    """启动监控请求"""
    config_id: UUID = Field(..., description="监控配置 ID")


@router.post("/projects/{project_identifier}/gpu-monitor/start")
async def start_monitoring(
    project_identifier: str,
    payload: StartMonitorRequest,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    """启动 GPU 监控采集"""
    project = await _resolve_project(db, project_identifier)

    # 获取配置
    result = await db.execute(
        select(GPUMonitorConfig)
        .where(
            GPUMonitorConfig.id == payload.config_id,
            GPUMonitorConfig.project_id == project.id,
        )
    )
    config = result.scalar_one_or_none()

    if not config:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "配置不存在")

    if not config.enabled:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "监控配置已禁用")

    # 创建监控实例并启动
    monitor = GPUstackMonitor(
        api_base_url=config.api_base_url,
        api_key=config.api_key,
        collection_interval=config.collection_interval,
    )

    await monitor.start()
    monitor.perf_category = config.category
    set_monitor(monitor)

    return {
        "status": "started",
        "config_id": str(config.id),
        "api_base_url": config.api_base_url,
        "collection_interval": config.collection_interval,
    }


@router.post("/projects/{project_identifier}/gpu-monitor/stop")
async def stop_monitoring(
    project_identifier: str,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    """停止 GPU 监控采集"""
    monitor = get_monitor()
    if not monitor:
        return {"status": "not_running"}

    await monitor.stop()
    set_monitor(None)

    return {"status": "stopped", "snapshots_collected": len(monitor.get_snapshots())}


@router.get("/projects/{project_identifier}/gpu-monitor/status")
async def get_monitoring_status(
    project_identifier: str,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
    category: Optional[str] = None,
):
    """获取监控状态"""
    monitor = get_monitor()
    if category and getattr(monitor, "perf_category", None) != category:
        return {"status": "not_running", "snapshots_count": 0}

    if not monitor:
        return {"status": "not_running", "snapshots_count": 0}

    latest = monitor.get_latest_snapshot()
    return {
        "status": "running",
        "snapshots_count": len(monitor.get_snapshots()),
        "latest_snapshot_time": latest.timestamp if latest else None,
        "collection_interval": monitor.collection_interval,
    }
