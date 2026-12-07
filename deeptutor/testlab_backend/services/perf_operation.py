"""性能场景选择的单一公开运行；原子引擎仅在 perf_runner 中实现。"""

from __future__ import annotations

import asyncio
import copy
import time
import logging
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

from deeptutor.testlab_backend.config.database import async_session_factory

from . import perf_runner as engine

_LIVE: dict[str, engine.LiveRun] = {}
_CONTEXT: dict[str, dict] = {}
_CANCELLED: set[str] = set()
logger = logging.getLogger(__name__)


def _metrics(children: list[dict]) -> dict:
    """只累计可以跨样本求和的计数；百分位和速率保留在场景/档位明细中。"""
    result = {
        key: sum((child.get("metrics") or {}).get(key) or 0 for child in children)
        for key in (
            "total_requests", "success", "failed", "input_tokens_total", "output_tokens_total",
            "cached_tokens_total", "completion_tokens_total",
        )
    }
    result["scenarios"] = copy.deepcopy(children)
    return result


def _tier_counts(tiers: list[dict]) -> dict:
    result = _metrics([{"metrics": tier.get("metrics") or {}} for tier in tiers])
    result.pop("scenarios", None)
    result["sweep_tiers"] = copy.deepcopy(tiers)
    result["tiers_planned"] = len(tiers)
    result["tiers_completed"] = sum(tier.get("status") in ("completed", "failed") for tier in tiers)
    for key in ("rps", "tokens_per_sec_avg"):
        values = [(tier.get("metrics") or {}).get(key) for tier in tiers
                  if (tier.get("metrics") or {}).get(key) is not None]
        if values:
            result[key] = round(max(values), 2)
    return result


async def _prepare(project: Any, snapshot: dict, worker: Any | None = None) -> dict:
    config = engine.normalize_config(snapshot["category"], snapshot["config"])
    from . import perf_capacity
    if perf_capacity.is_capacity(config):
        return config
    if snapshot["category"] not in ("llm", "agent", "business"):
        raise engine.PerfConfigError("未知性能场景类别")
    async with async_session_factory() as db:
        if snapshot["category"] == "llm":
            config = await engine._resolve_llm_profile(db, project.id, snapshot["config"], config)
            if worker is None:
                await engine._precheck_llm_target(config)
            return await engine._materialize_llm_dataset(
                db, project.id, config, project.identifier, snapshot["scenario_identifier"],
            )
        return await engine._materialize_inline_dataset(db, project.id, config, snapshot["category"])


async def _progress(run: Any, children: list[dict], started_at: datetime,
                    current: dict | None = None) -> None:
    async with async_session_factory() as db:
        current_run = await db.get(engine.PerfRun, run.id)
        if not current_run:
            return
        current_run.metrics = _metrics(children)
        if current:
            current_run.metrics.update(current)
        current_run.config = {**(current_run.config or {}), "scenarios": copy.deepcopy(children)}
        current_run.duration_ms = int((datetime.now(timezone.utc) - started_at).total_seconds() * 1000)
        await db.commit()


def _status(children: list[dict], cancelled: bool = False) -> str:
    if cancelled:
        return "cancelled"
    if not children:
        return "error"
    statuses = {child.get("status") for child in children}
    if statuses & {"failed", "error"}:
        return "failed"
    return "completed"


