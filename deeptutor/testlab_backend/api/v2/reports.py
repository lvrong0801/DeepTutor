"""
测试报告统计路由

报告页按测试类别聚合,提供四类:
- api:API 测试(api_tests / api_test_runs)
- web:Web 自动化测试(web_tests / web_test_runs)
- app:Android 测试(android_test_scenarios / android_test_runs)
- perf:性能测试(perf_scenarios / perf_runs)

每个类别返回:用例(套件)总数、范围内运行次数、通过率、平均执行时长、最近运行记录。
"""

import re
import shutil
from datetime import datetime, timedelta, timezone
from typing import Any
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import FileResponse
from sqlalchemy import func, select

from deeptutor.testlab_backend.api.deps import CurrentUserIdDep, DbSessionDep
from deeptutor.testlab_backend.models.android_test import AndroidTestRun, AndroidTestScenario
from deeptutor.testlab_backend.models.api_case import APICase
from deeptutor.testlab_backend.models.api_test import APITest, APITestRun
from deeptutor.testlab_backend.models.perf_test import PerfRun, PerfScenario
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.web_test import WebTest, WebTestRun
from deeptutor.testlab_backend.services import perf_report
from deeptutor.testlab_backend.services.allure_report import resolve_report_file, run_results_dir
from deeptutor.testlab_backend.services.webtest_workspace import webtest_root


def _report_file(run: Any, kind: str, project_identifier: str | None = None) -> Path | None:
    """四类报告都按项目 ID + 当前运行 ID 校验磁盘归属，不依赖调用方补临时属性。"""
    project_identifier = project_identifier or getattr(run, "_project_identifier", "")
    if not project_identifier:
        return None
    if kind == "androidtest":
        from deeptutor.testlab_backend.services.android_runner import report_root
        candidate = (report_root(project_identifier, run.identifier) / "index.html").resolve()
        expected_dir = report_root(project_identifier, run.identifier).resolve()
    elif kind == "perftest":
        # 新父运行直接位于性能报告根；历史 Allure 路径仍从原位置读取。
        if (getattr(run, "config", None) or {}).get("scope") == "operation":
            candidate = perf_report.existing_report_file(run, project_identifier)
            return candidate if candidate.is_file() else None
        return resolve_report_file(run.report_path, kind) if run.report_path else None
    else:
        if not run.report_path:
            return None
        candidate = resolve_report_file(run.report_path, kind)
        if candidate is None:
            return None
        expected_dir = candidate.parent.resolve()
        expected_relative = f"allure-reports/{project_identifier}/{run.identifier}/index.html"
        if run.report_path != expected_relative or expected_dir.name != run.identifier or expected_dir.parent.name != project_identifier:
            return None
        return candidate
    try:
        candidate.relative_to(expected_dir)
    except ValueError:
        return None
    return candidate if candidate.is_file() else None

router = APIRouter()

RANGE_DAYS = {"7d": 7, "30d": 30, "90d": 90}


def _range_start(range_key: str) -> datetime | None:
    days = RANGE_DAYS.get(range_key)
    if days is None:
        return None
    return datetime.now(timezone.utc) - timedelta(days=days)


async def _get_selected_scenarios(db, project: Project, run: Any, model: Any, id_key: str) -> list[Any]:
    """重跑只按父运行保存的 ID 重新读取当前项目配置，不回放结果或已脱敏密钥。"""
    stored = getattr(run, "execution_config", None)
    if stored is None:
        stored = getattr(run, "config", None)
    snapshots = [item for item in (stored or {}).get("selected_scenarios") or []
                 if isinstance(item, dict)]
    ids = []
    for item in snapshots:
        try:
            ids.append(UUID(str(item[id_key])))
        except (KeyError, TypeError, ValueError):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "父运行缺少有效的场景选择，无法重新执行")
    if not ids:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "该运行没有可重新执行的场景选择")
    rows = list((await db.execute(select(model).where(
        model.id.in_(ids), model.project_id == project.id,
    ))).scalars().all())
    by_id = {str(row.id): row for row in rows}
    if any(str(item_id) not in by_id for item_id in ids):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "原运行中的场景已删除或不属于本项目，无法重新执行")
    return [by_id[str(item_id)] for item_id in ids]


