"""性能压测执行引擎

三类目标:
- llm:      落盘 EvalScope 驱动脚本(workspace/perftest),以 settings.perf_evalscope_python
            子进程执行,守候 PERF_RESULT_JSON:: 行回收指标
- agent:    LangGraph 平台 runs/wait(默认本平台 2026),统计端到端轮次时延
- business: 任意 HTTP 接口压测,落盘 Locust+pytest+allure 套件(workspace/perftest),
            子进程执行,守候 PERF_RESULT_JSON:: 行回收指标(参考开源 api_perf 模式)

agent 走内建 asyncio+httpx 引擎:并发 worker 采样 -> 聚合百分位 -> 阈值判定回写
perf_runs,运行中实时快照存内存 LIVE 表。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Optional
from uuid import UUID

import httpx
from sqlalchemy import select

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.config.settings import settings
from deeptutor.testlab_backend.models.perf_test import PERF_CATEGORIES, PerfRun, PerfScenario
from deeptutor.testlab_backend.models.project import Project

logger = logging.getLogger(__name__)

# ---- 安全上限(settings 可配;超限时 normalize_config 显式报错,不静默截断) ----
def _max_concurrency(category: str) -> int:
    return {
        "llm": settings.perf_max_concurrency_llm,
        "agent": settings.perf_max_concurrency_agent,
        "business": settings.perf_max_concurrency_business,
    }[category]


# 请求总量上限:6h/12h 驻点(如 140 并发≈756k 请求)须走显式 total_requests
MAX_TOTAL_REQUESTS = 5_000_000
MAX_SAMPLES = 50_000  # 超出后水库采样,控制内存

DEFAULT_GRAPHS_URL = settings.langgraph_api_url

# llm 数据集 prompt 列名自动探测顺序(用户显式 dataset_field 优先)
DATASET_FIELD_CANDIDATES = (
    "prompt", "content", "input", "text", "message", "question", "query",
    "用例", "标题", "输入", "问题", "case_title", "name", "title",
)


def _dataset_prompt_lines(kind: str, content: str, field: str = "") -> list[str]:
    """数据集内容 → prompt 行列表(每行一条,空行剔除)。kind: text/json/table"""
    lines: list[str] = []

    def _row_text(row) -> str:
        if isinstance(row, str):
            return row.strip()
        if not isinstance(row, dict):
            return str(row).strip()
        if field:
            v = row.get(field)
            return ("" if v is None else str(v)).strip()
        for k in DATASET_FIELD_CANDIDATES:
            v = row.get(k)
            if v is not None and str(v).strip():
                return str(v).strip()
        # 无命中列:整行 JSON 当 prompt(真实生产输入形态)
        return json.dumps(row, ensure_ascii=False).strip()

    if kind == "text":
        lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
        return lines
    data = json.loads(content)
    if isinstance(data, list):
        lines = [t for t in (_row_text(r) for r in data) if t]
    elif isinstance(data, dict):
        t = _row_text(data)
        lines = [t] if t else []
    return lines


DATASET_ROWS_MAX = 1000  # agent/business 行直注执行配置,防爆内存与超大脚本


async def _load_dataset_rows(db, project_id: UUID, cfg: dict, category: str | None = None):
    """共同前置:取数据集并校验归属,返回 Dataset 记录;未引用返回 None"""
    ds_id = cfg.get("dataset_id")
    if not ds_id:
        return None
    from deeptutor.testlab_backend.models.dataset import Dataset

    try:
        d = await db.get(Dataset, UUID(str(ds_id)))
    except (TypeError, ValueError):
        d = None
    if not d or str(d.project_id) != str(project_id):
        raise PerfConfigError("引用的数据集不存在或不属于本项目")
    if category in ("llm", "business"):
        allowed = {f"perf_{category}", "perf"}
        if d.module not in allowed:
            raise PerfConfigError(f"数据集属于{d.module}，不是当前{category}性能域的合法输入")
    return d


async def _materialize_llm_dataset(db, project_id: UUID, cfg: dict, project_identifier: str,
                                   scenario_identifier: str) -> dict:
    """config.dataset_id → 导出 prompt 行文件到场景脚本目录,返回带 dataset_path 的 cfg。
    每次运行重新导出(数据集可能在线更新);脚本目录 = workspace/perftest/<proj>/<PS-NNN>/"""
    d = await _load_dataset_rows(db, project_id, cfg, "llm")
    if d is None:
        return cfg
    from deeptutor.testlab_backend.services import perf_script

    lines = _dataset_prompt_lines(d.kind, d.content, cfg.get("dataset_field") or "")
    if not lines:
        raise PerfConfigError(
            f"数据集[{d.name}]没有可用 prompt 行(kind={d.kind};"
            f"表格/JSON 行可配 dataset_field 指定列,自动探测列: {','.join(DATASET_FIELD_CANDIDATES[:8])}…)"
        )
    scene_dir = perf_script.script_abspath(
        perf_script.script_relpath(project_identifier, scenario_identifier, "llm")
    ).parent
    scene_dir.mkdir(parents=True, exist_ok=True)
    out = scene_dir / "dataset_prompts.txt"

    # 展线展开:EvalScope line_by_line/custom 逐行消费一次到底不回环——长时压测
    # (用户数那可无循环消费)需要把行拷贝至 ≥ 需求量(number/显式 total_requests×1.1),
    # 否则前几百行消费完就被当整场跑完(2026-11-01 缺口)
    from deeptutor.testlab_backend.services import perf_evalscope

    required = int(cfg.get("total_requests") or perf_evalscope.default_number(cfg))
    target_lines = int(required * 1.1) + 1
    if len(lines) < target_lines:
        repeats = target_lines // len(lines) + 1
        lines = (lines * repeats)[:target_lines]

    out.write_text("\n".join(lines), encoding="utf-8")
    merged = dict(cfg)
    merged["dataset_path"] = str(out)
    merged["_dataset_rows_exported"] = len(lines)
    logger.info("llm 数据集导出: %s -> %s (循环展至 %d 行)", d.name, out, len(lines))
    return merged


def _extract_dataset_messages(kind: str, content: str, field: str = "") -> list[str]:
    """agent 用:数据集行 → 消息文本列表(dict 无命中列 → 整行 JSON 字符串)"""
    return _dataset_prompt_lines(kind, content, field)


def _extract_dataset_bodies(kind: str, content: str, field: str = "") -> list:
    """business 用:数据集行 → 请求体值列表(保留 dict/list 形态作为 JSON body)"""
    data: list = []
    raw: list = []
    if kind == "text":
        raw = [ln.strip() for ln in content.splitlines() if ln.strip()]
    else:
        parsed = json.loads(content)
        raw = parsed if isinstance(parsed, list) else [parsed]
    for row in raw:
        if isinstance(row, dict):
            if field:
                v = row.get(field)
                if v is None:
                    continue
                data.append(v)
                continue
            for k in DATASET_FIELD_CANDIDATES:
                if row.get(k) is not None and str(row[k]).strip():
                    data.append(row[k])
                    break
            else:
                data.append(row)  # 无命中列:整行 dict 作为 JSON body
        else:
            data.append(row)
    return [x for x in data if not (isinstance(x, str) and not x.strip()) and x is not None]


async def _materialize_inline_dataset(db, project_id: UUID, cfg: dict, category: str) -> dict:
    """agent/business 用:数据集行直接注入执行配置(dataset_messages/dataset_rows),上限 1000 行"""
    d = await _load_dataset_rows(db, project_id, cfg, category)
    if d is None:
        return cfg
    field = cfg.get("dataset_field") or ""
    if category == "agent":
        rows = _extract_dataset_messages(d.kind, d.content, field)
        if not rows:
            raise PerfConfigError(f"数据集[{d.name}]没有可用消息行")
        if len(rows) > DATASET_ROWS_MAX:
            raise PerfConfigError(f"数据集行数 {len(rows)} 超过上限 {DATASET_ROWS_MAX},请裁剪或指定 dataset_field 收敛")
        merged = dict(cfg)
        merged["dataset_messages"] = rows
        logger.info("agent 数据集装载: %s (%d 行)", d.name, len(rows))
        return merged
    rows = _extract_dataset_bodies(d.kind, d.content, field)
    if not rows:
        raise PerfConfigError(f"数据集[{d.name}]没有可用请求体行")
    if len(rows) > DATASET_ROWS_MAX:
        raise PerfConfigError(f"数据集行数 {len(rows)} 超过上限 {DATASET_ROWS_MAX},请裁剪或指定 dataset_field 收敛")
    merged = dict(cfg)
    merged["dataset_rows"] = rows
    logger.info("business 数据集装载: %s (%d 行)", d.name, len(rows))
    return merged


async def _resolve_llm_profile(db, project_id: UUID, raw_config: dict, exec_cfg: dict) -> dict:
    """llm 场景引用环境档案(config.llm_env_profile_id):档案三件套为默认来源,
    场景 config 显式非空键优先于档案(跨项目档案显式报错,不静默)"""
    profile_id = (raw_config or {}).get("llm_env_profile_id")
    if not profile_id:
        return exec_cfg
    from deeptutor.testlab_backend.models.llm_env_profile import LlmEnvProfile

    try:
        pid = UUID(str(profile_id))
    except (TypeError, ValueError):
        raise PerfConfigError("llm_env_profile_id 不是合法 UUID")
    p = await db.get(LlmEnvProfile, pid)
    if not p or p.project_id != project_id:
        raise PerfConfigError("引用的 LLM 环境档案不存在或不属于本项目")
    merged = dict(exec_cfg)
    from deeptutor.testlab_backend.services.perf_evalscope import normalize_llm_endpoint

    if not (raw_config.get("base_url") or "").strip():
        merged["base_url"] = normalize_llm_endpoint(p.base_url)
    if not (raw_config.get("model") or "").strip():
        merged["model"] = p.model
    if not (raw_config.get("api_key") or "").strip():
        merged["api_key"] = p.api_key
    return merged


async def _precheck_llm_target(cfg: dict) -> None:
    """llm 执行前预检:GET {base}/models 验连通+凭证;失败显式 PerfConfigError,
    不静默进 EvalScope(2026-10-31 PS-003 跨环境 key 静默兜底实案)"""
    base = (cfg.get("base_url") or "").rstrip("/")
    if base.endswith("/chat/completions"):
        base = base[: -len("/chat/completions")]
    if not base:
        raise PerfConfigError("缺少 LLM base_url")
    url = f"{base}/models"
    headers = {"Authorization": f"Bearer {cfg['api_key']}"} if cfg.get("api_key") else {}
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            resp = await client.get(url, headers=headers)
    except Exception as e:  # noqa: BLE001
        raise PerfConfigError(f"LLM 目标不可达({url}): {type(e).__name__}: {e}")
    if resp.status_code in (401, 403):
        raise PerfConfigError(
            f"LLM 凭证校验失败({url} → HTTP {resp.status_code}):场景/档案的 API Key 与目标服务不匹配"
        )
    if resp.status_code >= 400:
        raise PerfConfigError(
            f"LLM 端点异常({url} → HTTP {resp.status_code}),base_url 应为 /v1 或完整 chat/completions"
        )


# ===================================================================== 参数归一化

class PerfConfigError(ValueError):
    pass


def normalize_config(category: str, config: dict) -> dict:
    """校验并归一化执行配置,补齐平台默认值与上限"""
    if category not in PERF_CATEGORIES:
        raise PerfConfigError(f"category 必须为 {PERF_CATEGORIES} 之一")
    cfg = dict(config or {})
    if cfg.get("engine") == "capacity_framework" and category != "llm":
        raise PerfConfigError("capacity_framework 仅允许 category=llm，禁止跨域执行")
    if category == "llm" and cfg.get("engine") == "capacity_framework":
        from deeptutor.testlab_backend.services import perf_capacity
        try:
            return perf_capacity.normalize(cfg)
        except ValueError as exc:
            raise PerfConfigError(str(exc)) from exc

    def _int(key: str, default: int, lo: int, hi: int) -> int:
        raw = cfg.get(key, default)
        try:
            v = int(raw)
        except (TypeError, ValueError):
            raise PerfConfigError(f"{key} 必须是数字")
        if v < lo or v > hi:
            raise PerfConfigError(f"{key}={v} 超出允许范围 [{lo}, {hi}]")
        return v

    cap = _max_concurrency(category)
    raw_concurrency = cfg.get("concurrency", 4)
    if isinstance(raw_concurrency, (list, tuple)):
        # sweep 扫荡:并发给数组,每档一条独立运行记录(拐点扫荡各档互不污染)
        tiers: list[int] = []
        raw_cooldown = cfg.get("cooldown_seconds")
        if raw_cooldown not in (None, ""):
            try:
                cooldown = int(raw_cooldown)
            except (TypeError, ValueError):
                raise PerfConfigError("cooldown_seconds 必须是整数")
            if not 0 <= cooldown <= 300:
                raise PerfConfigError("cooldown_seconds 超出允许范围 [0, 300](sweep 档间冷却秒数)")
            cfg["cooldown_seconds"] = cooldown
        else:
            cfg.pop("cooldown_seconds", None)
        # sweep 扫荡:并发给数组,每档一条独立运行记录(拐点扫荡各档互不污染)
        tiers: list[int] = []
        for raw in raw_concurrency:
            try:
                v = int(raw)
            except (TypeError, ValueError):
                raise PerfConfigError("concurrency 数组元素必须是整数")
            if v < 1 or v > cap:
                raise PerfConfigError(f"concurrency 档位 {v} 超出允许范围 [1, {cap}]")
            tiers.append(v)
        tiers = sorted(set(tiers))
        if not 2 <= len(tiers) <= 10:
            raise PerfConfigError("sweep 并发数组需包含 2~10 个不同档位")
        if category == "business":
            raise PerfConfigError("business 场景暂不支持扫荡档位,请创建多个场景分别压测")
        # 扇出时逐档以标量覆写 concurrency;normalize 契约保持标量,首档作占位
        cfg["sweep_tiers"] = tiers
        cfg["concurrency"] = tiers[0]
    else:
        cfg["concurrency"] = _int("concurrency", 4, 1, cap)
    cfg["duration_seconds"] = _int("duration_seconds", 30, 5, settings.perf_max_duration_seconds)
    cfg["ramp_seconds"] = _int("ramp_seconds", 0, 0, cfg["duration_seconds"])
    default_timeout = 300 if category in ("llm", "agent") else 60
    cfg["timeout_seconds"] = _int("timeout_seconds", default_timeout, 5, 600)
    if cfg.get("total_requests") in (None, ""):
        cfg["total_requests"] = None
    else:
        cfg["total_requests"] = _int("total_requests", 1, 1, MAX_TOTAL_REQUESTS)

    # 引用平台数据集作为压测输入(三类都支持;消费语义:
    # llm→逐行 prompt、agent→逐行消息、business→逐行请求体);
    # dataset_id/dataset_field 此处仅形态校验,存在与归属在保存/运行时核查
    raw_ds = cfg.get("dataset_id")
    if raw_ds in (None, ""):
        cfg.pop("dataset_id", None)
        cfg.pop("dataset_field", None)
    else:
        try:
            UUID(str(raw_ds))
        except (TypeError, ValueError):
            raise PerfConfigError("dataset_id 不是合法 UUID")
        if cfg.get("dataset_field") not in (None, ""):
            cfg["dataset_field"] = str(cfg["dataset_field"]).strip()
        else:
            cfg.pop("dataset_field", None)

    if category == "llm":
        from deeptutor.testlab_backend.services.perf_evalscope import normalize_llm_endpoint

        # 入口径径一化:已带 /chat/completions 的完整端点不再二次拼接(2026-10-30 PS-001 实案)
        cfg["base_url"] = normalize_llm_endpoint(cfg.get("base_url") or settings.llm_api_base or "")
        cfg["model"] = cfg.get("model") or settings.llm_model
        cfg["api_key"] = cfg.get("api_key") or settings.llm_api_key or ""
        cfg["prompt"] = cfg.get("prompt") or "用三句话解释什么是性能测试"
        cfg["max_tokens"] = _int("max_tokens", 128, 1, 4096)
        if not cfg["base_url"]:
            raise PerfConfigError("缺少 LLM base_url(且平台 llm_api_base 未配置)")
        # 压测输入优先级: dataset_id(平台数据集) > 随机档位 > 固定 prompt
        # 随机输入档位(EvalScope random 数据集,防服务端前缀缓存污染基线);
        # tokenizer_path(或平台默认 perf_llm_tokenizer)+任一 prompt_length 键齐备即启用,否则固定 prompt
        cfg["tokenizer_path"] = cfg.get("tokenizer_path") or settings.perf_llm_tokenizer or ""
        for key, default in (("min_prompt_length", 128), ("max_prompt_length", 1024)):
            if cfg.get(key) in (None, ""):
                cfg.pop(key, None)
            else:
                cfg[key] = _int(key, default, 1, 131072)
        lo, hi = cfg.get("min_prompt_length"), cfg.get("max_prompt_length")
        if lo is not None and hi is not None and lo > hi:
            raise PerfConfigError("min_prompt_length 不能大于 max_prompt_length")
        if (lo is not None) != (hi is not None) and not cfg["tokenizer_path"]:
            raise PerfConfigError("使用输入档位需配置 tokenizer(场景 tokenizer_path 或平台 perf_llm_tokenizer)")
        # 下限 128:EvalScope 会从 min_prompt_length 中扣除 chat 模板头部长度(kimi-k3 约 88),
        # 下限太低会把采样区间压到 0,发出空 prompt 请求污染 error_rate
        if cfg["tokenizer_path"] and lo is not None and lo < 128:
            raise PerfConfigError("min_prompt_length 不能小于 128(EvalScope 会扣除 chat 模板头部长度,过低会产生空 prompt)")
    elif category == "agent":
        cfg["langgraph_url"] = (cfg.get("langgraph_url") or DEFAULT_GRAPHS_URL).rstrip("/")
        cfg["graph_id"] = (cfg.get("graph_id") or "api_agent").strip()
        cfg["message"] = cfg.get("message") or "当前项目有哪些接口用例?一句话概括即可"
        if cfg.get("context") is not None and not isinstance(cfg["context"], dict):
            raise PerfConfigError("context 必须是 JSON 对象")
    else:  # business
        cfg["method"] = (cfg.get("method") or "GET").upper()
        cfg["url"] = (cfg.get("url") or "").strip()
        if not cfg["url"]:
            raise PerfConfigError("business 场景必须配置 url")
        if not re.match(r"^https?://", cfg["url"]):
            raise PerfConfigError("url 必须以 http:// 或 https:// 开头")
        if cfg.get("headers") is not None and not isinstance(cfg["headers"], dict):
            raise PerfConfigError("headers 必须是 JSON 对象")
    return cfg


def mask_config(category: str, config: dict) -> dict:
    """对外响应时遮蔽敏感字段"""
    cfg = dict(config or {})
    if category == "llm" and cfg.get("engine") == "capacity_framework":
        from deeptutor.testlab_backend.services import perf_capacity
        return perf_capacity.mask(cfg)
    key = cfg.get("api_key")
    if key:
        cfg["api_key"] = ("****" + key[-4:]) if len(key) > 4 else "****"
    return cfg


# ===================================================================== 采样与聚合

@dataclass
class Sample:
    latency_ms: float
    ok: bool
    error_type: str = ""
    ttft_ms: Optional[float] = None
    tokens: Optional[int] = None
    # token 消耗细分(2026-11-02:成本核算)
    input_tokens: Optional[int] = None     # prompt_tokens(含缓存命中)
    output_tokens: Optional[int] = None    # completion_tokens
    cached_tokens: Optional[int] = None    # prompt_tokens_details.cached_tokens


@dataclass
class LiveRun:
    run_id: str
    category: str
    started_perf: float = field(default_factory=time.perf_counter)
    deadline: float = 0.0
    done_budget: int = 0
    total_budget: Optional[int] = None
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    samples: list = field(default_factory=list)
    in_flight: int = 0
    tasks: list = field(default_factory=list)
    # evalscope/locust 子进程模式(llm/business)专用
    exec_engine: str = "builtin"
    proc: subprocess.Popen | None = None
    tail_lines: deque = field(default_factory=lambda: deque(maxlen=50))

    def append_tail(self, line: str) -> None:
        self.tail_lines.append(line)

    def add_sample(self, s: Sample) -> None:
        if len(self.samples) >= MAX_SAMPLES:
            # 简单水库:随机替换
            import random
            i = random.randrange(self.done_budget + 1)
            if i < MAX_SAMPLES:
                self.samples[i] = s
        else:
            self.samples.append(s)
        self.done_budget += 1


LIVE: dict[str, LiveRun] = {}


def _percentile(sorted_vals: list[float], pct: float) -> float | None:
    if not sorted_vals:
        return None
    k = max(0, min(len(sorted_vals) - 1, round((pct / 100) * (len(sorted_vals) - 1))))
    return round(sorted_vals[k], 1)


def aggregate(live: LiveRun, wall_ms: float) -> dict[str, Any]:
    samples = live.samples
    lat = sorted(s.latency_ms for s in samples)
    ok_n = sum(1 for s in samples if s.ok)
    total_n = live.done_budget
    failed_n = total_n - ok_n

    by_type: dict[str, int] = {}
    for s in samples:
        if not s.ok:
            by_type[s.error_type or "other"] = by_type.get(s.error_type or "other", 0) + 1

    duration_s = max(wall_ms / 1000, 0.001)
    metrics: dict[str, Any] = {
        "total_requests": total_n,
        "success": ok_n,
        "failed": failed_n,
        "error_rate": round(failed_n * 100 / total_n, 2) if total_n else 0.0,
        "rps": round(total_n / duration_s, 2),
        "avg_ms": round(sum(lat) / len(lat), 1) if lat else None,
        "min_ms": round(lat[0], 1) if lat else None,
        "p50_ms": _percentile(lat, 50),
        "p95_ms": _percentile(lat, 95),
        "p99_ms": _percentile(lat, 99),
        "max_ms": round(lat[-1], 1) if lat else None,
        "errors_by_type": by_type,
        "sampled": total_n > len(samples),
    }

    ttfts = sorted(s.ttft_ms for s in samples if s.ok and s.ttft_ms is not None)
    if ttfts:
        metrics["ttft_avg_ms"] = round(sum(ttfts) / len(ttfts), 1)
        metrics["ttft_p95_ms"] = _percentile(ttfts, 95)
    tokens = [s.tokens for s in samples if s.ok and s.tokens]
    if tokens:
        metrics["completion_tokens_total"] = sum(tokens)
        metrics["tokens_per_sec_avg"] = round(
            sum(t / max(s.latency_ms / 1000, 0.001) for t, s in
                ((s.tokens, s) for s in samples if s.ok and s.tokens)) / len(tokens), 2
        )
    # token 消耗细分(2026-11-02:成本核算)
    input_toks = [s.input_tokens for s in samples if s.ok and s.input_tokens]
    output_toks = [s.output_tokens for s in samples if s.ok and s.output_tokens]
    cached_toks = [s.cached_tokens for s in samples if s.ok and s.cached_tokens]
    if input_toks:
        metrics["input_tokens_total"] = sum(input_toks)
    if output_toks:
        metrics["output_tokens_total"] = sum(output_toks)
    if cached_toks:
        metrics["cached_tokens_total"] = sum(cached_toks)
    # 兼容旧字段:若 output_tokens 已统计,completion_tokens 同步
    if "output_tokens_total" in metrics and "completion_tokens_total" not in metrics:
        metrics["completion_tokens_total"] = metrics["output_tokens_total"]
    return metrics


def compute_token_cost(metrics: dict, pricing: dict | None) -> dict | None:
    """按场景 pricing 计算 token 费用

    pricing 形如:{"input_per_1m": 2.0, "output_per_1m": 8.0, "cached_per_1m": 0.5}
    单位:元/百万token。返回 {breakdown, total_yuan, per_1k_req_yuan} 或 None(无 pricing 或缺数据)。
    """
    if not pricing:
        return None
    input_toks = metrics.get("input_tokens_total") or 0
    output_toks = metrics.get("output_tokens_total") or metrics.get("completion_tokens_total") or 0
    cached_toks = metrics.get("cached_tokens_total") or 0
    if not (input_toks or output_toks):
        return None

    p_in = float(pricing.get("input_per_1m") or 0)
    p_out = float(pricing.get("output_per_1m") or 0)
    p_cache = float(pricing.get("cached_per_1m") or 0)

    # 净输入 = 总输入 - 缓存命中(缓存命中按 cached 单价计费,其余按 input 单价)
    net_input = max(input_toks - cached_toks, 0)
    cost_in_net = net_input / 1_000_000 * p_in
    cost_in_cached = cached_toks / 1_000_000 * p_cache
    cost_out = output_toks / 1_000_000 * p_out
    total = cost_in_net + cost_in_cached + cost_out

    total_req = metrics.get("total_requests") or 0
    per_1k = (total / total_req * 1000) if total_req else 0

    return {
        "breakdown": {
            "input_net_tokens": net_input,
            "input_cached_tokens": cached_toks,
            "input_total_tokens": input_toks,
            "output_tokens": output_toks,
            "price_input_per_1m": p_in,
            "price_cached_per_1m": p_cache,
            "price_output_per_1m": p_out,
            "cost_input_net_yuan": round(cost_in_net, 6),
            "cost_input_cached_yuan": round(cost_in_cached, 6),
            "cost_output_yuan": round(cost_out, 6),
        },
        "total_yuan": round(total, 6),
        "per_1k_req_yuan": round(per_1k, 6),
    }


def check_thresholds(thresholds: dict | None, metrics: dict) -> list[str]:
    reasons: list[str] = []
    if not thresholds:
        return reasons
    rules = [
        ("p95_ms_max", "p95_ms", "P95 时延 {m}ms 超过阈值 {t}ms", lambda m, t: m is not None and m > t),
        ("error_rate_max", "error_rate", "错误率 {m}% 超过阈值 {t}%", lambda m, t: m is not None and m > t),
        ("rps_min", "rps", "吞吐 {m} req/s 低于阈值 {t}", lambda m, t: m is not None and m < t),
        ("ttft_ms_max", "ttft_avg_ms", "平均首 token 时延 {m}ms 超过阈值 {t}ms", lambda m, t: m is not None and m > t),
        ("tokens_per_sec_min", "tokens_per_sec_avg", "平均生成速率 {m} tok/s 低于阈值 {t}", lambda m, t: m is not None and m < t),
    ]
    for tkey, mkey, fmt, violated in rules:
        t = thresholds.get(tkey)
        if t is None or t == "":
            continue
        try:
            t = float(t)
        except (TypeError, ValueError):
            continue
        m = metrics.get(mkey)
        if violated(m, t):
            reasons.append(fmt.format(m=m, t=t))
    return reasons


# ===================================================================== 单请求实现

def _classify_http_error(exc: Exception) -> str:
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.ConnectError):
        return "connect_error"
    return type(exc).__name__


async def _probe_business(client: httpx.AsyncClient, cfg: dict) -> Sample:
    start = time.perf_counter()
    try:
        kwargs: dict[str, Any] = {}
        if cfg.get("headers"):
            kwargs["headers"] = cfg["headers"]
        if cfg.get("body") not in (None, ""):
            body = cfg["body"]
            if isinstance(body, (dict, list)):
                kwargs["json"] = body
            else:
                kwargs["content"] = str(body)
        resp = await client.request(cfg["method"], cfg["url"], **kwargs)
        ok = resp.status_code < 400
        return Sample((time.perf_counter() - start) * 1000, ok, "" if ok else f"http_{resp.status_code}")
    except Exception as e:  # noqa: BLE001
        return Sample((time.perf_counter() - start) * 1000, False, _classify_http_error(e))


async def _probe_llm(client: httpx.AsyncClient, cfg: dict) -> Sample:
    """SSE 流式请求,测 TTFT(首个内容增量)与完整时延"""
    url = f"{cfg['base_url']}/chat/completions"
    payload = {
        "model": cfg["model"],
        "messages": [{"role": "user", "content": cfg["prompt"]}],
        "max_tokens": cfg["max_tokens"],
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    headers = {"Content-Type": "application/json"}
    if cfg.get("api_key"):
        headers["Authorization"] = f"Bearer {cfg['api_key']}"

    start = time.perf_counter()
    ttft_ms: float | None = None
    tokens: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None
    try:
        async with client.stream("POST", url, json=payload, headers=headers) as resp:
            if resp.status_code >= 400:
                await resp.aread()
                return Sample((time.perf_counter() - start) * 1000, False, f"http_{resp.status_code}")
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except json.JSONDecodeError:
                    continue
                usage = obj.get("usage") or {}
                # 兼容多种 usage 字段命名(OpenAI / vLLM / GPUStack)
                if usage.get("completion_tokens"):
                    tokens = usage["completion_tokens"]
                    output_tokens = int(usage["completion_tokens"])
                if usage.get("prompt_tokens"):
                    input_tokens = int(usage["prompt_tokens"])
                # 缓存命中:可能在 prompt_tokens_details 或顶层 cached_tokens
                details = usage.get("prompt_tokens_details") or {}
                if isinstance(details, dict) and details.get("cached_tokens"):
                    cached_tokens = int(details["cached_tokens"])
                elif usage.get("cached_tokens"):
                    cached_tokens = int(usage["cached_tokens"])
                if ttft_ms is None:
                    for choice in obj.get("choices") or []:
                        delta = choice.get("delta") or {}
                        # 推理模型先吐 reasoning_content 增量,两者任一出现即算首 token
                        if delta.get("content") or delta.get("reasoning_content"):
                            ttft_ms = (time.perf_counter() - start) * 1000
                            break
        total_ms = (time.perf_counter() - start) * 1000
        return Sample(total_ms, True, "", ttft_ms, tokens, input_tokens, output_tokens, cached_tokens)
    except Exception as e:  # noqa: BLE001
        return Sample((time.perf_counter() - start) * 1000, False, _classify_http_error(e))


class _AgentSession:
    """每个 agent worker 持有独立线程,避免共享线程导致轮次间排队"""

    def __init__(self, client: httpx.AsyncClient, cfg: dict, worker_idx: int = 0) -> None:
        self.client = client
        self.cfg = cfg
        self.thread_id: str | None = None
        self._messages: list = cfg.get("dataset_messages") or []
        # 数据集消息按 worker 交错取行:worker i 从第 i 行起、步幅=并发数,覆盖均匀
        self._cursor = worker_idx
        self._stride = max(int(cfg.get("concurrency") or 1), 1)

    def _next_message(self) -> str:
        if not self._messages:
            return self.cfg["message"]
        m = self._messages[self._cursor % len(self._messages)]
        self._cursor += self._stride
        return m

    async def _ensure_thread(self) -> str:
        if self.thread_id:
            return self.thread_id
        resp = await self.client.post(f"{self.cfg['langgraph_url']}/threads", json={"metadata": {}})
        resp.raise_for_status()
        self.thread_id = resp.json()["thread_id"]
        return self.thread_id

    async def probe(self) -> Sample:
        headers = {"x-auth-scheme": "langsmith"}
        start = time.perf_counter()
        try:
            tid = await self._ensure_thread()
            body: dict[str, Any] = {
                "assistant_id": self.cfg["graph_id"],
                "input": {"messages": [{"role": "user", "content": self._next_message()}]},
            }
            if self.cfg.get("context"):
                body["context"] = self.cfg["context"]
            resp = await self.client.post(
                f"{self.cfg['langgraph_url']}/threads/{tid}/runs/wait", json=body, headers=headers
            )
            ok = resp.status_code < 400
            return Sample((time.perf_counter() - start) * 1000, ok, "" if ok else f"http_{resp.status_code}")
        except Exception as e:  # noqa: BLE001
            self.thread_id = None  # 线程可能损坏,下一轮重建
            return Sample((time.perf_counter() - start) * 1000, False, _classify_http_error(e))


# ===================================================================== 执行主流程

async def _worker(live: LiveRun, idx: int, cfg: dict, budget_add) -> None:
    ramp = cfg["ramp_seconds"]
    if ramp > 0:
        await asyncio.sleep(ramp * idx / max(cfg["concurrency"], 1))
    timeout = httpx.Timeout(cfg["timeout_seconds"], connect=10.0)
    limits = httpx.Limits(max_connections=4, max_keepalive_connections=4)
    agent_session: _AgentSession | None = None

    async with httpx.AsyncClient(timeout=timeout, limits=limits, trust_env=False) as client:
        if live.category == "agent":
            agent_session = _AgentSession(client, cfg, idx)
        while not live.cancel_event.is_set():
            if time.perf_counter() >= live.deadline:
                break
            if not budget_add():
                break
            live.in_flight += 1
            try:
                if live.category == "business":
                    sample = await _probe_business(client, cfg)
                elif live.category == "llm":
                    sample = await _probe_llm(client, cfg)
                else:
                    sample = await agent_session.probe()  # type: ignore[union-attr]
            except asyncio.CancelledError:
                live.in_flight -= 1
                raise
            except Exception as e:  # noqa: BLE001
                sample = Sample(0.0, False, _classify_http_error(e))
            live.in_flight -= 1
            live.add_sample(sample)


async def _finalize(
    run_id: str,
    live: LiveRun,
    cancel_reason: str | None,
    error: str | None,
    metrics_override: dict | None = None,
    report_path: str | None = None,
) -> None:
    wall_ms = (time.perf_counter() - live.started_perf) * 1000
    metrics = metrics_override if metrics_override is not None else aggregate(live, wall_ms)
    now = datetime.now(timezone.utc)

    # 停止 GPUstack 监控并保存数据
    await _stop_gpu_monitor_and_save(run_id)

    async with async_session_factory() as db:
        run = await db.get(PerfRun, UUID(run_id))
        if not run:
            return
        # 成本核算(2026-11-02):按场景 pricing 计算 token 费用,写入 metrics
        pricing = (run.config or {}).get("pricing")
        if pricing:
            cost = compute_token_cost(metrics, pricing)
            if cost:
                metrics["token_cost"] = cost
        fail_reasons = check_thresholds((run.config or {}).get("thresholds"), metrics)
        run.metrics = metrics
        run.duration_ms = round(wall_ms)
        run.finished_at = now
        if report_path:
            run.report_path = report_path
        if cancel_reason:
            run.status = "cancelled"
            run.error_message = cancel_reason
        elif error:
            run.status = "error"
            run.error_message = error
            # 运行器/环境级失败入失败场景记忆(阈值不达标是压测正当结论,不记)
            from deeptutor.testlab_backend.services import execution_memory

            execution_memory.record_failure(
                "perf", f"{run.project_id}|{run.scenario_id}", "runner_error", error or "", run.identifier
            )
        elif fail_reasons:
            run.status = "failed"
            run.failure_reasons = fail_reasons
        else:
            run.status = "completed"
            from deeptutor.testlab_backend.services import execution_memory

            execution_memory.clear_target("perf", f"{run.project_id}|{run.scenario_id}")
        await db.commit()
        if run.category == "llm" and run.status in ("completed", "failed"):
            await _autofill_baseline_thresholds(db, run, metrics)
        logger.info("perf run %s 结束: status=%s total=%s", run.identifier, run.status, metrics["total_requests"])
        # 生成单文件 HTML 报告(三类统一;此刻 locust CSV / evalscope outputs 尚未被下次运行清掉、
        # builtin 引擎样本也还在内存——渲染内部宽松降级,任何失败不扩散)
        try:
            proj_ident = (
                await db.execute(select(Project.identifier).where(Project.id == run.project_id))
            ).scalar_one_or_none()
            scen_name, scen_ident = run.name, ""
            if run.scenario_id:
                scen = await db.get(PerfScenario, run.scenario_id)
                if scen:
                    scen_name, scen_ident = scen.name, scen.identifier

            # 查询 GPUstack 监控快照(2026-11-02:集成到报告)
            gpustack_snapshots = await _query_gpustack_snapshots_async(db, str(run.id))

            from deeptutor.testlab_backend.services import perf_report

            perf_report.render_run_report(
                run,
                project_identifier=proj_ident or str(run.project_id),
                scenario_name=scen_name,
                scenario_identifier=scen_ident,
                samples=live.samples if live.category == "agent" else None,
                gpustack_snapshots=gpustack_snapshots,
            )
        except Exception:  # noqa: BLE001
            logger.exception("perf run %s 报告生成异常", run.identifier)
    LIVE.pop(run_id, None)


# ---------------------------------------------------------------------- GPU 遥测
_GPU_TELEMETRY_CMD = (
    "nvidia-smi --query-gpu=utilization.gpu,utilization.memory,power.draw,temperature.gpu "
    "--format=csv,noheader,nounits"
)


async def _gpu_telemetry_loop(project_identifier: str, target_name: str, stop: asyncio.Event,
                              out: list[dict]) -> None:
    """压测期间每 10s SSH 采样服务端 GPU(2026-11-01 特性):
    失败样本也留痕(取样延后一轮),不扩散到主管线"""
    from deeptutor.testlab_backend.services import infra_exec

    while not stop.is_set():
        try:
            target = await _resolve_infra_target(project_identifier, target_name)
            if target is None:
                out.append({"t": time.time(), "error": f"target {target_name} 不存在"})
                break
            r = await infra_exec.run_ssh(target, _GPU_TELEMETRY_CMD)
            if r.get("success"):
                line = (r.get("stdout") or "").strip().splitlines()
                rows = []
                for ln in line:
                    parts = [p.strip() for p in ln.split(",")]
                    if len(parts) >= 4:
                        try:
                            rows.append({"util_pct": float(parts[0]), "mem_pct": float(parts[1]),
                                         "power_w": float(parts[2]), "temp_c": float(parts[3])})
                        except ValueError:
                            continue
                for row in rows:
                    row["t"] = time.time()
                    out.append(row)
            else:
                out.append({"t": time.time(), "error": r.get("error") or "采样失败"})
        except Exception as e:  # noqa: BLE001
            out.append({"t": time.time(), "error": f"{type(e).__name__}: {e}"})
        try:
            await asyncio.wait_for(stop.wait(), timeout=10)
        except asyncio.TimeoutError:
            continue


def _summarize_telemetry(samples: list[dict]) -> dict:
    ok = [s for s in samples if "util_pct" in s]
    if not ok:
        return {"samples": 0, "errors": [s.get("error") for s in samples if s.get("error")][:5]}
    return {
        "samples": len(ok),
        "avg_util_pct": round(sum(s["util_pct"] for s in ok) / len(ok), 1),
        "max_util_pct": round(max(s["util_pct"] for s in ok), 1),
        "avg_mem_pct": round(sum(s["mem_pct"] for s in ok) / len(ok), 1),
        "max_power_w": round(max(s["power_w"] for s in ok), 1),
        "max_temp_c": round(max(s["temp_c"] for s in ok), 1),
    }


async def _resolve_infra_target(project_identifier: str, name: str):
    from sqlalchemy import select

    from deeptutor.testlab_backend.models.infra_target import InfraTarget
    from deeptutor.testlab_backend.models.project import Project

    async with async_session_factory() as db:
        rows = (
            await db.execute(
                select(InfraTarget)
                .join(Project, InfraTarget.project_id == Project.id)
                .where(Project.identifier == project_identifier, InfraTarget.name == name)
            )
        ).scalars().all()
        return rows[0] if rows else None


async def _autofill_baseline_thresholds(db, run: PerfRun, metrics: dict) -> None:
    """基线完成后自动把 1.5×基线 写回场景阈值(只补空,不覆盖人工值;2026-11-01 特性)"""
    if not run.scenario_id:
        return
    s = await db.get(PerfScenario, run.scenario_id)
    if not s:
        return
    th = dict(s.thresholds or {})
    filled = dict(th)
    if "ttft_ms_max" not in th and metrics.get("ttft_avg_ms"):
        filled["ttft_ms_max"] = round(float(metrics["ttft_avg_ms"]) * 1.5, 1)
    if "p95_ms_max" not in th and metrics.get("p95_ms"):
        filled["p95_ms_max"] = round(float(metrics["p95_ms"]) * 1.5, 1)
    if "error_rate_max" not in th:
        filled["error_rate_max"] = 0.5
    if filled == th:
        return
    from sqlalchemy.orm.attributes import flag_modified

    s.thresholds = filled
    flag_modified(s, "thresholds")
    await db.commit()
    logger.info("基线阈值自动回填: %s -> %s", s.identifier, filled)


def _subprocess_wall_cap(cfg: dict) -> int:
    """返回预计收尾窗口，仅用于展示/诊断，绝不是进程终止期限。

    2026-11-30 用户钦定多日压测：流程不得以本身计算出的墙钟杀掉正常执行器。
    单请求超时仍由对应引擎执行，自治框架则按照自己的状态机自然终态。
    """
    from deeptutor.testlab_backend.services import perf_evalscope

    number = cfg.get("total_requests") or perf_evalscope.default_number(cfg)
    # 预生成预算只对随机档位生效(固定 prompt 按需生成, number 只是上限, 不占预生成时间)
    random_mode = bool(cfg.get("tokenizer_path")) and bool(
        cfg.get("min_prompt_length") or cfg.get("max_prompt_length"))
    gen_budget = (number // 120 + 30) if random_mode else 0
    return cfg["duration_seconds"] + cfg.get("timeout_seconds", 300) * 2 + 180 + gen_budget


def _pump_subprocess(proc: subprocess.Popen, live: LiveRun, result_prefix: str) -> tuple[dict | None, int]:
    """同步泵子进程 stdout:逐行解析 PERF_RESULT_JSON:: 结果行,其余行滚 live.tail。

    Windows 下 uvicorn / langgraph server 的事件循环是 SelectorEventLoop,
    不支持 asyncio.create_subprocess_exec(直接抛 NotImplementedError)——
    子进程一律走同步 subprocess + asyncio.to_thread 驱动
    (与 api_case_runner / web_case_runner 同模式)。
    """
    result_payload: dict | None = None
    assert proc.stdout is not None
    for line in proc.stdout:
        line = line.rstrip()
        if not line:
            continue
        if line.startswith(result_prefix):
            try:
                result_payload = json.loads(line[len(result_prefix):])
            except json.JSONDecodeError:
                logger.warning("perf run %s 结果行 JSON 解析失败", live.run_id)
            continue
        live.append_tail(line)
    rc = proc.wait()
    return result_payload, rc


async def _terminate_proc(proc: subprocess.Popen) -> None:
    """先 terminate 给子进程收尾窗口,宽限后仍存活则 kill"""
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        await asyncio.to_thread(proc.wait, 8)
    except subprocess.TimeoutExpired:
        proc.kill()
        await asyncio.to_thread(proc.wait)


async def _evalscope_collect(run_id: str, live: LiveRun, script_path: str,
                             cap_seconds: int, cfg: dict | None = None,
                             project_identifier: str = "") -> tuple[dict | None, str | None]:
    """跑一档 EvalScope 子进程；cap_seconds 是旧接口预计窗口，不是杀进程期限。"""

    from pathlib import Path

    from deeptutor.testlab_backend.services import perf_evalscope, perf_script  # 延迟导入避免环

    # GPU 遥测采样(可选):config.gpu_telemetry_target 指向 infra 库 ssh 目标时启动后台采样
    telemetry_samples: list[dict] = []
    telemetry_stop: asyncio.Event | None = None
    telemetry_task: asyncio.Task | None = None
    if cfg and (cfg.get("gpu_telemetry_target") or "").strip() and project_identifier:
        telemetry_stop = asyncio.Event()
        telemetry_task = asyncio.create_task(
            _gpu_telemetry_loop(
                project_identifier, cfg["gpu_telemetry_target"].strip(),
                telemetry_stop, telemetry_samples,
            ),
            name=f"gpu-telemetry-{run_id}",
        )

    script_abs = perf_script.script_abspath(script_path)
    repo_root = Path(__file__).resolve().parents[3]
    interpreter = Path(settings.perf_evalscope_python)
    if not interpreter.is_absolute():
        interpreter = repo_root / interpreter
    # evalscope 依赖装在独立 target 目录(本机 WDAC 拦截新建解释器,只能用平台 venv 执行),
    # 以 PYTHONPATH 注入;目录不存在时静默跳过,让子进程报真实 ModuleNotFoundError
    env = os.environ.copy()
    deps = Path(settings.perf_evalscope_pythonpath)
    if not deps.is_absolute():
        deps = repo_root / deps
    if deps.is_dir():
        env["PYTHONPATH"] = str(deps) + os.pathsep + env.get("PYTHONPATH", "")
    try:
        proc = subprocess.Popen(
            [str(interpreter), str(script_abs)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=str(script_abs.parent),
            env=env,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
        )
    except Exception as e:  # noqa: BLE001
        return None, f"evalscope 解释器启动失败: {type(e).__name__}: {e}"
    live.proc = proc

    result_payload: dict | None = None
    rc: int | None = None
    try:
        result_payload, rc = await asyncio.to_thread(
            _pump_subprocess, proc, live, perf_evalscope.RESULT_PREFIX,
        )
    except asyncio.CancelledError:
        if proc.poll() is None:
            proc.terminate()
        raise

    # 收尾遥测采样(无论何种返回路径都先收手)
    async def _stop_telemetry() -> None:
        if telemetry_stop is not None:
            telemetry_stop.set()
        if telemetry_task is not None:
            await asyncio.gather(telemetry_task, return_exceptions=True)

    if live.cancel_event.is_set():
        await _stop_telemetry()
        return None, "任务被取消"
    if result_payload is None:
        tail = "\n".join(live.tail_lines)[-500:]
        await _stop_telemetry()
        return None, f"evalscope 未产生结果(exit={rc});输出尾部: {tail}"
    if result_payload.get("error") and not result_payload.get("metrics"):
        await _stop_telemetry()
        return None, f"evalscope 执行失败: {result_payload['error']}"
    metrics = perf_evalscope.map_evalscope_result(result_payload)
    _classify_tier_errors(live.tail_lines, metrics)
    cv = _steady_cv_of_evalscope_outputs(script_abs.parent)
    if cv is not None:
        metrics["steady_cv_pct"] = cv
    await _stop_telemetry()
    if telemetry_samples:
        metrics["gpu_telemetry"] = _summarize_telemetry(telemetry_samples)
    return metrics, None


def _steady_cv_of_evalscope_outputs(scene_dir) -> float | None:
    """稳态变分系数 CV=σ/μ(%):掐中段 50% 的 RPS 序列(2026-11-01 特性;genai-perf
    stability indicator 同思路——漂移基线容易被热浪染高时数)"""
    import statistics

    timelines = list(scene_dir.glob("outputs/*/parallel_*/workload_timeline.json"))
    for timeline in timelines:
        try:
            data = json.loads(timeline.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        vals = [
            float(p.get("requests_per_second") or p.get("rps") or 0)
            for p in data if isinstance(p, dict)
        ]
        vals = [v for v in vals if v > 0]
        if len(vals) < 20:
            continue
        lo, hi = int(len(vals) * 0.25), int(len(vals) * 0.75)
        mid = vals[lo:hi]
        if len(mid) < 10:
            continue
        mean = statistics.mean(mid)
        if mean == 0:
            continue
        cv = statistics.stdev(mid) / mean * 100
        return round(cv, 1)
    return None


_TIER_ERROR_PATTERNS = (
    ("http_401", re.compile(r"\b401\b|unauthorized|invalid token", re.I)),
    ("http_429", re.compile(r"\b429\b|too many requests|rate.?limit|quota", re.I)),
    ("timeout", re.compile(r"time-?out|timed? out|TimeoutError", re.I)),
    ("connect", re.compile(r"connect(error| refused|ion failed)|reset by peer", re.I)),
    ("oom", re.compile(r"out of memory|\bOOM\b|CUDA out of", re.I)),
)


def _classify_tier_errors(tail_lines, metrics: dict) -> None:
    """聚合指标没有每请求错误明细,从 evalscope 输出尾行解析常见错误形态,
    补进 errors_by_type(2026-11-01 缺口:'超时'与'429 限流'曾被糊成同一类)"""
    if not (metrics.get("failed") or 0) > 0:
        return
    hits: dict[str, int] = {}
    for line in tail_lines:
        for key, pat in _TIER_ERROR_PATTERNS:
            if pat.search(line):
                hits[key] = hits.get(key, 0) + 1
    if hits:
        merged = dict(metrics.get("errors_by_type") or {})
        merged.update(hits)
        metrics["errors_by_type"] = merged


async def _run_evalscope(run_id: str, live: LiveRun, script_path: str, cap_seconds: int,
                         cfg: dict | None = None, project_identifier: str = "") -> None:
    """llm 类别:子进程跑 EvalScope 驱动脚本,守候 PERF_RESULT_JSON:: 行回收指标"""
    metrics, error = await _evalscope_collect(
        run_id, live, script_path, cap_seconds, cfg=cfg, project_identifier=project_identifier)
    if live.cancel_event.is_set():
        await _finalize(run_id, live, "任务被取消", None)
    elif metrics is None:
        await _finalize(run_id, live, None, error or "evalscope 未产生结果")
    else:
        await _finalize(run_id, live, None, None, metrics_override=metrics)


async def _run_locust(run_id: str, live: LiveRun, script_path: str,
                      project_identifier: str, run_identifier: str, cap_seconds: int) -> None:
    """business 类别:子进程跑 pytest 驱动的 locust 套件,守候 PERF_RESULT_JSON:: 行回收指标"""
    import sys

    from deeptutor.testlab_backend.services import allure_report, perf_locust, perf_script  # 延迟导入避免环

    script_abs = perf_script.script_abspath(script_path)
    alluredir = allure_report.run_results_dir(project_identifier, run_identifier, "perftest", "business")
    try:
        proc = subprocess.Popen(
            [sys.executable, "-m", "pytest", str(script_abs), "-s", "-q",
             "--alluredir", str(alluredir),
             "-p", "no:cacheprovider"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=str(script_abs.parent),
            text=True, encoding="utf-8", errors="replace", bufsize=1,
        )
    except Exception as e:  # noqa: BLE001
        await _finalize(run_id, live, None, f"locust 套件启动失败: {type(e).__name__}: {e}")
        return
    live.proc = proc

    result_payload: dict | None = None
    try:
        result_payload, _rc = await asyncio.to_thread(
            _pump_subprocess, proc, live, perf_locust.RESULT_PREFIX,
        )
    except asyncio.CancelledError:
        if proc.poll() is None:
            proc.terminate()
        raise

    if live.cancel_event.is_set():
        await _finalize(run_id, live, "任务被取消", None)
        return

    # 无论成败,pytest 收尾都会写 allure result;生成单文件报告挂到 run(失败返回 None 无碍)
    report_path = await asyncio.to_thread(
        allure_report.generate_single_file_report, project_identifier, run_identifier, "perftest", perf_category="business"
    )

    if result_payload is None:
        tail = "\n".join(live.tail_lines)[-500:]
        await _finalize(run_id, live, None, f"locust 套件未产生结果;输出尾部: {tail}",
                        report_path=report_path)
        return
    if result_payload.get("error") and not result_payload.get("metrics"):
        await _finalize(run_id, live, None, f"locust 执行失败: {result_payload['error']}",
                        report_path=report_path)
        return
        await _finalize(run_id, live, None, None,
                    metrics_override=result_payload["metrics"], report_path=report_path)


async def _collect_child(run_id: str, live: LiveRun, category: str, cfg: dict,
                         thresholds: dict | None, script_path: str | None,
                         project_identifier: str, child_identifier: str,
                         worker=None, scenario_identifier: str = "") -> tuple[dict | None, str | None]:
    """父运行原子采集；复用原有引擎，不登记持久化子运行或发布独立公开报告。"""
    if category == "llm" and cfg.get("engine") == "capacity_framework":
        from deeptutor.testlab_backend.services import perf_capacity_remote
        if worker is None:
            return None, "产能框架只能选择已登记的远端压测机，禁止本机回退"
        return await perf_capacity_remote.collect_capacity_child(
            child_identifier, live, worker, cfg, project_identifier, scenario_identifier,
        )
    if worker is not None:
        from deeptutor.testlab_backend.services import perf_ssh
        # run_id 仅是执行器内部复合键；进入远端路径的标识必须是受控 child_identifier。
        return await perf_ssh.collect_remote_child(
            child_identifier, live, worker, category, script_path, cfg, project_identifier, scenario_identifier,
        )
    if category == "agent":
        return await _builtin_collect(live, cfg, thresholds)
    if category == "llm":
        return await _evalscope_collect(run_id, live, script_path, _subprocess_wall_cap(cfg),
                                        cfg=cfg, project_identifier=project_identifier)
    # business 使用与旧执行相同的 pytest/Locust 驱动。Allure 保留为原子原始结果，
    # 单次报告只由父收尾渲染，不再逐场景发布性能 HTML。
    import sys
    from deeptutor.testlab_backend.services import allure_report, perf_locust, perf_script

    script_abs = perf_script.script_abspath(script_path)
    alluredir = allure_report.run_results_dir(project_identifier, child_identifier, "perftest", "business")
    try:
        proc = await asyncio.to_thread(
            subprocess.Popen,
            [sys.executable, "-m", "pytest", str(script_abs), "-s", "-q",
             "--alluredir", str(alluredir), "-p", "no:cacheprovider"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=str(script_abs.parent),
            text=True, encoding="utf-8", errors="replace", bufsize=1,
        )
    except Exception as exc:  # noqa: BLE001
        return None, f"locust 子进程启动失败: {type(exc).__name__}: {exc}"
    live.proc = proc
    # 等待执行器本身退出，不按运行时墙钟中断正常测量。
    try:
        payload, _ = await asyncio.to_thread(_pump_subprocess, proc, live, perf_locust.RESULT_PREFIX)
    finally:
        if proc.poll() is None:
            await _terminate_proc(proc)
    if live.cancel_event.is_set():
        return None, "任务被取消"
    if payload is None:
        return None, f"locust 套件未产生结果;输出尾部: {' '.join(live.tail_lines)[-500:]}"
    if payload.get("error"):
        return payload.get("metrics"), f"locust 执行失败: {payload['error']}"
    return payload.get("metrics"), None


async def _execute(run_id: str, category: str, cfg: dict, thresholds: dict | None,
                   script_path: str | None = None,
                   project_identifier: str = "", run_identifier: str = "") -> None:
    live = LIVE.get(run_id)
    if not live:
        return

    if category == "llm":
        try:
            await _run_evalscope(run_id, live, script_path, _subprocess_wall_cap(cfg),
                                 cfg=cfg, project_identifier=project_identifier)  # type: ignore[arg-type]
        except Exception as e:  # noqa: BLE001
            logger.exception("perf run %s 执行异常", run_id)
            await _finalize(run_id, live, None, f"{type(e).__name__}: {e}")
        return

    if category == "business":
        try:
            await _run_locust(run_id, live, script_path, project_identifier, run_identifier,
                              _subprocess_wall_cap(cfg))  # type: ignore[arg-type]
        except Exception as e:  # noqa: BLE001
            logger.exception("perf run %s 执行异常", run_id)
            await _finalize(run_id, live, None, f"{type(e).__name__}: {e}")
        return

    metrics, error = await _builtin_collect(live, cfg, thresholds)
    cancel_reason = "任务被取消" if live.cancel_event.is_set() else None
    await _finalize(run_id, live, cancel_reason, error,
                    metrics_override=metrics if metrics is not None else None)


async def _builtin_collect(live: LiveRun, cfg: dict,
                           thresholds: dict | None = None) -> tuple[dict | None, str | None]:
    """内建 asyncio 引擎一档执行(agent/通用):并发 worker 采样+阈值中止哨兵(min 3s)
    -- cfg.abort_on_threshold_breach=true 且提供 thresholds 时,实时阈值突破立即掐跑,
    别烧满压测窗(2026-11-01 特性)"""
    def budget_add() -> bool:
        total = cfg["total_requests"]
        if total is None:
            return True
        return live.done_budget + live.in_flight < total

    workers: list = []
    watchdog: asyncio.Task | None = None
    aborted_reasons: list[str] = []

    async def _watchdog() -> None:
        nonlocal aborted_reasons
        if not cfg.get("abort_on_threshold_breach") or not thresholds:
            return
        while not live.cancel_event.is_set():
            await asyncio.sleep(3)
            wall = (time.perf_counter() - live.started_perf) * 1000
            partial = aggregate(live, wall)
            reasons = check_thresholds(thresholds, partial)
            if reasons and live.done_budget > 0:
                aborted_reasons = reasons
                logger.info("threshold abort: %s", reasons)
                live.cancel_event.set()
                return

    try:
        workers = [
            asyncio.create_task(_worker(live, i, cfg, budget_add))
            for i in range(cfg["concurrency"])
        ]
        live.tasks = workers
        if cfg.get("abort_on_threshold_breach") and thresholds:
            watchdog = asyncio.create_task(_watchdog())
        # return_exceptions=True:worker 被取消/单点异常不会中断父任务,保证 finalize 一定执行
        await asyncio.gather(*workers, return_exceptions=True)
        if watchdog and not watchdog.done():
            watchdog.cancel()
            await asyncio.gather(watchdog, return_exceptions=True)
        wall_ms = (time.perf_counter() - live.started_perf) * 1000
        m = aggregate(live, wall_ms)
        if aborted_reasons:
            m["aborted_by_thresholds"] = aborted_reasons
        return m, None
    except Exception as e:  # noqa: BLE001
        logger.exception("perf 档位执行异常")
        return None, f"{type(e).__name__}: {e}"


async def _alloc_run_numbers(db, project_id: UUID) -> int:
    """返回当前项目 PFR 编号的最大值(调用方从 max+1 开始连号分配)"""
    rows = (
        await db.execute(
            select(PerfRun.identifier).where(PerfRun.project_id == project_id)
        )
    ).scalars().all()
    max_n = 0
    for ident in rows:
        m = re.match(r"^PFR-(\d+)$", ident or "")
        if m:
            max_n = max(max_n, int(m.group(1)))
    return max_n


def _scenario_stub(scenario: PerfScenario) -> SimpleNamespace:
    """任务后台化后请求会话已不可用,快照场景必需字段供给脚本渲染/报告取名"""
    return SimpleNamespace(
        id=scenario.id,
        identifier=scenario.identifier,
        name=scenario.name,
        category=scenario.category,
        config=scenario.config or {},
        thresholds=scenario.thresholds,
    )


def _new_live(run_id: str, category: str, exec_cfg: dict) -> LiveRun:
    return LiveRun(
        run_id=run_id,
        category=category,
        deadline=time.perf_counter() + exec_cfg["duration_seconds"],
        total_budget=exec_cfg["total_requests"],
        exec_engine={"llm": "evalscope", "business": "locust"}.get(category, "builtin"),
    )


async def _start_gpu_monitor_if_configured(db, project_id: UUID, run_id: str):
    """检查项目是否配置了 GPUstack 监控，如果有则启动采集"""
    try:
        from deeptutor.testlab_backend.models.gpu_monitor import GPUMonitorConfig
        from deeptutor.testlab_backend.services.gpustack_monitor import GPUstackMonitor

        # 查询项目启用的监控配置
        result = await db.execute(
            select(GPUMonitorConfig)
            .where(
                GPUMonitorConfig.project_id == project_id,
                GPUMonitorConfig.enabled == True,
            )
            .limit(1)
        )
        config = result.scalar_one_or_none()

        if not config:
            logger.debug(f"项目 {project_id} 未配置 GPUstack 监控")
            return None

        # 创建并启动监控
        monitor = GPUstackMonitor(
            api_base_url=config.api_base_url,
            api_key=config.api_key,
            collection_interval=config.collection_interval,
        )
        await monitor.start()

        # 将监控实例存储到全局字典（按 run_id）
        if not hasattr(_start_gpu_monitor_if_configured, '_monitors'):
            _start_gpu_monitor_if_configured._monitors = {}
        _start_gpu_monitor_if_configured._monitors[run_id] = monitor

        logger.info(f"GPUstack 监控已启动: run_id={run_id}, api={config.api_base_url}")
        return monitor

    except Exception as e:
        logger.warning(f"启动 GPUstack 监控失败: {e}")
        return None


async def _stop_gpu_monitor_and_save(run_id: str):
    """停止 GPUstack 监控并保存快照数据到数据库"""
    try:
        if not hasattr(_start_gpu_monitor_if_configured, '_monitors'):
            return

        monitor = _start_gpu_monitor_if_configured._monitors.pop(run_id, None)
        if not monitor:
            return

        await monitor.stop()
        snapshots = monitor.get_snapshots()

        if not snapshots:
            logger.debug(f"GPUstack 监控无数据: run_id={run_id}")
            return

        # 保存快照到数据库
        from deeptutor.testlab_backend.models.gpu_monitor import GPUMonitorSnapshot

        async with async_session_factory() as db:
            for snapshot in snapshots:
                db_snapshot = GPUMonitorSnapshot(
                    perf_run_id=UUID(run_id),
                    snapshot_time=snapshot.timestamp,
                    gpu_metrics=[
                        {
                            "gpu_id": gpu.gpu_id,
                            "utilization": gpu.utilization,
                            "memory_utilization": gpu.memory_utilization,
                            "memory_used_mb": gpu.memory_used_mb,
                            "memory_total_mb": gpu.memory_total_mb,
                            "temperature": gpu.temperature,
                            "power_w": gpu.power_w,
                        }
                        for gpu in snapshot.gpu_metrics
                    ],
                    model_metrics=[
                        {
                            "model_name": model.model_name,
                            "requests_per_minute": model.requests_per_minute,
                            "active_requests": model.active_requests,
                            "queued_requests": model.queued_requests,
                            "token_generation_rate": model.token_generation_rate,
                            "ttft_p50_ms": model.ttft_p50_ms,
                            "ttft_p95_ms": model.ttft_p95_ms,
                            "ttft_p99_ms": model.ttft_p99_ms,
                            "itl_avg_ms": model.itl_avg_ms,
                            "tpot_ms": model.tpot_ms,
                            "kv_cache_utilization": model.kv_cache_utilization,
                            "kv_cache_hit_rate": model.kv_cache_hit_rate,
                        }
                        for model in snapshot.model_metrics
                    ],
                    cluster_summary=snapshot.cluster_summary,
                )
                db.add(db_snapshot)

            await db.commit()

        logger.info(f"GPUstack 监控数据已保存: run_id={run_id}, snapshots={len(snapshots)}")

    except Exception as e:
        logger.warning(f"停止 GPUstack 监控失败: {e}")


async def _query_gpustack_snapshots_async(db, run_id: str) -> list[dict] | None:
    """查询 GPUstack 监控快照(按时间排序)"""
    try:
        from sqlalchemy import select
        from deeptutor.testlab_backend.models.gpu_monitor import GPUMonitorSnapshot

        stmt = (
            select(GPUMonitorSnapshot)
            .where(GPUMonitorSnapshot.perf_run_id == UUID(run_id))
            .order_by(GPUMonitorSnapshot.snapshot_time)
        )
        result = await db.execute(stmt)
        snapshots = result.scalars().all()
        if not snapshots:
            return None
        return [
            {
                "snapshot_time": s.snapshot_time,
                "gpu_metrics": s.gpu_metrics,
                "model_metrics": s.model_metrics,
                "cluster_summary": s.cluster_summary,
            }
            for s in snapshots
        ]
    except Exception as e:
        logger.debug(f"查询 GPUstack 快照失败(不影响报告): {e}")
        return None



async def start_runs(db, project: Project, scenarios: list[PerfScenario],
                     group_id: str | None = None, worker=None):
    """一次选择 = 一个公开父运行 = 一次汇总报告发布；保留旧 start_run 兼容契约。"""
    from deeptutor.testlab_backend.services import perf_operation
    from deeptutor.testlab_backend.services.test_execution_aggregation import _create_run, wait

    if not scenarios:
        raise ValueError("至少选择一个性能场景")
    if worker is not None:
        from deeptutor.testlab_backend.services import perf_ssh
        for scenario in scenarios:
            if scenario.category != "llm" or (scenario.config or {}).get("engine") == "capacity_framework":
                continue
            config = await perf_operation._prepare(project, {
                "config": scenario.config or {}, "category": scenario.category,
                "scenario_identifier": scenario.identifier,
            }, worker=worker)
            try:
                await perf_ssh.precheck_llm_target(worker, config)
            except perf_ssh.RemoteExecutionError as exc:
                raise PerfConfigError(str(exc)) from exc
    for scenario in scenarios:
        # 先验证全部场景，再创建唯一父运行；不在创建、执行之间拆出第二点改动。
        normalize_config(scenario.category, scenario.config)
    snapshots = [{
        "scenario_id": str(s.id), "scenario_identifier": s.identifier, "name": s.name,
        "category": s.category, "config": dict(s.config or {}), "thresholds": dict(s.thresholds or {}),
    } for s in scenarios]
    max_n = await _alloc_run_numbers(db, project.id)
    name = scenarios[0].name if len(scenarios) == 1 else f"{scenarios[0].name} 等 {len(scenarios)} 个场景 · 批量执行"
    worker_snapshot = None
    if worker is not None:
        from deeptutor.testlab_backend.services.perf_workers import public_worker
        worker_snapshot = public_worker(worker)
    run = PerfRun(
        project_id=project.id, scenario_id=scenarios[0].id if len(scenarios) == 1 else None,
        worker_id=worker.id if worker is not None else None,
        identifier=f"PFR-{max_n + 1:03d}", name=name, category=_operation_category(scenarios), status="running",
        config={"scope": "operation", "batch_name": name, "selected_scenarios": [
            {**s, "config": mask_config(s["category"], s["config"])} for s in snapshots
        ], "scenarios": [], **({"worker": worker_snapshot} if worker_snapshot else {})},
        started_at=datetime.now(timezone.utc), group_id=None,
    )
    return await _create_run(
        db, run, perf_operation.execute_operation(run, project, snapshots), None,
        cancel_hook=lambda: perf_operation.cancel_operation(str(run.id)),
    ), wait_for_run


def _operation_category(scenarios: list[PerfScenario]) -> str:
    return scenarios[0].category if len({s.category for s in scenarios}) == 1 else "mixed"


async def _signal_live_cancel(live: LiveRun) -> None:
    live.cancel_event.set()
    for task in live.tasks:
        task.cancel()
    if live.proc is not None and live.proc.returncode is None:
        await _terminate_proc(live.proc)


async def wait_for_run(run_id: str) -> None:
    from deeptutor.testlab_backend.services.test_execution_aggregation import wait

    await wait(run_id)


async def start_run(db, project: Project, scenario: PerfScenario, group_id: str | None = None) -> PerfRun:
    """旧单体运行接口保留，新手动批量与调度统一使用 start_runs。"""
    exec_cfg = normalize_config(scenario.category, scenario.config)  # 内部执行用完整配置(含 api_key)
    if scenario.category == "llm":
        exec_cfg = await _resolve_llm_profile(db, project.id, scenario.config, exec_cfg)
        await _precheck_llm_target(exec_cfg)
        exec_cfg = await _materialize_llm_dataset(
            db, project.id, exec_cfg, project.identifier, scenario.identifier)
    elif scenario.category in ("agent", "business"):
        exec_cfg = await _materialize_inline_dataset(db, project.id, exec_cfg, scenario.category)
    max_n = await _alloc_run_numbers(db, project.id)
    now = datetime.now(timezone.utc)

    tiers = exec_cfg.get("sweep_tiers")
    if tiers:
        return await _start_sweep_single(db, project, scenario, exec_cfg, tiers, max_n, group_id=group_id)

    run = PerfRun(
        project_id=project.id,
        scenario_id=scenario.id,
        identifier=f"PFR-{max_n + 1:03d}",
        name=f"{scenario.name} · {datetime.now().strftime('%m-%d %H:%M:%S')}",
        category=scenario.category,
        status="running",
        config={**mask_config(scenario.category, exec_cfg), "thresholds": scenario.thresholds or {}},
        started_at=now,
        group_id=group_id,
    )
    db.add(run)
    await db.commit()
    await db.refresh(run)

    # llm/business 走子进程(llm→EvalScope、business→Locust+pytest+allure):
    # 以本次归一化配置重写驱动脚本,保证脚本与执行配置一致
    script_path: str | None = None
    if scenario.category in ("llm", "business"):
        from deeptutor.testlab_backend.services import perf_script

        script_path = await perf_script.write_scenario_script(scenario, project.identifier, exec_cfg)

    run_id = str(run.id)
    LIVE[run_id] = _new_live(run_id, scenario.category, exec_cfg)

    # 启动 GPUstack 监控（如果配置了）
    gpu_monitor = await _start_gpu_monitor_if_configured(db, project.id, run_id)

    task = asyncio.create_task(
        _execute(run_id, scenario.category, exec_cfg, scenario.thresholds, script_path,
                 project.identifier, run.identifier),
        name=f"perf-run-{run.identifier}",
    )
    task.add_done_callback(lambda t: t.exception() if not t.cancelled() and t.exception() else None)
    return run


async def _start_sweep_single(db, project: Project, scenario: PerfScenario, exec_cfg: dict,
                              tiers: list[int], max_n: int, group_id: str | None = None) -> PerfRun:
    """sweep 扫荡:单条运行记录承载全部档位,逐档执行的指标汇总进 run.metrics.sweep_tiers"""
    run = PerfRun(
        project_id=project.id,
        scenario_id=scenario.id,
        identifier=f"PFR-{max_n + 1:03d}",
        name=f"{scenario.name} · 扫荡{len(tiers)}档 · {datetime.now().strftime('%m-%d %H:%M:%S')}",
        category=scenario.category,
        status="running",
        config={
            **mask_config(scenario.category, exec_cfg),
            "thresholds": scenario.thresholds or {},
            "sweep": {"tiers": tiers},
        },
        started_at=datetime.now(timezone.utc),
        group_id=group_id,
    )
    db.add(run)
    await db.commit()
    await db.refresh(run)

    run_id = str(run.id)
    task = asyncio.create_task(
        _sweep_solo_orchestrator(run_id, run.identifier, _scenario_stub(scenario),
                                 project.identifier, str(project.id), exec_cfg, tiers),
        name=f"perf-sweep-{run.identifier}",
    )
    task.add_done_callback(lambda t: t.exception() if not t.cancelled() and t.exception() else None)
    logger.info("perf sweep %s 启动: %s %d 档 %s", run.identifier, scenario.identifier, len(tiers), tiers)
    return run


async def _update_sweep_progress(run_id: str, tier_results: list[dict], current_tier: int | None) -> None:
    """档位间刷新 run.metrics 进度(前端可见当前档与已完成档)"""
    async with async_session_factory() as db:
        run = await db.get(PerfRun, UUID(run_id))
        if not run:
            return
        run.metrics = {**(run.metrics or {}), "sweep_tiers": tier_results, "current_tier": current_tier}
        await db.commit()


async def _sweep_solo_orchestrator(run_id: str, run_identifier: str, scenario: SimpleNamespace,
                                   project_identifier: str, project_id: str,
                                   exec_cfg: dict, tiers: list[int]) -> None:
    """sweep 单运行编排:逐档执行,档位结果增量写入 run.metrics.sweep_tiers;任一档失败不终止整组"""
    from deeptutor.testlab_backend.services import perf_script

    if scenario.category == "llm":
        # 数据集 prompt 导出一次,全组档位共用同一份输入
        async with async_session_factory() as db:
            exec_cfg = await _materialize_llm_dataset(
                db, UUID(project_id), exec_cfg, project_identifier, scenario.identifier)
    elif scenario.category == "agent":
        async with async_session_factory() as db:
            exec_cfg = await _materialize_inline_dataset(db, UUID(project_id), exec_cfg, "agent")

    tier_results: list[dict] = []
    cancelled = False
    wall0 = time.perf_counter()
    cooldown = int(exec_cfg.get("cooldown_seconds") or 0)
    try:
        for tier_i, tier in enumerate(tiers):
            if cancelled:
                break
            # 档间冷却:前档热尾跨档叠加会把扫描曲线染高,判拐点不准(2026-11-01 特性)
            if tier_i > 0 and cooldown > 0:
                await asyncio.sleep(cooldown)
            tier_cfg = {**exec_cfg, "concurrency": tier}
            script_path: str | None = None
            if scenario.category in ("llm", "business"):
                script_path = await perf_script.write_scenario_script(
                    scenario, project_identifier, tier_cfg)
            live = _new_live(run_id, scenario.category, tier_cfg)
            LIVE[run_id] = live
            await _update_sweep_progress(run_id, tier_results, current_tier=tier)
            if scenario.category == "llm":
                metrics, error = await _evalscope_collect(
                    run_id, live, script_path, _subprocess_wall_cap(tier_cfg),
                    cfg=tier_cfg, project_identifier=project_identifier)
            else:
                metrics, error = await _builtin_collect(live, tier_cfg, scenario.thresholds)
            entry: dict = {"concurrency": tier}
            if metrics is not None:
                entry["status"] = "completed"
                entry["metrics"] = metrics
            else:
                entry["status"] = "error"
                entry["error"] = error
            tier_results.append(entry)
            await _update_sweep_progress(run_id, tier_results, current_tier=None)
            if live.cancel_event.is_set():
                cancelled = True
                break
        LIVE.pop(run_id, None)
        await _finalize_sweep_solo(run_id, run_identifier, scenario, project_identifier,
                                   tier_results, len(tiers), cancelled, wall0)
    except Exception as e:  # noqa: BLE001
        logger.exception("perf sweep 单运行 %s 编排异常", run_identifier)
        LIVE.pop(run_id, None)
        await _finalize_sweep_solo(run_id, run_identifier, scenario, project_identifier,
                                   tier_results, len(tiers), cancelled, wall0,
                                   fatal=f"{type(e).__name__}: {e}")


async def _finalize_sweep_solo(run_id: str, run_identifier: str, scenario: SimpleNamespace,
                               project_identifier: str, tier_results: list[dict], tier_count: int,
                               cancelled: bool, wall0: float, fatal: str | None = None) -> None:
    """sweep 单运行收尾:汇总指标 + 汇总报告 + 状态落库"""
    from deeptutor.testlab_backend.services import perf_sweep_report

    ok_tiers = [t for t in tier_results if t["status"] == "completed"]
    total = sum((t["metrics"].get("total_requests") or 0) for t in ok_tiers)
    failed_n = sum((t["metrics"].get("failed") or 0) for t in ok_tiers)
    metrics: dict[str, Any] = {
        "total_requests": total,
        "success": total - failed_n,
        "failed": failed_n,
        "error_rate": round(failed_n * 100 / total, 2) if total else 0.0,
        "sweep_tiers": tier_results,
        "tiers_completed": len(ok_tiers),
        "tiers_planned": tier_count,
    }
    if scenario.category == "llm":
        metrics["engine"] = "evalscope"
    tps = [t["metrics"].get("tokens_per_sec_avg") for t in ok_tiers
           if t["metrics"].get("tokens_per_sec_avg") is not None]
    if tps:
        metrics["tokens_per_sec_avg"] = round(max(tps), 2)
    rps_list = [t["metrics"].get("rps") for t in ok_tiers if t["metrics"].get("rps") is not None]
    if rps_list:
        metrics["rps"] = round(max(rps_list), 2)
    # token 消耗跨档累加(2026-11-02:成本核算)
    for key in ("input_tokens_total", "output_tokens_total", "cached_tokens_total", "completion_tokens_total"):
        vals = [t["metrics"].get(key) for t in ok_tiers if t["metrics"].get(key)]
        if vals:
            metrics[key] = sum(vals)
    pricing = (scenario.config or {}).get("pricing")
    if pricing:
        cost = compute_token_cost(metrics, pricing)
        if cost:
            metrics["token_cost"] = cost

    now = datetime.now(timezone.utc)
    async with async_session_factory() as db:
        run = await db.get(PerfRun, UUID(run_id))
        if not run:
            return
        run.metrics = metrics
        run.duration_ms = round((time.perf_counter() - wall0) * 1000)
        run.finished_at = now
        if fatal:
            run.status = "error"
            run.error_message = fatal
            from deeptutor.testlab_backend.services import execution_memory

            execution_memory.record_failure(
                "perf", f"{run.project_id}|{run.scenario_id}", "runner_error", fatal, run.identifier)
        elif cancelled:
            run.status = "cancelled"
            run.error_message = "任务被取消"
        elif not ok_tiers:
            first_err = tier_results[0].get("error") if tier_results else None
            run.status = "error"
            run.error_message = f"全部档位失败;首档错误: {first_err or '-'}"
            from deeptutor.testlab_backend.services import execution_memory

            execution_memory.record_failure(
                "perf", f"{run.project_id}|{run.scenario_id}", "runner_error",
                run.error_message, run.identifier)
        else:
            fail_reasons = check_thresholds((run.config or {}).get("thresholds"), metrics)
            if fail_reasons:
                run.status = "failed"
                run.failure_reasons = fail_reasons
            else:
                run.status = "completed"
                from deeptutor.testlab_backend.services import execution_memory

                execution_memory.clear_target("perf", f"{run.project_id}|{run.scenario_id}")
        await db.commit()
        logger.info("perf sweep %s 结束: status=%s tiers=%d/%d",
                    run.identifier, run.status, len(ok_tiers), tier_count)
        try:
            report_path = perf_sweep_report.render_sweep_report(
                run,
                project_identifier=project_identifier,
                scenario_name=scenario.name,
                scenario_identifier=scenario.identifier,
            )
            if report_path:
                run.report_path = report_path
                await db.commit()
        except Exception:  # noqa: BLE001
            logger.exception("perf sweep %s 汇总报告生成异常", run.identifier)


def live_snapshot(run_id: str) -> dict | None:
    live = LIVE.get(run_id)
    if not live:
        return None
    elapsed_ms = (time.perf_counter() - live.started_perf) * 1000
    snap: dict[str, Any] = {
        "running": True,
        "engine": live.exec_engine,
        "elapsed_ms": round(elapsed_ms),
        "in_flight": live.in_flight,
    }
    if live.exec_engine in ("evalscope", "locust"):
        # 子进程模式无逐请求样本,透出脚本文末输出供前端滚动展示
        snap["progress"] = {"tail": list(live.tail_lines)[-15:]}
    else:
        snap["progress"] = aggregate(live, elapsed_ms)
    return snap


async def cancel_run(run_id: str) -> bool:
    from deeptutor.testlab_backend.services.test_execution_aggregation import cancel, wait
    if await cancel(str(run_id)):
        await wait(str(run_id))
        return True
    live = LIVE.get(run_id)
    if not live:
        return False
    live.cancel_event.set()
    for t in live.tasks:
        t.cancel()
    if live.proc is not None and live.proc.returncode is None:
        try:
            live.proc.terminate()
        except ProcessLookupError:
            pass
    return True


async def stop_all() -> None:
    for rid in list(LIVE.keys()):
        await cancel_run(rid)
