"""GPUstack 监控数据采集服务

从 GPUstack API 采集 GPU 资源和模型推理性能指标，
支持压测期间实时采集和报告生成。
"""

import asyncio
import logging
import time
from datetime import datetime
from typing import Any, Optional
from dataclasses import dataclass, field

import httpx

logger = logging.getLogger(__name__)


@dataclass
class GPUMetric:
    """单个 GPU 的监控指标"""
    gpu_id: str
    utilization: float  # GPU 利用率 (%)
    memory_utilization: float  # 显存使用率 (%)
    memory_used_mb: float  # 显存使用量 (MB)
    memory_total_mb: float  # 显存总量 (MB)
    temperature: float  # 温度 (°C)
    power_w: Optional[float] = None  # 功耗 (W)
    timestamp: float = field(default_factory=time.time)


@dataclass
class ModelMetric:
    """模型推理性能指标"""
    model_name: str
    requests_per_minute: float  # 每分钟请求数
    active_requests: int  # 当前处理请求数
    queued_requests: int  # 排队请求数
    token_generation_rate: float  # Token 生成速率 (tokens/s)
    ttft_p50_ms: Optional[float] = None  # 首 Token 延迟 P50 (ms)
    ttft_p95_ms: Optional[float] = None  # 首 Token 延迟 P95 (ms)
    ttft_p99_ms: Optional[float] = None  # 首 Token 延迟 P99 (ms)
    itl_avg_ms: Optional[float] = None  # Token 间隔延迟平均 (ms)
    tpot_ms: Optional[float] = None  # 单 Token 生成耗时 (ms)
    kv_cache_utilization: Optional[float] = None  # KV 缓存使用率 (%)
    kv_cache_hit_rate: Optional[float] = None  # KV 缓存命中率 (%)
    timestamp: float = field(default_factory=time.time)


@dataclass
class GPUstackSnapshot:
    """GPUstack 监控快照（一次采集的完整数据）"""
    timestamp: float
    gpu_metrics: list[GPUMetric]
    model_metrics: list[ModelMetric]
    cluster_summary: dict[str, Any] = field(default_factory=dict)