def _can_rerun(run: Any, config: dict, *, kind: str | None = None) -> bool:
    """列表、详情和重跑接口共用同一契约，空快照不能仅凭 scope 开启重跑。"""
    if run.status in ("running", "pending"):
        return False
    selected = (config or {}).get("selected_scenarios")
    selection_key = "web_test_id" if kind == "webtest" else "scenario_id"
    selected = [
        item for item in selected or []
        if isinstance(item, dict) and _valid_selection_id(item.get(selection_key))
    ]
    if (config or {}).get("scope") == "operation":
        return bool(selected)
    if kind == "webtest":
        return bool(getattr(run, "web_test_id", None) or (config or {}).get("script_path"))
    if kind == "apitest":
        return bool((config or {}).get("case_no")
                    or ((config or {}).get("source") == "chat" and (config or {}).get("script_path")))
    return False


def _valid_selection_id(value: Any) -> bool:
    try:
        UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return False
    return True


def _operation_brief(run: Any, config: dict, *, performance: bool = False,
                     kind: str | None = None) -> dict[str, Any]:
    if (config or {}).get("scope") != "operation":
        return {}
    children = config.get("scenarios") or (run.metrics or {}).get("scenarios") or [] if performance else config.get("scenarios") or []
    selected = config.get("selected_scenarios") or []
    return {
        "name": config.get("batch_name") or getattr(run, "name", None) or run.identifier,
        "scope": "operation",
        "scenario_count": len(selected) or len(children) or int(config.get("scenario_count") or 1),
        "can_rerun": _can_rerun(run, config, kind=kind),
        "scenarios": [{key: child.get(key) for key in (
            "scenario_id", "scenario_identifier", "scenario_name", "name", "category", "status",
            "total", "passed", "failed", "skipped", "duration_ms", "error_message", "metrics",
            "failure_reasons", "sweep_tiers",
        )} for child in children],
    }


async def _category_report(db, pid, since, test_model, run_model, run_test_fk, kind: str,
                            run_limit: int = 20, project_identifier: str = "") -> dict[str, Any]:
    """单次操作始终一条公开运行；明细和报告可用性来自同一父记录。"""
    total_tests = (
        await db.execute(
            select(func.count()).select_from(test_model).where(test_model.project_id == pid)
        )
    ).scalar_one()

    range_cond = run_model.created_at >= since if since else True

    total_runs, passed_sum, failed_sum, avg_ms = (
        await db.execute(
            select(
                func.count(),
                func.coalesce(func.sum(run_model.passed_tests), 0),
                func.coalesce(func.sum(run_model.failed_tests), 0),
                func.avg(run_model.duration_ms),
            ).where(run_model.project_id == pid, range_cond)
        )
    ).one()

    executed = passed_sum + failed_sum
    pass_rate = round(passed_sum * 100 / executed, 1) if executed else 0.0

    run_rows = (
        await db.execute(
            select(run_model, test_model.name)
            .join(test_model, test_model.id == run_test_fk, isouter=True)
            .where(run_model.project_id == pid, range_cond)
            .order_by(run_model.created_at.desc())
            .limit(run_limit)
        )
    ).all()

    run_stats = [
        {
            "id": str(run.id),
            "identifier": run.identifier,
            "name": (run.execution_config or {}).get("batch_name") or test_name or run.identifier,
            "category": "android" if kind == "androidtest" else kind.removesuffix("test"),
            "scope": (run.execution_config or {}).get("scope"),
            "scenario_count": (run.execution_config or {}).get("scenario_count") or 1,
            **_operation_brief(run, run.execution_config or {}, kind=kind),
            "passed": run.passed_tests,
            "failed": run.failed_tests,
            "skipped": run.skipped_tests,
            "total": run.total_tests,
            "status": run.status,
            "duration_ms": run.duration_ms,
            "created_at": run.created_at.isoformat() if run.created_at else None,
            "can_rerun": _can_rerun(run, run.execution_config or {}, kind=kind),
            "has_report": _report_file(run, kind, project_identifier) is not None,
        }
        for run, test_name in run_rows
    ]

    return {
        "total_tests": total_tests,
        "total_runs": total_runs,
        "pass_rate": pass_rate,
        "avg_execution_ms": round(avg_ms) if avg_ms is not None else None,
        "run_stats": run_stats,
    }