async def _finalise(run: Any, project_identifier: str, children: list[dict], snapshots: list[dict],
                    started_at: datetime, *, cancelled: bool = False) -> None:
    from . import perf_report

    # 逐个场景补齐未开始执行的明细，不能用未登记的空数组冒充整次完成。
    known = {child.get("scenario_id") for child in children}
    for index, snapshot in enumerate(snapshots):
        if snapshot["scenario_id"] in known:
            continue
        children.append({
            "scenario_id": snapshot["scenario_id"], "scenario_identifier": snapshot["scenario_identifier"],
            "name": snapshot["name"], "category": snapshot["category"], "scenario_index": index,
            "status": "cancelled" if cancelled else "error", "metrics": {}, "config": {},
            "thresholds": snapshot["thresholds"],
            "error_message": "用户取消，场景未执行" if cancelled else "场景未执行，未取得原子结果",
        })
    children.sort(key=lambda child: child.get("scenario_index") if child.get("scenario_index") is not None else -1)
    async with async_session_factory() as db:
        current = await db.get(engine.PerfRun, run.id)
        if not current:
            return
        current.metrics = _metrics(children)
        if len(children) == 1 and children[0].get("sweep_tiers") is not None:
            current.metrics.update({
                "sweep_tiers": copy.deepcopy(children[0]["sweep_tiers"]),
                "tiers_planned": len(children[0]["sweep_tiers"]),
                "tiers_completed": children[0].get("tiers_completed", 0),
            })
        current.config = {**(current.config or {}), "scenarios": copy.deepcopy(children)}
        current.finished_at = datetime.now(timezone.utc)
        current.duration_ms = int((current.finished_at - started_at).total_seconds() * 1000)
        current.status = _status(children, cancelled)
        current.failure_reasons = [
            f"{child['name']}: {reason}" for child in children for reason in child.get("failure_reasons") or []
        ]
        message = "\n".join(child["error_message"] for child in children if child.get("error_message"))
        current.error_message = ("用户取消；已保留实际执行的部分结果" + (f"\n{message}" if message else "")) if cancelled else message or None
        await db.commit()
        publish_error = None
        try:
            from . import perf_capacity
            source_report = None
            if len(children) == 1 and perf_capacity.is_capacity(children[0].get("config")):
                source_report = perf_capacity.publish_source_report(current, project_identifier, children)
                if source_report is None:
                    raise RuntimeError("原产能框架未生成可核验的固定报告；保留原始证据，不以通用积压报告替代")
            current.report_path = source_report or await asyncio.to_thread(
                perf_report.render_operation_report, current, project_identifier=project_identifier,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("性能父运行报告发布失败 run=%s", current.identifier)
            publish_error = f"{type(exc).__name__}: {exc}"
            current.status = "failed"
            current.error_message = "汇总报告发布失败: " + "\n".join(filter(None, [
                current.error_message, publish_error,
            ]))
        current.config = {**(current.config or {}), "publish_error": publish_error}
        # selected_scenarios 保持脱敏，child.config 也只保存脱敏后的执行快照。
        await db.commit()


async def execute_operation(run: Any, project: Any, snapshots: list[dict]) -> None:
    from . import perf_script

    started_at = datetime.now(timezone.utc)
    children: list[dict] = []
    cancelled = False
    _CONTEXT[str(run.id)] = {"scenario_index": None, "current_tier": None,
                             "tiers_planned": None, "tiers_completed": 0}
    async with async_session_factory() as db:
        await engine._start_gpu_monitor_if_configured(db, project.id, str(run.id))
        worker = None
        if getattr(run, "worker_id", None):
            from deeptutor.testlab_backend.services.perf_workers import resolve_worker
            worker = await resolve_worker(db, project, run.worker_id)
    try:
        for index, snapshot in enumerate(snapshots):
            category = snapshot["category"]
            child = {
                "scenario_id": snapshot["scenario_id"], "scenario_identifier": snapshot["scenario_identifier"],
                "name": snapshot["name"], "category": category, "scenario_index": index,
                "status": "running", "metrics": {}, "config": {}, "thresholds": snapshot["thresholds"],
            }
            children.append(child)
            if str(run.id) in _CANCELLED:
                cancelled = True
                break
            tiers: list[dict] = []
            levels: list[int | None] = [None]
            config: dict = {}
            try:
                config = await _prepare(project, snapshot, worker=worker)
                levels = config.pop("sweep_tiers", None) or [None]
                threshold_aborted = False
                for level_index, level in enumerate(levels):
                    if str(run.id) in _CANCELLED:
                        cancelled = True
                        break
                    if threshold_aborted:
                        # 引擎设置的 cancel_event 同时用于阈值中止；只有当前父运行的
                        # 取消标记才代表用户取消，不能据此误标或继续后续档位。
                        break
                    if level_index and int(config.get("cooldown_seconds") or 0):
                        await asyncio.sleep(int(config["cooldown_seconds"]))
                    tier_config = dict(config)
                    tier_config["concurrency"] = level if level is not None else config.get("concurrency", 1)
                    if cancelled:
                        break
                    child["config"] = engine.mask_config(category, tier_config)
                    if len(levels) > 1:
                        child["sweep"] = {"tiers": levels}
                    child_id = f"{run.id}:{index}:{level_index}"
                    live = engine._new_live(str(run.id), category, tier_config)
                    live.started_perf = time.perf_counter()
                    _LIVE[str(run.id)] = live
                    engine.LIVE[str(run.id)] = live
                    _CONTEXT[str(run.id)] = {
                        "scenario_index": index, "scenario_identifier": snapshot["scenario_identifier"],
                        "scenario_name": snapshot["name"], "current_tier": level,
                        "tiers_planned": len(levels), "tiers_completed": len(tiers),
                    }
                    await _progress(run, children, started_at, _CONTEXT[str(run.id)])
                    try:
                        script = None
                        if category != "agent":
                            scenario = SimpleNamespace(**snapshot, identifier=snapshot["scenario_identifier"])
                            script = await perf_script.write_scenario_script(scenario, project.identifier, tier_config)
                        metrics, error = await engine._collect_child(
                            child_id, live, category, tier_config, snapshot["thresholds"], script,
                            project.identifier, f"{run.identifier}-S{index + 1}" + (f"-C{level}" if level is not None else ""),
                            worker=worker, scenario_identifier=snapshot["scenario_identifier"],
                        )
                        aborted_reasons = [str(reason) for reason in (metrics or {}).get("aborted_by_thresholds") or []]
                        # 旧本机引擎支持阈值中止；已完成的远端测量不因未达标跳过后续核准档。
                        threshold_aborted = bool(aborted_reasons) and worker is None
                        user_cancelled = str(run.id) in _CANCELLED
                        cancelled = cancelled or user_cancelled
                        result = _normal_metrics(metrics)
                        reasons = list(dict.fromkeys([
                            *aborted_reasons, *engine.check_thresholds(snapshot["thresholds"], result or {}),
                        ]))
                        error_message = "\n".join(filter(None, [error, *aborted_reasons])) or None
                        tier = {
                            "identifier": f"{run.identifier}-S{index + 1}-C{level if level is not None else 1}",
                            "concurrency": tier_config["concurrency"], "metrics": result or {},
                            "error_message": error_message, "error": error, "failure_reasons": reasons,
                            "duration_ms": round((time.perf_counter() - live.started_perf) * 1000),
                            "scenario_id": snapshot["scenario_id"],
                            "status": ("cancelled" if user_cancelled and not threshold_aborted else "error"
                                       if error or result is None else "failed" if reasons else "completed"),
                        }
                        tiers.append(tier)
                        if cancelled or threshold_aborted:
                            break
                        # 预检、结果校验等失败没有产生可测负载。保留该异常终态，
                        # 不派发后续并发档，更不能将立即失败视为自动重试。
                        if result is None or int(result.get("total_requests") or 0) <= 0:
                            break
                    finally:
                        _LIVE.pop(str(run.id), None)
                        engine.LIVE.pop(str(run.id), None)
                if levels[0] is not None:
                    child["sweep_tiers"] = copy.deepcopy(tiers)
                    child["metrics"] = _tier_counts(tiers)
                elif tiers:
                    child["concurrency"] = tiers[0]["concurrency"]
                    child["metrics"] = dict(tiers[0]["metrics"])
                child["failure_reasons"] = [reason for tier in tiers for reason in tier["failure_reasons"]]
                child["error_message"] = "\n".join(tier["error_message"] for tier in tiers if tier["error_message"]) or None
                statuses = {tier["status"] for tier in tiers}
                child["status"] = ("cancelled" if cancelled and "error" not in statuses else "error"
                                   if "error" in statuses or not tiers else "failed" if "failed" in statuses else "completed")
                await _progress(run, children, started_at)
            except asyncio.CancelledError:
                cancelled = True
                child["status"] = "cancelled"
                child["error_message"] = "用户取消"
                raise
            except Exception as exc:  # noqa: BLE001
                child["status"] = "error"
                child["error_message"] = f"{type(exc).__name__}: {exc}"
                child["metrics"] = _tier_counts(tiers) if len(levels) > 1 else (
                    dict(tiers[0]["metrics"]) if tiers else {}
                )
                if levels[0] is not None:
                    child["sweep_tiers"] = copy.deepcopy(tiers)
                await _progress(run, children, started_at)
    finally:
        await engine._stop_gpu_monitor_and_save(str(run.id))
        # 阈值中止、原子错误、取消和正常结束都只走一次公开报告发布。
        await asyncio.shield(_finalise(run, project.identifier, children, snapshots, started_at, cancelled=cancelled))
        _LIVE.pop(str(run.id), None)
        engine.LIVE.pop(str(run.id), None)
        _CONTEXT.pop(str(run.id), None)
        _CANCELLED.discard(str(run.id))


def _normal_metrics(metrics: dict | None) -> dict | None:
    if metrics is None:
        return None
    result = dict(metrics)
    total = int(result.get("total_requests") or 0)
    failed = int(result.get("failed") or 0)
    if "success" not in result:
        result["success"] = max(0, total - failed)
    result["failed"] = failed
    result["total_requests"] = total
    result["error_rate"] = round(failed * 100 / total, 2) if total else 0.0
    return result


def operation_snapshot(run_id: str) -> dict | None:
    live = _LIVE.get(str(run_id))
    if live is None:
        return None
    snapshot = engine.live_snapshot(str(run_id)) or {"running": True, "engine": live.exec_engine}
    snapshot.update(_CONTEXT.get(str(run_id)) or {})
    return snapshot


async def cancel_operation(run_id: str) -> None:
    _CANCELLED.add(str(run_id))
    live = _LIVE.get(str(run_id))
    if live is not None:
        await engine._signal_live_cancel(live)


__all__ = ["execute_operation", "cancel_operation", "operation_snapshot"]