class GPUstackMonitor:
    """GPUstack 监控采集器"""

    def __init__(
        self,
        api_base_url: str,
        api_key: Optional[str] = None,
        collection_interval: float = 5.0,
    ):
        """
        Args:
            api_base_url: GPUstack API 地址 (如 http://10.99.135.249:8080)
            api_key: API 密钥（可选）
            collection_interval: 采集间隔（秒）
        """
        self.api_base_url = api_base_url.rstrip("/")
        self.api_key = api_key
        self.collection_interval = collection_interval
        self._client: Optional[httpx.AsyncClient] = None
        self._snapshots: list[GPUstackSnapshot] = []
        self._collecting = False
        self._collect_task: Optional[asyncio.Task] = None

    async def start(self):
        """启动监控采集

        认证策略(按 api_key 字段形态自动选择):
          - 形如 "username:password" → HTTP Basic Auth(GPUStack 用户凭证)
          - 其它非空字符串               → Bearer Token(GPUStack API Key)
          - 空/None                      → 不鉴权(仅限关闭鉴权的内部部署)
        """
        if self._collecting:
            logger.warning("GPUstack 监控采集已在运行中")
            return

        auth = None
        headers: dict[str, str] = {}
        if self.api_key:
            if ":" in self.api_key and " " not in self.api_key:
                user, _, pw = self.api_key.partition(":")
                auth = httpx.BasicAuth(user, pw)
            else:
                headers["Authorization"] = f"Bearer {self.api_key}"

        self._client = httpx.AsyncClient(
            base_url=self.api_base_url,
            timeout=10.0,
            auth=auth,
            headers=headers,
        )

        self._collecting = True
        self._collect_task = asyncio.create_task(self._collection_loop())
        logger.info(f"GPUstack 监控采集已启动: {self.api_base_url}")

    async def stop(self):
        """停止监控采集"""
        if not self._collecting:
            return

        self._collecting = False
        if self._collect_task:
            self._collect_task.cancel()
            try:
                await self._collect_task
            except asyncio.CancelledError:
                pass

        if self._client:
            await self._client.aclose()
            self._client = None

        logger.info(f"GPUstack 监控采集已停止，共采集 {len(self._snapshots)} 个快照")

    async def _collection_loop(self):
        """采集循环"""
        while self._collecting:
            try:
                snapshot = await self._collect_snapshot()
                if snapshot:
                    self._snapshots.append(snapshot)
                    logger.debug(
                        f"采集快照: {len(snapshot.gpu_metrics)} GPUs, "
                        f"{len(snapshot.model_metrics)} Models"
                    )
            except Exception as e:
                logger.error(f"采集 GPUstack 数据失败: {e}")

            await asyncio.sleep(self.collection_interval)

    async def _collect_snapshot(self) -> Optional[GPUstackSnapshot]:
        """采集一次快照"""
        if not self._client:
            return None

        try:
            # 并发采集 GPU 和模型数据
            gpu_task = self._fetch_gpu_metrics()
            model_task = self._fetch_model_metrics()
            cluster_task = self._fetch_cluster_summary()

            gpu_metrics, model_metrics, cluster_summary = await asyncio.gather(
                gpu_task, model_task, cluster_task, return_exceptions=True
            )

            # 处理异常
            if isinstance(gpu_metrics, Exception):
                logger.error(f"GPU 指标采集失败: {gpu_metrics}")
                gpu_metrics = []
            if isinstance(model_metrics, Exception):
                logger.error(f"模型指标采集失败: {model_metrics}")
                model_metrics = []
            if isinstance(cluster_summary, Exception):
                logger.error(f"集群摘要采集失败: {cluster_summary}")
                cluster_summary = {}

            return GPUstackSnapshot(
                timestamp=time.time(),
                gpu_metrics=gpu_metrics,
                model_metrics=model_metrics,
                cluster_summary=cluster_summary,
            )

        except Exception as e:
            logger.error(f"采集快照失败: {e}")
            return None

    async def _fetch_gpu_metrics(self) -> list[GPUMetric]:
        """采集 GPU 资源指标

        GPUStack v2.2.1 API:
          GET /v2/gpu-devices → { items: [{ id, name, uuid, utilization, memory: {used_mib, total_mib},
                                            temperature, power, status, worker_id, ... }] }
        兼容旧形态 { gpus: [...] } 与直接返回列表;字段名做宽松映射。
        """
        response = await self._client.get("/v2/gpu-devices")
        response.raise_for_status()
        payload = response.json()
        logger.debug("gpu-devices payload top: %s", list(payload.keys()) if isinstance(payload, dict) else type(payload).__name__)

        if isinstance(payload, list):
            raw_gpus = payload
        elif isinstance(payload, dict):
            raw_gpus = payload.get("items") or payload.get("gpus") or payload.get("data") or payload.get("gpu_devices") or []
        else:
            raw_gpus = []

        metrics: list[GPUMetric] = []
        for g in raw_gpus:
            if not isinstance(g, dict):
                continue
            mem = g.get("memory") or g.get("memory_info") or {}
            if not isinstance(mem, dict):
                mem = {}
            core = g.get("core") or {}
            if not isinstance(core, dict):
                core = {}

            def _pick(*keys, default=0):
                for k in keys:
                    if k in g and g[k] is not None:
                        return g[k]
                    if k in mem and mem[k] is not None:
                        return mem[k]
                return default

            # GPUStack v2: memory.used/total 单位字节;旧版/其它面板可能给 MiB
            mem_used = _pick("memory_used_mb", "memory_used_mib", "used_mib", "used_mb", "memory_used", "vram_used", "used")
            mem_total = _pick("memory_total_mb", "memory_total_mib", "total_mib", "total_mb", "memory_total", "vram_total", "total")
            mem_used_f = float(mem_used or 0)
            mem_total_f = max(float(mem_total or 1), 1.0)
            # 字节级阈值:超过 64GB 必然是 bytes 单位,转 MiB
            if mem_total_f > 64 * 1024:
                mem_used_f /= 1048576.0
                mem_total_f /= 1048576.0
            # 显存利用率:优先服务端给的 rate,缺失再算
            mem_util = mem.get("utilization_rate")
            mem_util_f = float(mem_util) if mem_util is not None else round(mem_used_f / mem_total_f * 100, 2)
            # 算力利用率:v2 在 core.utilization_rate;旧版可能平铺
            util = _pick("utilization", "utilization_percent", "gpu_utilization", "gpu_util", "util_pct")
            if not util:
                util = float(core.get("utilization_rate") or 0)
            util = float(util or 0)
            temp = float(_pick("temperature", "temp", "temp_c", "gpu_temperature") or 0)
            power = _pick("power_w", "power_draw", "power", "power_consumption")

            metrics.append(
                GPUMetric(
                    gpu_id=str(g.get("id") or g.get("uuid") or g.get("name") or g.get("index") or "unknown"),
                    utilization=util,
                    memory_utilization=round(mem_util_f, 2),
                    memory_used_mb=mem_used_f,
                    memory_total_mb=mem_total_f,
                    temperature=temp,
                    power_w=float(power) if power is not None else None,
                )
            )

        return metrics

    async def _fetch_model_metrics(self) -> list[ModelMetric]:
        """采集模型推理性能指标

        GPUStack v2.2.1 没有直接的 model metrics 聚合端点(监控走 Prometheus),
        这里用 /v2/models + /v2/model-instances 拼装:
          - 模型名/状态来自 /v2/models
          - 实例指标来自 /v2/model-instances(按 model_id 聚合)
        若任一接口失败则降级返回空列表,不阻塞采集循环。
        """
        models_resp = []
        instances_resp = []
        try:
            r = await self._client.get("/v2/models")
            r.raise_for_status()
            payload = r.json()
            models_resp = (
                payload.get("items") or payload.get("models")
                or (payload if isinstance(payload, list) else [])
            )
        except Exception as e:  # noqa: BLE001
            logger.debug("获取 models 失败(降级): %s", e)

        try:
            r = await self._client.get("/v2/model-instances")
            r.raise_for_status()
            payload = r.json()
            instances_resp = (
                payload.get("items") or payload.get("instances")
                or (payload if isinstance(payload, list) else [])
            )
        except Exception as e:  # noqa: BLE001
            logger.debug("获取 model-instances 失败(降级): %s", e)

        # 以 model id 聚合 instance 指标
        agg: dict[str, dict] = {}
        for inst in instances_resp:
            if not isinstance(inst, dict):
                continue
            mid = str(inst.get("model_id") or inst.get("model_name") or inst.get("model_set_id") or "unknown")
            bucket = agg.setdefault(mid, {
                "model_name": inst.get("model_name") or mid,
                "active": 0, "queued": 0,
                "ttft_p50": [], "ttft_p95": [], "ttft_p99": [],
                "itl": [], "tpot": [],
                "kv_util": [], "kv_hit": [],
                "tokens_per_sec": 0.0,
            })
            state = (inst.get("state") or inst.get("status") or "").lower()
            if state in ("running", "ready", "active", "started"):
                bucket["active"] += 1
            elif state in ("queued", "pending", "starting", "scheduled"):
                bucket["queued"] += 1
            for src, dst in (
                ("ttft_p50_ms", "ttft_p50"), ("ttft_p95_ms", "ttft_p95"), ("ttft_p99_ms", "ttft_p99"),
                ("itl_avg_ms", "itl"), ("itl_ms", "itl"),
                ("tpot_ms", "tpot"),
                ("kv_cache_utilization", "kv_util"), ("kv_cache_util", "kv_util"),
                ("kv_cache_hit_rate", "kv_hit"), ("kv_hit_rate", "kv_hit"),
            ):
                v = inst.get(src)
                if v is not None:
                    try:
                        bucket[dst].append(float(v))
                    except (TypeError, ValueError):
                        pass
            tps = (
                inst.get("token_generation_rate") or inst.get("tokens_per_second")
                or inst.get("throughput") or inst.get("output_tokens_per_second")
            )
            if tps is not None:
                try:
                    bucket["tokens_per_sec"] += float(tps)
                except (TypeError, ValueError):
                    pass

        # 合并 model 元信息(若 instance 缺失 model_name)
        for m in models_resp:
            if not isinstance(m, dict):
                continue
            mid = str(m.get("id") or m.get("name") or "unknown")
            bucket = agg.setdefault(mid, {
                "model_name": m.get("name") or mid,
                "active": 0, "queued": 0,
                "ttft_p50": [], "ttft_p95": [], "ttft_p99": [],
                "itl": [], "tpot": [],
                "kv_util": [], "kv_hit": [],
                "tokens_per_sec": 0.0,
            })
            if m.get("name"):
                bucket["model_name"] = m["name"]

        def _avg(xs):
            return sum(xs) / len(xs) if xs else None

        metrics: list[ModelMetric] = []
        for mid, b in agg.items():
            metrics.append(ModelMetric(
                model_name=b["model_name"],
                requests_per_minute=b["active"] * 60.0,  # instance 数近似;真实 RPM 需 Prometheus
                active_requests=b["active"],
                queued_requests=b["queued"],
                token_generation_rate=b["tokens_per_sec"],
                ttft_p50_ms=_avg(b["ttft_p50"]),
                ttft_p95_ms=_avg(b["ttft_p95"]),
                ttft_p99_ms=_avg(b["ttft_p99"]),
                itl_avg_ms=_avg(b["itl"]),
                tpot_ms=_avg(b["tpot"]),
                kv_cache_utilization=_avg(b["kv_util"]),
                kv_cache_hit_rate=_avg(b["kv_hit"]),
            ))
        return metrics

    async def _fetch_cluster_summary(self) -> dict[str, Any]:
        """采集集群摘要:/v2/dashboard + /v2/workers + /v2/gpu-devices 聚合"""
        summary: dict[str, Any] = {}

        try:
            r = await self._client.get("/v2/dashboard")
            r.raise_for_status()
            summary["dashboard"] = r.json()
        except Exception as e:  # noqa: BLE001
            logger.debug("获取 dashboard 失败(降级): %s", e)

        try:
            r = await self._client.get("/v2/workers")
            r.raise_for_status()
            payload = r.json()
            workers = (
                payload.get("items") or payload.get("workers")
                or (payload if isinstance(payload, list) else [])
            )
            summary["worker_count"] = len(workers)
            ready = sum(
                1 for w in workers if isinstance(w, dict)
                and (w.get("status") or w.get("state") or "").lower()
                in ("ready", "running", "active")
            )
            summary["worker_ready"] = ready
        except Exception as e:  # noqa: BLE001
            logger.debug("获取 workers 失败(降级): %s", e)

        try:
            r = await self._client.get("/v2/gpu-devices")
            r.raise_for_status()
            payload = r.json()
            gpus = (
                payload.get("items") or payload.get("gpu_devices") or payload.get("gpus")
                or (payload if isinstance(payload, list) else [])
            )
            summary["gpu_count"] = len(gpus)
        except Exception as e:  # noqa: BLE001
            logger.debug("获取 gpus 失败(降级): %s", e)

        return summary

    def get_snapshots(self) -> list[GPUstackSnapshot]:
        """获取所有采集的快照"""
        return self._snapshots.copy()

    def get_latest_snapshot(self) -> Optional[GPUstackSnapshot]:
        """获取最新快照"""
        return self._snapshots[-1] if self._snapshots else None

    def clear_snapshots(self):
        """清空快照数据"""
        self._snapshots.clear()

    def generate_report_data(self) -> dict[str, Any]:
        """生成报告数据（用于嵌入性能测试报告）"""
        if not self._snapshots:
            return {"error": "无监控数据"}

        # 计算统计信息
        gpu_stats = self._aggregate_gpu_stats()
        model_stats = self._aggregate_model_stats()

        return {
            "collection_period": {
                "start_time": datetime.fromtimestamp(self._snapshots[0].timestamp).isoformat(),
                "end_time": datetime.fromtimestamp(self._snapshots[-1].timestamp).isoformat(),
                "duration_seconds": self._snapshots[-1].timestamp - self._snapshots[0].timestamp,
                "total_snapshots": len(self._snapshots),
            },
            "gpu_statistics": gpu_stats,
            "model_statistics": model_stats,
            "cluster_summary": self._snapshots[-1].cluster_summary,
            "snapshots": [
                {
                    "timestamp": s.timestamp,
                    "gpu_count": len(s.gpu_metrics),
                    "model_count": len(s.model_metrics),
                }
                for s in self._snapshots
            ],
        }

    def _aggregate_gpu_stats(self) -> dict[str, Any]:
        """聚合 GPU 统计信息"""
        if not self._snapshots:
            return {}

        # 按 GPU ID 分组
        gpu_data: dict[str, list[GPUMetric]] = {}
        for snapshot in self._snapshots:
            for gpu in snapshot.gpu_metrics:
                if gpu.gpu_id not in gpu_data:
                    gpu_data[gpu.gpu_id] = []
                gpu_data[gpu.gpu_id].append(gpu)

        stats = {}
        for gpu_id, metrics in gpu_data.items():
            stats[gpu_id] = {
                "utilization_avg": sum(m.utilization for m in metrics) / len(metrics),
                "utilization_max": max(m.utilization for m in metrics),
                "memory_utilization_avg": sum(m.memory_utilization for m in metrics) / len(metrics),
                "memory_utilization_max": max(m.memory_utilization for m in metrics),
                "temperature_avg": sum(m.temperature for m in metrics) / len(metrics),
                "temperature_max": max(m.temperature for m in metrics),
            }

        return stats

    def _aggregate_model_stats(self) -> dict[str, Any]:
        """聚合模型统计信息"""
        if not self._snapshots:
            return {}

        # 按模型名分组
        model_data: dict[str, list[ModelMetric]] = {}
        for snapshot in self._snapshots:
            for model in snapshot.model_metrics:
                if model.model_name not in model_data:
                    model_data[model.model_name] = []
                model_data[model.model_name].append(model)

        stats = {}
        for model_name, metrics in model_data.items():
            stats[model_name] = {
                "requests_per_minute_avg": sum(m.requests_per_minute for m in metrics) / len(metrics),
                "requests_per_minute_max": max(m.requests_per_minute for m in metrics),
                "token_generation_rate_avg": sum(m.token_generation_rate for m in metrics) / len(metrics),
                "ttft_p95_avg": (
                    sum(m.ttft_p95_ms for m in metrics if m.ttft_p95_ms) / len(metrics)
                    if any(m.ttft_p95_ms for m in metrics)
                    else None
                ),
                "tpot_avg": (
                    sum(m.tpot_ms for m in metrics if m.tpot_ms) / len(metrics)
                    if any(m.tpot_ms for m in metrics)
                    else None
                ),
                "kv_cache_utilization_avg": (
                    sum(m.kv_cache_utilization for m in metrics if m.kv_cache_utilization) / len(metrics)
                    if any(m.kv_cache_utilization for m in metrics)
                    else None
                ),
            }

        return stats


# 全局监控实例（可选，用于跨模块共享）
_monitor: Optional[GPUstackMonitor] = None


def get_monitor() -> Optional[GPUstackMonitor]:
    """获取全局监控实例"""
    return _monitor


def set_monitor(monitor: Optional[GPUstackMonitor]):
    """设置全局监控实例"""
    global _monitor
    _monitor = monitor