async def _app_category_report(db, pid, since, project_identifier: str, run_limit: int) -> dict[str, Any]:
    """APP 测试与其他类别共用父运行计数和逐用例通过率。"""
    result = await _category_report(
        db, pid, since, AndroidTestScenario, AndroidTestRun,
        AndroidTestRun.scenario_id, "androidtest", run_limit, project_identifier,
    )
    # 列表已按项目和运行 ID 检查报告归属，不再逐条读取数据库覆盖序列化结果。
    return result


async def _perf_category_report(db, pid, since, project_identifier: str, run_limit: int = 20, perf_category: str | None = None) -> dict[str, Any]:
    """性能测试:场景总数 + 范围运行聚合(completed/failed 即通过率) + 最近运行记录

    同一 group_id 的多场景批量执行合并为一条记录(name 显示 "X 等 N 个场景"),
    children 字段给出每条场景run的简要指标,供前端弹窗分层展示。
    """
    total_tests = (
        await db.execute(
            select(func.count())
            .select_from(PerfScenario)
            .where(PerfScenario.project_id == pid)
            .where(PerfScenario.category == perf_category if perf_category else True)
        )
    ).scalar_one()

    range_cond = PerfRun.created_at >= since if since else True

    all_runs = (
        await db.execute(
            select(PerfRun).where(PerfRun.project_id == pid, range_cond).order_by(PerfRun.created_at.desc())
        )
    ).scalars().all()
    logical_runs: dict[str, list[PerfRun]] = {}
    for r in all_runs:
        logical_runs.setdefault(str(r.group_id or r.id), []).append(r)
    if perf_category:
        from deeptutor.testlab_backend.services.perf_domains import run_domains
        # Preserve the whole logical group after deciding whether it belongs
        # here; filtering child rows first would create partial mixed reports.
        logical_runs = {key: rows for key, rows in logical_runs.items()
                        if perf_category in run_domains(rows[0])}
    total_runs = len(logical_runs)
    completed_n = failed_n = 0
    durations = []
    for rows in logical_runs.values():
        statuses = {r.status for r in rows}
        if "running" in statuses:
            continue
        if statuses & {"failed", "error"}:
            failed_n += 1
        elif statuses == {"cancelled"}:
            continue
        else:
            completed_n += 1
        duration = max((r.duration_ms or 0 for r in rows), default=0)
        if any(r.duration_ms is not None for r in rows):
            durations.append(duration)
    executed = completed_n + failed_n
    pass_rate = round(completed_n * 100 / executed, 1) if executed else 0.0
    avg_ms = sum(durations) / len(durations) if durations else None

    # 先按完整 group 计算，再截断公开窗口；不能把一个历史组截成两组重复计数。
    run_rows = all_runs

    def _brief(run: PerfRun) -> dict[str, Any]:
        # 没有历史 HTML 时，report 接口按本运行快照补建；无需预扫描做事后生成。
        has_perf_report = run.status not in {"running", "pending"}
        m = run.metrics or {}
        return {
            "id": str(run.id),
            "identifier": run.identifier,
            "name": run.name,
            "category": run.category,
            "status": run.status,
            "duration_ms": run.duration_ms,
            "created_at": run.created_at.isoformat() if run.created_at else None,
            "has_perf_report": has_perf_report,
            "rps": m.get("rps"),
            "p95_ms": m.get("p95_ms"),
            "error_rate": m.get("error_rate"),
        }

    def _group_stat(gid: str, runs: list[PerfRun]) -> dict[str, Any]:
        runs = sorted(runs, key=lambda r: r.created_at or r.id.bytes)
        children = [_brief(r) for r in runs]
        first = runs[0]
        total = len(runs)
        completed = sum(1 for r in runs if r.status == "completed")
        failed = sum(1 for r in runs if r.status in ("failed", "error"))
        skipped = sum(1 for r in runs if r.status == "cancelled")
        name = re.sub(r"\s*·\s*\d{2}-\d{2} \d{2}:\d{2}:\d{2}\s*$", "", first.name)
        if total > 1:
            name = f"{name} 等 {total} 个场景"
        # A partially active batch has no closed aggregate report yet.
        has_perf_report = not any(r.status in {"running", "pending"} for r in runs)
        latest = max((r.created_at for r in runs if r.created_at), default=None)
        return {
            "id": f"group-{gid}",
            "identifier": first.identifier + (f" 等 {total} 条" if total > 1 else ""),
            "name": name,
            "passed": completed,
            "failed": failed,
            "skipped": skipped,
            "total": total,
            "is_group": True,
            "children": children,
            "status": "running"
            if any(r.status == "running" for r in runs)
            else ("failed" if failed else ("cancelled" if skipped == total else "completed")),
            "duration_ms": max((r.duration_ms or 0) for r in runs) or None,
            "created_at": latest.isoformat() if latest else None,
            "has_perf_report": has_perf_report,
            "has_report": has_perf_report,
        }

    grouped: dict[str, list[PerfRun]] = {}
    singles: list[PerfRun] = []
    for r in run_rows:
        if r.group_id:
            grouped.setdefault(r.group_id, []).append(r)
        else:
            singles.append(r)

    run_stats: list[dict[str, Any]] = [_group_stat(g, runs) for g, runs in grouped.items()]
    for r in singles:
        brief = _brief(r)
        brief.update(
            {
                "passed": 1 if r.status == "completed" else 0,
                "failed": 1 if r.status in ("failed", "error") else 0,
                "skipped": 1 if r.status == "cancelled" else 0,
                "total": 1,
                "is_group": False,
                "children": [],
                **_operation_brief(r, r.config or {}, performance=True),
                "has_report": brief["has_perf_report"] or _report_file(r, "perftest", project_identifier) is not None,
            }
        )
        run_stats.append(brief)
    run_stats.sort(key=lambda s: s.get("created_at") or "", reverse=True)
    run_stats = run_stats[:run_limit]

    return {
        "total_tests": total_tests,
        "total_runs": total_runs,
        "pass_rate": pass_rate,
        "avg_execution_ms": round(avg_ms) if avg_ms is not None else None,
        "run_stats": run_stats,
    }


async def _resolve_project(db, project_identifier: str) -> Project:
    project_stmt = select(Project).where(Project.identifier == project_identifier)
    project = (await db.execute(project_stmt)).scalar_one_or_none()
    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"项目 {project_identifier} 不存在",
        )
    return project


@router.get("/projects/{project_identifier}/reports/summary")
async def get_reports_summary(
    project_identifier: str,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
    range: str = "7d",
    run_limit: int = 20,
    perf_category: str | None = None,
):
    """报告页汇总:按测试类别(API / Web / APP)返回概览与运行记录;run_limit 控制各类别运行列表返回条数"""
    project = await _resolve_project(db, project_identifier)

    since = _range_start(range)
    pid = project.id
    run_limit = max(1, min(run_limit, 500))
    if perf_category not in {None, "llm", "business"}:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "性能报告类别只能为 llm 或 business")

    return {
        "range": range,
        "categories": {
            "api": await _category_report(
                db, pid, since, APITest, APITestRun, APITestRun.api_test_id, "apitest", run_limit, project.identifier
            ),
            "web": await _category_report(
                db, pid, since, WebTest, WebTestRun, WebTestRun.web_test_id, "webtest", run_limit, project.identifier
            ),
            "app": await _app_category_report(db, pid, since, project.identifier, run_limit),
            "perf": await _perf_category_report(db, pid, since, project.identifier, run_limit, perf_category),
        },
    }


async def _get_run(db, project: Project, run_id: str) -> APITestRun:
    run, _ = await _get_run_any(db, project, run_id)
    return run  # type: ignore[return-value]


async def _get_run_any(db, project: Project, run_id: str):
    """兼容旧 Web/API/Perf 与 Android 新父运行，返回 (run, kind)。"""
    try:
        run_uuid = UUID(run_id)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="运行记录不存在")
    run = await db.get(APITestRun, run_uuid)
    if run and run.project_id == project.id:
        return run, "apitest"
    web_run = await db.get(WebTestRun, run_uuid)
    if web_run and web_run.project_id == project.id:
        return web_run, "webtest"
    perf_run = await db.get(PerfRun, run_uuid)
    if perf_run and perf_run.project_id == project.id:
        perf_run._project_identifier = project.identifier
        return perf_run, "perftest"
    android_run = await db.get(AndroidTestRun, run_uuid)
    if android_run and android_run.project_id == project.id:
        android_run._project_identifier = project.identifier
        return android_run, "androidtest"
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="运行记录不存在")


@router.get("/projects/{project_identifier}/reports/runs/{run_id}")
async def get_run_detail(
    project_identifier: str,
    run_id: str,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    """单次运行详情:计数、逐用例结果(execution_config.cases)、失败信息、报告可用性"""
    project = await _resolve_project(db, project_identifier)
    run, kind = await _get_run_any(db, project, run_id)
    report_file = _report_file(run, kind, project.identifier)

    if kind == "perftest":
        # 已结束的单运行/父运行由 report 接口从本运行保存的快照补建；
        # 原始 HTML 和旧 Allure 仍按项目、运行编号校验归属。
        has_report = report_file is not None or run.status not in {"running", "pending"}
        details = _operation_brief(run, run.config or {}, performance=True, kind=kind)
        return {
            "id": str(run.id),
            "identifier": run.identifier,
            "name": run.name,
            **details,
            "status": run.status,
            "total": 1,
            "passed": 1 if run.status == "completed" else 0,
            "failed": 1 if run.status in ("failed", "error") else 0,
            "skipped": 1 if run.status == "cancelled" else 0,
            "duration_ms": run.duration_ms,
            "created_at": run.created_at.isoformat() if run.created_at else None,
            "error_message": run.error_message,
            "execution_config": {
                **(run.config or {}), "metrics": run.metrics or {},
                "scenarios": (run.config or {}).get("scenarios") or (run.metrics or {}).get("scenarios") or [],
            },
            "scope": (run.config or {}).get("scope"),
            "scenario_count": len((run.config or {}).get("selected_scenarios") or []) or 1,
            "can_rerun": details.get("can_rerun", False),
            "has_report": has_report,
            "has_junit": False,
        }

    details = _operation_brief(run, run.execution_config or {}, kind=kind)
    if kind == "androidtest":
        test_name = (run.execution_config or {}).get("batch_name") or run.identifier
    elif kind == "apitest":
        test_name = (
            await db.execute(select(APITest.name).where(APITest.id == run.api_test_id))
        ).scalar_one_or_none()
    else:
        test_name = (
            await db.execute(select(WebTest.name).where(WebTest.id == run.web_test_id))
        ).scalar_one_or_none()

    has_report = report_file is not None
    has_junit = _junit_file(run, project.identifier, kind) is not None
    return {
        **details,
        "has_junit": has_junit,
        "id": str(run.id),
        "identifier": run.identifier,
        "name": test_name or run.identifier,
        "status": run.status,
        "total": run.total_tests,
        "passed": run.passed_tests,
        "failed": run.failed_tests,
        "skipped": run.skipped_tests,
        "duration_ms": run.duration_ms,
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "error_message": run.error_message,
        "execution_config": run.execution_config or {},
        "can_rerun": _can_rerun(run, run.execution_config or {}, kind=kind),
        "has_report": has_report,
    }


@router.post("/projects/{project_identifier}/reports/runs/{run_id}/rerun")
async def rerun_api_run(
    project_identifier: str,
    run_id: str,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    """重新执行该次运行对应的用例脚本(按 execution_config.case_no 找回用例)"""
    project = await _resolve_project(db, project_identifier)
    run, kind = await _get_run_any(db, project, run_id)

    config = getattr(run, "config", None) if kind == "perftest" else getattr(run, "execution_config", None)
    if (config or {}).get("scope") == "operation":
        if run.status in ("running", "pending"):
            raise HTTPException(status.HTTP_409_CONFLICT, "该父运行尚未结束，不能重复发起")
        if kind == "perftest":
            from deeptutor.testlab_backend.services import perf_runner
            scenarios = await _get_selected_scenarios(db, project, run, PerfScenario, "scenario_id")
            result, wait = await perf_runner.start_runs(db, project, scenarios)
            return {**result, "parent_run_id": result["run_id"]}
        if kind == "webtest":
            from deeptutor.testlab_backend.services.test_execution_aggregation import execute_web_suites
            tests = await _get_selected_scenarios(db, project, run, WebTest, "web_test_id")
            options = {key: (run.execution_config or {}).get(key) for key in ("base_url", "headless", "timeout")}
            result = await execute_web_suites(db, project, tests, execution_config={k: v for k, v in options.items() if v is not None})
        elif kind == "androidtest":
            from deeptutor.testlab_backend.services.android_operation import execute_android_scenarios
            scenarios = await _get_selected_scenarios(db, project, run, AndroidTestScenario, "scenario_id")
            options = {key: run.execution_config.get(key) for key in ("device_id", "timeout")}
            result = await execute_android_scenarios(db, project, scenarios, execution_config={k: v for k, v in options.items() if v is not None})
        else:
            result = None
        if result is not None:
            return {**result, "parent_run_id": result["run_id"]}
        if kind == "apitest":
            from deeptutor.testlab_backend.models.api_scenario import APIScenario
            from deeptutor.testlab_backend.services.test_execution_aggregation import execute_api_scenarios
            scenarios = await _get_selected_scenarios(db, project, run, APIScenario, "scenario_id")
            cases = (await db.execute(select(APICase).where(
                APICase.project_id == project.id, APICase.scenario.in_([s.name for s in scenarios]),
            ))).scalars().all()
            result = await execute_api_scenarios(db, project, scenarios, list(cases))
            return {**result, "parent_run_id": result["run_id"]}
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "不支持的聚合运行类型")
    if kind == "perftest":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "历史性能压测请从性能测试场景页重新发起")
    if kind == "webtest":
        from deeptutor.testlab_backend.services import web_case_runner

        web_test = await db.get(WebTest, run.web_test_id)
        if not web_test:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="该运行记录对应的 Web 用例已不存在,无法重新执行",
            )
        result = await web_case_runner.execute_web_suite(db, project, web_test)
        if "run_id" not in result:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=result.get("error", "执行失败"),
            )
        return result

    case_no = (run.execution_config or {}).get("case_no")
    if not case_no:
        from pathlib import Path

        from deeptutor.testlab_backend.services import api_case_runner as case_runner
        from deeptutor.testlab_backend.services.api_case_pipeline import _APITEST_ROOT

        cfg = run.execution_config or {}
        if cfg.get("source") == "chat" and cfg.get("script_path"):
            result = await case_runner.record_chat_script_run(
                db, project, script_abs=Path(cfg["script_path"])
                if Path(cfg["script_path"]).is_absolute()
                else _APITEST_ROOT / cfg["script_path"]
            )
            if "run_id" not in result:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=result.get("error", "执行失败"),
                )
            return result
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="该运行记录缺少用例信息,无法重新执行",
        )

    case = (
        await db.execute(
            select(APICase).where(
                APICase.project_id == project.id,
                APICase.case_no == case_no,
            )
        )
    ).scalar_one_or_none()
    if not case:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"用例 {case_no} 已不存在,无法重新执行",
        )

    from deeptutor.testlab_backend.services import api_case_runner as case_runner

    result = await case_runner.execute_case_script(db, project, case)
    if "run_id" not in result:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=result.get("error", "执行失败"),
        )
    return result


@router.get("/projects/{project_identifier}/reports/runs/{run_id}/allure")
async def get_run_allure_report(
    project_identifier: str,
    run_id: str,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
    download: bool = False,
):
    """返回该次运行的 Allure 单文件 HTML；download=true 时下载为附件。"""
    project = await _resolve_project(db, project_identifier)
    run, kind = await _get_run_any(db, project, run_id)

    report_file = _report_file(run, kind, project.identifier)
    if not report_file:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="该次运行没有可用的测试报告",
        )
    if download:
        return FileResponse(report_file, media_type="text/html", filename=f"{run.identifier}.html")
    return FileResponse(report_file, media_type="text/html")


def _junit_file(run: Any, project_identifier: str, kind: str) -> Path | None:
    """JUnit 仅来自项目下当前父运行的固定目录；XML 不需先有一份 HTML。"""
    if kind == "androidtest":
        from deeptutor.testlab_backend.services.android_runner import report_root
        parent = report_root(project_identifier, run.identifier).resolve()
        candidate = (parent / "junit.xml").resolve()
        try:
            candidate.relative_to(parent)
        except ValueError:
            return None
        return candidate if candidate.is_file() else None
    if kind != "webtest" or not isinstance(run, WebTestRun):
        return None
    config = run.execution_config or {}
    expected = f"allure-reports/{project_identifier}/{run.identifier}/junit.xml"
    if config.get("junit_path") != expected:
        return None
    root = webtest_root().resolve()
    candidate = (root / expected).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


def _project_identifier(project: Project) -> str:
    """项目标识符作为磁盘目录的一部分，必须符合创建时的安全命名边界。"""
    identifier = getattr(project, "identifier", None)
    if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", identifier):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="运行记录不存在")
    return identifier


@router.get("/projects/{project_identifier}/reports/runs/{run_id}/junit")
async def get_run_junit_report(
    project_identifier: str,
    run_id: str,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    project = await _resolve_project(db, project_identifier)
    run, kind = await _get_run_any(db, project, run_id)
    if kind not in ("webtest", "androidtest"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="该测试类型不支持 JUnit 下载")
    junit_file = _junit_file(run, _project_identifier(project), kind)
    if junit_file is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="该次运行没有可用的 JUnit 报告")
    return FileResponse(junit_file, media_type="application/xml", filename=f"{run.identifier}.xml")


@router.delete("/projects/{project_identifier}/reports/runs/{run_id}")
async def delete_run(
    project_identifier: str,
    run_id: str,
    current_user_id: CurrentUserIdDep,
    db: DbSessionDep,
):
    """删除单次运行记录,连带磁盘 allure 产物(原始结果目录 + 单文件报告目录)"""
    project = await _resolve_project(db, project_identifier)
    run, kind = await _get_run_any(db, project, run_id)

    if run.status in ("running", "pending"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="运行中的记录禁止删除,请先取消",
        )

    # 路径仅由当前项目和运行 ID 推导；不信任结果快照中的任意磁盘路径。
    report_dir = _report_file(run, kind, project.identifier)
    if kind == "androidtest":
        from deeptutor.testlab_backend.services.android_runner import report_root
        report_dir = report_root(project.identifier, run.identifier).resolve()
    await db.delete(run)
    await db.commit()
    # 统一在 DB 删除后清理；仅登录用户对已结束运行执行此删除操作。
    if kind in ("apitest", "webtest", "perftest"):
        shutil.rmtree(run_results_dir(project.identifier, run.identifier, kind), ignore_errors=True)
    if kind == "perftest":
        perf_report.delete_run_report(project.identifier, run.identifier)
    elif kind == "androidtest":
        from deeptutor.testlab_backend.services.android_runner import workspace_root
        shutil.rmtree(report_dir, ignore_errors=True)
        runtime_dir = (workspace_root() / "runtime" / project.identifier).resolve()
        for index, child in enumerate((run.execution_config or {}).get("scenarios") or []):
            expected = f"{run.identifier}-S{int(child.get('scenario_index', index)) + 1:02d}"
            if child.get("result_identifier") == expected:
                shutil.rmtree(runtime_dir / expected, ignore_errors=True)
    elif report_dir:
        shutil.rmtree(report_dir.parent, ignore_errors=True)
    return {"deleted": True, "identifier": run.identifier}
