"""性能测试场景管理工具(perf_agent)

直接操作数据库(与 perf_tests 路由同一套规则):
- 场景 CRUD,自动分配 PS-NNN 编号、normalize_config 校验归一
- 创建/更新时确定性渲染压测脚本落盘 workspace/perftest
- 发起/取消压测运行(perf_runner:llm 走 EvalScope 子进程,business 走 Locust+pytest 套件,agent 内建引擎;全局并发上限 3)
所有返回均为 JSON 字符串。
"""

import json
import math
import re
from typing import Any, Optional

from langchain_core.tools import tool
from sqlalchemy import func, or_, select

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.models.perf_test import PERF_CATEGORIES, PerfRun, PerfScenario
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.models.user import User
from deeptutor.testlab_backend.services import execution_memory, perf_runner, perf_script

CATEGORY_LABELS = {"llm": "大模型测试", "agent": "智能体测试", "business": "常规业务性能测试"}
MAX_GLOBAL_RUNNING = 3


def _out(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _fail(msg: str, **extra) -> str:
    return _out({"success": False, "error": msg, **extra})


def _scenario_dict(s: PerfScenario, with_config: bool = True) -> dict[str, Any]:
    d: dict[str, Any] = {
        "identifier": s.identifier,
        "name": s.name,
        "category": s.category,
        "category_label": CATEGORY_LABELS.get(s.category, s.category),
        "description": s.description,
        "script_path": s.script_path,
        "created_at": s.created_at.isoformat() if s.created_at else None,
    }
    if with_config:
        d["config"] = perf_runner.mask_config(s.category, s.config or {})
        d["thresholds"] = s.thresholds or {}
    return d


async def _resolve_project(db, project_identifier: str) -> Project | None:
    return (
        await db.execute(select(Project).where(Project.identifier == project_identifier))
    ).scalar_one_or_none()


async def _resolve_scenario(db, project: Project, identifier: str) -> PerfScenario | None:
    return (
        await db.execute(
            select(PerfScenario).where(
                PerfScenario.project_id == project.id,
                PerfScenario.identifier == identifier.strip().upper(),
            )
        )
    ).scalar_one_or_none()


async def _resolve_user_id(db):
    uid = (
        await db.execute(select(User.id).where(User.email == "admin@test.com"))
    ).scalar_one_or_none()
    if uid:
        return uid
    return (await db.execute(select(User.id).order_by(User.created_at).limit(1))).scalar_one_or_none()


async def _next_identifier(db, project_id) -> str:
    rows = (
        await db.execute(
            select(PerfScenario.identifier).where(PerfScenario.project_id == project_id)
        )
    ).scalars().all()
    max_n = 0
    for ident in rows:
        m = re.match(r"^PS-(\d+)$", ident or "")
        if m:
            max_n = max(max_n, int(m.group(1)))
    return f"PS-{max_n + 1:03d}"


# =============================================================================
# 查询
# =============================================================================

@tool
async def query_perf_scenarios(
    project_identifier: str,
    category: Optional[str] = None,
    search: Optional[str] = None,
) -> str:
    """查询性能测试业务场景列表(编号 PS-NNN),可按类别/关键字过滤。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        category: 类别过滤 llm/agent/business;不传查全部
        search: 关键字模糊匹配名称或编号
    """
    async with async_session_factory() as db:
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        conds = [PerfScenario.project_id == project.id]
        if category:
            conds.append(PerfScenario.category == category)
        if search and search.strip():
            like = f"%{search.strip()}%"
            conds.append(or_(PerfScenario.name.ilike(like), PerfScenario.identifier.ilike(like)))
        rows = (
            await db.execute(
                select(PerfScenario).where(*conds).order_by(PerfScenario.identifier)
            )
        ).scalars().all()
        return _out({
            "success": True,
            "total": len(rows),
            "items": [_scenario_dict(s, with_config=False) for s in rows],
        })


@tool
async def get_perf_scenario_detail(project_identifier: str, identifier: str) -> str:
    """查看某个业务场景的完整配置、阈值、脚本路径与最近 5 次运行记录。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        identifier: 场景编号,如 "PS-001"(不确定编号时先用 query_perf_scenarios 查)
    """
    async with async_session_factory() as db:
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        s = await _resolve_scenario(db, project, identifier)
        if not s:
            return _fail(f"场景 {identifier} 不存在,请先用 query_perf_scenarios 确认编号")
        runs = (
            await db.execute(
                select(PerfRun)
                .where(PerfRun.scenario_id == s.id)
                .order_by(PerfRun.created_at.desc())
                .limit(5)
            )
        ).scalars().all()
        return _out({
            "success": True,
            "scenario": _scenario_dict(s),
            "recent_runs": [
                {
                    "identifier": r.identifier,
                    "status": r.status,
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                    "metrics": r.metrics,
                    "failure_reasons": r.failure_reasons,
                    "error_message": r.error_message,
                }
                for r in runs
            ],
        })


# =============================================================================
# 写操作
# =============================================================================

@tool
async def create_perf_scenario(
    project_identifier: str,
    name: str,
    category: str,
    description: str = "",
    scenario_config: Optional[dict] = None,
    thresholds: Optional[dict] = None,
) -> str:
    """创建性能测试业务场景(自动分配 PS-NNN 编号,并自动生成可独立运行的压测脚本)。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        name: 场景名称,如 "项目列表页压测"
        category: 类别,三选一:llm(大模型)/agent(智能体)/business(常规业务接口)
        description: 场景说明(可选)
        scenario_config: 目标与压测参数 JSON 对象。
            通用键: concurrency(并发,默认4)、duration_seconds(时长,默认30)、total_requests(可选总量)、
                    ramp_seconds(爬坡,默认0)、timeout_seconds(单请求超时)
            llm:      base_url/model/api_key/prompt/max_tokens(缺省用平台大模型配置);
                      可选随机输入档位 tokenizer_path + min_prompt_length/max_prompt_length(三键齐备生效)
            agent:    langgraph_url/graph_id/message(缺省打本平台 2026 的 api_agent)
            business: method/url/headers/body(url 必填,必须是完整 http(s) 地址)
            pricing(可选,成本核算): {"input_per_1m": 元/百万输入token,
                                      "output_per_1m": 元/百万输出token,
                                      "cached_per_1m": 元/百万缓存命中token}
                      不同模型单价不同,按场景绑定;运行结束自动按此价算费用写入报告
        thresholds: 阈值判定(可选): p95_ms_max(ms)/error_rate_max(百分数,如 5 表示 5%)/rps_min(ttft_ms_max/tokens_per_sec_min 仅 llm)
    """
    category = (category or "").strip().lower()
    if category not in PERF_CATEGORIES:
        return _fail(f"category 必须为 {PERF_CATEGORIES} 之一(llm/agent/business)")
    cfg = dict(scenario_config or {})
    try:
        perf_runner.normalize_config(category, cfg)
    except perf_runner.PerfConfigError as e:
        return _fail(f"配置不合法: {e}。请按提示修正 scenario_config(business 必须有完整 url);禁止用相同参数重试")
    async with async_session_factory() as db:
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        s = PerfScenario(
            project_id=project.id,
            user_id=await _resolve_user_id(db),
            identifier=await _next_identifier(db, project.id),
            name=name.strip(),
            category=category,
            description=description or None,
            config=cfg,
            thresholds=thresholds or None,
        )
        db.add(s)
        await db.commit()
        await db.refresh(s)
        s.script_path = await perf_script.write_scenario_script(s, project.identifier)
        await db.commit()
        await db.refresh(s)
        return _out({
            "success": True,
            "message": f"场景 {s.identifier} 已创建并生成压测脚本,已展示在「业务场景」页",
            "scenario": _scenario_dict(s),
        })


@tool
async def update_perf_scenario(
    project_identifier: str,
    identifier: str,
    name: Optional[str] = None,
    description: Optional[str] = None,
    scenario_config: Optional[dict] = None,
    thresholds: Optional[dict] = None,
) -> str:
    """修改业务场景(只传要改的字段);配置或阈值变更后自动重新生成压测脚本。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        identifier: 场景编号,如 "PS-001"
        name: 新名称(可选)
        description: 新说明(可选)
        scenario_config: 完整的新配置(注意:是整体替换,不是合并;可先 get_perf_scenario_detail 取现状再改)
            pricing(成本核算)放在 config 内:{"input_per_1m":X,"output_per_1m":Y,"cached_per_1m":Z}(元/百万token)
        thresholds: 新的阈值对象(可选,整体替换)
    """
    async with async_session_factory() as db:
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        s = await _resolve_scenario(db, project, identifier)
        if not s:
            return _fail(f"场景 {identifier} 不存在,请先用 query_perf_scenarios 确认编号")
        if scenario_config is not None:
            cfg = dict(scenario_config)
            key = cfg.get("api_key")
            if isinstance(key, str) and key.startswith("****"):
                cfg["api_key"] = (s.config or {}).get("api_key", "")
            try:
                perf_runner.normalize_config(s.category, cfg)
            except perf_runner.PerfConfigError as e:
                return _fail(f"配置不合法: {e}。scenario_config 整体替换失败,场景未被修改")
            s.config = cfg
        if name is not None:
            s.name = name.strip()
        if description is not None:
            s.description = description or None
        if thresholds is not None:
            s.thresholds = thresholds or None
        await db.commit()
        await db.refresh(s)
        s.script_path = await perf_script.write_scenario_script(s, project.identifier)
        await db.commit()
        await db.refresh(s)
        return _out({
            "success": True,
            "message": f"场景 {s.identifier} 已更新,压测脚本已同步重新生成",
            "scenario": _scenario_dict(s),
        })


@tool
async def create_perf_dataset(
    project_identifier: str,
    name: str,
    prompts: list[str],
    description: Optional[str] = None,
    dataset_module: str = "perf",
) -> str:
    """为长时压测创建 perf 数据集(每行一条 prompt;执行时逐行消费,不回环前会按需循环展齐)。

    何时用:duration_seconds > 900(30 分钟起)的场景别走 random 预生成(供应=生成成本高):
    你应该先设计一个数据集(dataset_id 后给 create/update_scenario 的 config.dataset_id),
    要求它们行数足够覆盖供应估算(12h×140 并发≈7.6 万次请求,
    由运行时自动按 number×1.1 循环展齐,你只管行内容多样化)。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        name: 数据集名(可中文),如 "kimi-k3-生产口径-prompt";同名已存在时失败,先查询
        prompts: prompt 行列表;每行一条非空字符串。建议 ≥2000 条、长度贴近生产分布
        description: 备注(可选,如设计统计口径)
    """
    if dataset_module not in ("perf", "perf_llm", "perf_business"):
        return _fail("dataset_module 只能是 perf / perf_llm / perf_business；由域工具固定注入")
    if not isinstance(prompts, list) or not prompts or any(not isinstance(p, str) or not p.strip() for p in prompts):
        return _fail("prompts 必须是非空字符串列表")
    lines = [p.strip() for p in prompts if p.strip()]
    async with async_session_factory() as db:
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        from deeptutor.testlab_backend.models.dataset import Dataset

        existing = (
            await db.execute(
                select(Dataset).where(
                    Dataset.project_id == project.id,
                    Dataset.module == dataset_module,
                    Dataset.name == name.strip(),
                )
            )
        ).scalar_one_or_none()
        if existing:
            return _fail(f"数据集[{name}] 已存在(id={existing.id})——直接给场景 config.dataset_id=\"{existing.id}\" 复用")
        d = Dataset(
            project_id=project.id,
            module=dataset_module,
            name=name.strip(),
            kind="text",
            content="\n".join(lines),
            row_count=len(lines),
            description=description or "perf_agent 为长时压测设计的输入集",
        )
        db.add(d)
        await db.commit()
        await db.refresh(d)
        return _out({
            "success": True,
            "message": f"数据集[{d.name}] 已创建({len(lines)} 行)。给场景 config 传 dataset_id={d.id} 即可,执行时会自动逐行/循环展齐加载使用",
            "dataset_id": str(d.id),
            "row_count": len(lines),
        })


@tool
async def delete_perf_scenarios(project_identifier: str, identifiers: str) -> str:
    """删除业务场景(同时删除磁盘上的压测脚本;历史运行记录保留)。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        identifiers: 场景编号,多个用逗号/空格分隔,如 "PS-004,PS-005";禁止盲删,不确定先查询
    """
    nos = [x.strip().upper() for x in re.split(r"[,\s,]+", identifiers) if x.strip()]
    if not nos:
        return _fail("identifiers 不能为空")
    async with async_session_factory() as db:
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        deleted, missing, blocked = [], [], []
        for no in nos:
            s = await _resolve_scenario(db, project, no)
            if not s:
                missing.append(no)
                continue
            running = (
                await db.execute(
                    select(func.count()).select_from(PerfRun).where(
                        PerfRun.scenario_id == s.id, PerfRun.status == "running"
                    )
                )
            ).scalar_one()
            if running:
                blocked.append(no)
                continue
            perf_script.delete_scenario_script(s.script_path)
            await db.delete(s)
            deleted.append(no)
        await db.commit()
        return _out({
            "success": True,
            "deleted": deleted,
            "missing": missing,
            "blocked_running": blocked,
        })


# =============================================================================
# 运行
# =============================================================================

@tool
async def run_perf_scenario(project_identifier: str, identifier: str, worker_name: Optional[str] = None) -> str:
    """对业务场景发起压测运行；执行前必须显式指定已配置压测机名称。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        identifier: 场景编号,如 "PS-001"
        worker_name: 已配置机器的完整名称；没有时先让用户配置并选择机器
    """
    if not (worker_name or "").strip():
        return _fail("执行前必须指定已配置压测机（worker_name），不得默认本机或静默回退执行")
    running_now = sum(1 for live in perf_runner.LIVE.values())
    if running_now >= MAX_GLOBAL_RUNNING:
        return _fail(f"当前已有 {running_now} 个压测在运行(全局上限 {MAX_GLOBAL_RUNNING}),请等待完成或先取消")
    async with async_session_factory() as db:
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        s = await _resolve_scenario(db, project, identifier)
        if not s:
            return _fail(f"场景 {identifier} 不存在,请先用 query_perf_scenarios 确认编号")
        from deeptutor.testlab_backend.models.infra_target import InfraTarget
        worker = (await db.execute(select(InfraTarget).where(
            InfraTarget.project_id == project.id,
            InfraTarget.name == worker_name.strip(),
            InfraTarget.kind == "ssh",
        ))).scalar_one_or_none()
        if not worker:
            return _fail(f"压测机“{worker_name}”不存在，先在性能测试页面配置名称/IP/用户名和密码")
        # 本工具只能在本轮用户已明确命名场景与真实执行意图后调用；产能框架不做逐档工具调用。
        hint = execution_memory.repeat_hint("perf", f"{project.id}|{s.id}", "runner_error")
        result, _ = await perf_runner.start_runs(db, project, [s], worker=worker)
        from uuid import UUID
        run = await db.get(PerfRun, UUID(result["run_id"]))
        if run is None:
            return _fail("运行创建后未检索到，不能宣称脚本已推送或执行")
        payload: dict[str, Any] = {
            "success": True,
            "message": (
                f"压测 {run.identifier} 已选择机器 {worker.name} 并启动(时长 {s.config.get('duration_seconds')}s,"
                f"并发 {s.config.get('concurrency')})。可用 get_perf_run_detail 查进度,"
                "结束后到「测试报告 → 性能测试」或场景详情查看聚合指标"
            ),
            "run": {
                "identifier": run.identifier,
                "status": run.status,
                "category": run.category,
                "scenario_identifier": identifier,
            },
        }
        if hint:
            payload["memory_hint"] = hint
            payload["message"] += ";" + hint
        return _out(payload)


@tool
async def get_perf_run_detail(project_identifier: str, run_identifier: str) -> str:
    """查看某次压测运行的状态与聚合指标;运行中会附带实时进度快照。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        run_identifier: 运行编号,如 "PFR-001"
    """
    async with async_session_factory() as db:
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        run = (
            await db.execute(
                select(PerfRun).where(
                    PerfRun.project_id == project.id,
                    PerfRun.identifier == run_identifier.strip().upper(),
                )
            )
        ).scalar_one_or_none()
        if not run:
            return _fail(f"运行记录 {run_identifier} 不存在")
        payload: dict[str, Any] = {
            "success": True,
            "run": {
                "identifier": run.identifier,
                "name": run.name,
                "category": run.category,
                "status": run.status,
                "config": run.config or {},
                "metrics": run.metrics,
                "failure_reasons": run.failure_reasons,
                "error_message": run.error_message,
                "duration_ms": run.duration_ms,
                "started_at": run.started_at.isoformat() if run.started_at else None,
                "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            },
        }
        from deeptutor.testlab_backend.services import perf_report

        report_path = perf_report.report_file(project.identifier, run.identifier)
        if report_path.exists():
            api_base = f"/api/v2/projects/{project.identifier}/perf-runs/{run.id}/report"
            payload["report"] = {
                "available": True,
                "file_path": str(report_path),
                "view_url": api_base,
                "download_url": f"{api_base}?download=true",
            }
        if run.status == "running":
            payload["live"] = perf_runner.live_snapshot(str(run.id))
        return _out(payload)


@tool
async def cancel_perf_run(project_identifier: str, run_identifier: str) -> str:
    """取消正在运行的压测(状态置为 cancelled,已采样本聚合保留)。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        run_identifier: 运行编号,如 "PFR-001"
    """
    async with async_session_factory() as db:
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        run = (
            await db.execute(
                select(PerfRun).where(
                    PerfRun.project_id == project.id,
                    PerfRun.identifier == run_identifier.strip().upper(),
                )
            )
        ).scalar_one_or_none()
        if not run:
            return _fail(f"运行记录 {run_identifier} 不存在")
        if run.status != "running":
            return _fail(f"运行 {run_identifier} 当前状态为 {run.status},只有 running 可以取消")
        ok = await perf_runner.cancel_run(str(run.id))
        if not ok:
            return _fail(f"运行 {run_identifier} 的活动任务未找到(可能已结束),请稍后用 get_perf_run_detail 确认状态")
        return _out({"success": True, "message": f"已请求取消 {run_identifier},引擎将在当前在途请求结束后收尾"})


# =============================================================================
# 分析(趋势 / 对比 / 阈值建议)
# =============================================================================

async def _resolve_run(db, project: Project, identifier: str) -> PerfRun | None:
    return (
        await db.execute(
            select(PerfRun).where(
                PerfRun.project_id == project.id,
                PerfRun.identifier == identifier.strip().upper(),
            )
        )
    ).scalar_one_or_none()


_TREND_KEYS = (
    "total_requests", "error_rate", "rps",
    "avg_ms", "p50_ms", "p95_ms", "p99_ms",
    "ttft_avg_ms", "tokens_per_sec_avg",
)

# (指标键, 方向): "lower" 越小越好(时延/错误率),"higher" 越大越好(吞吐)
_COMPARE_METRICS: list[tuple[str, str]] = [
    ("error_rate", "lower"), ("avg_ms", "lower"), ("p50_ms", "lower"),
    ("p95_ms", "lower"), ("p99_ms", "lower"), ("max_ms", "lower"),
    ("ttft_avg_ms", "lower"), ("ttft_p95_ms", "lower"),
    ("tpot_avg_ms", "lower"), ("itl_avg_ms", "lower"),
    ("rps", "higher"), ("tokens_per_sec_avg", "higher"),
    ("total_throughput_tok_s", "higher"), ("kv_cache_hit_rate_pct", "higher"),
]


@tool
async def get_perf_run_trend(project_identifier: str, scenario_identifier: str, limit: int = 10) -> str:
    """查看某业务场景最近多次压测的关键指标趋势(按时间倒序,只含已结束运行)。

    用于判断性能走向:改代码/换模型/调参数后是否变好,多次波动中位数是否稳定。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        scenario_identifier: 场景编号,如 "PS-001"
        limit: 返回最近多少条运行记录(1-30,默认 10)
    """
    limit = max(1, min(int(limit or 10), 30))
    async with async_session_factory() as db:
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        s = await _resolve_scenario(db, project, scenario_identifier)
        if not s:
            return _fail(f"场景 {scenario_identifier} 不存在,请先用 query_perf_scenarios 确认编号")
        runs = (
            await db.execute(
                select(PerfRun)
                .where(
                    PerfRun.scenario_id == s.id,
                    PerfRun.status.in_(["completed", "failed", "cancelled", "error"]),
                )
                .order_by(PerfRun.created_at.desc())
                .limit(limit)
            )
        ).scalars().all()
        if not runs:
            return _fail(f"场景 {scenario_identifier} 还没有已结束的压测运行,先用 run_perf_scenario 执行一次")
        trend = []
        for r in runs:
            m = r.metrics or {}
            trend.append({
                "identifier": r.identifier,
                "status": r.status,
                "engine": m.get("engine"),
                "started_at": r.started_at.isoformat() if r.started_at else None,
                "metrics": {k: m.get(k) for k in _TREND_KEYS if m.get(k) is not None},
                "failure_reasons": r.failure_reasons or None,
            })
        return _out({"success": True, "scenario_identifier": s.identifier, "trend": trend})


@tool
async def compare_perf_runs(project_identifier: str, base_run_identifier: str, compare_run_identifier: str) -> str:
    """对比两次压测运行的指标差异(基线 vs 本次),给出每项指标的变化量与变化率。

    典型用法:版本发布/参数调整前跑一次基线,调整后再跑一次,用本工具量化回归或收益。
    时延类与错误率指标越小越好,吞吐类指标(rps/tokens)越大越好,返回里带 direction 与 at_least_not_worse 判定。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        base_run_identifier: 基线运行编号,如 "PFR-001"
        compare_run_identifier: 待对比运行编号,如 "PFR-005"
    """
    async with async_session_factory() as db:
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        base = await _resolve_run(db, project, base_run_identifier)
        if not base:
            return _fail(f"基线运行 {base_run_identifier} 不存在")
        cur = await _resolve_run(db, project, compare_run_identifier)
        if not cur:
            return _fail(f"对比运行 {compare_run_identifier} 不存在")
        if (base.metrics or {}).get("total_requests") is None or (cur.metrics or {}).get("total_requests") is None:
            return _fail("两次运行需都已产出聚合指标(completed/failed);有 running/pending/error 无指标的请等结束后再比")
        rows = []
        for key, direction in _COMPARE_METRICS:
            b = (base.metrics or {}).get(key)
            c = (cur.metrics or {}).get(key)
            if b is None and c is None:
                continue
            row: dict[str, Any] = {
                "metric": key, "direction": direction, "base": b, "compare": c,
                "delta": None, "delta_pct": None, "at_least_not_worse": None,
            }
            if b is not None and c is not None:
                row["delta"] = round(c - b, 2)
                row["delta_pct"] = round((c - b) * 100 / b, 1) if b else None
                improved = c <= b if direction == "lower" else c >= b
                row["at_least_not_worse"] = improved
            rows.append(row)
        return _out({
            "success": True,
            "base": {"identifier": base.identifier, "status": base.status, "scenario_id": str(base.scenario_id)},
            "compare": {"identifier": cur.identifier, "status": cur.status},
            "note": "delta=compare-base;delta_pct 为百分比;at_least_not_worse=True 表示相对基线未变差(方向按指标优劣自动判断)。两次运行并发/时长不同则绝对值不可直接比,注意看 config",
            "base_config": {"concurrency": (base.config or {}).get("concurrency"), "duration_seconds": (base.config or {}).get("duration_seconds")},
            "compare_config": {"concurrency": (cur.config or {}).get("concurrency"), "duration_seconds": (cur.config or {}).get("duration_seconds")},
            "comparison": rows,
        })


@tool
async def suggest_perf_thresholds(project_identifier: str, run_identifier: str) -> str:
    """基于一次成功压测运行的实测指标,推导建议阈值(供 update_perf_scenario 的 thresholds 使用)。

    推导规则:时延类上限=实测值×1.5(容忍自然抖动);错误率上限=0 错误取 1,
    否则取实测×2 后再加 1(百分数);吞吐类下限=实测×0.8。只是建议值,
    严谨场景应由用户按 SLO 拍板;本工具不修改任何数据,确认后再用 update_perf_scenario 落库。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        run_identifier: 作为依据的运行编号,如 "PFR-001"(需已产出聚合指标)
    """
    async with async_session_factory() as db:
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        run = await _resolve_run(db, project, run_identifier)
        if not run:
            return _fail(f"运行记录 {run_identifier} 不存在")
        m = run.metrics or {}
        if m.get("total_requests") is None:
            return _fail(f"运行 {run_identifier} 尚无聚合指标(当前状态 {run.status}),请等结束后再推导阈值")
        suggested: dict[str, Any] = {}
        basis: dict[str, Any] = {}
        p95 = m.get("p95_ms")
        if p95 is not None:
            suggested["p95_ms_max"] = math.ceil(p95 * 1.5)
            basis["p95_ms"] = p95
        err = m.get("error_rate")
        if err is not None:
            suggested["error_rate_max"] = 1.0 if err == 0 else round(err * 2 + 1, 1)
            basis["error_rate"] = err
        rps = m.get("rps")
        if rps:
            suggested["rps_min"] = math.floor(rps * 0.8 * 100) / 100
            basis["rps"] = rps
        ttft = m.get("ttft_p95_ms") or m.get("ttft_avg_ms")
        if ttft is not None:
            suggested["ttft_ms_max"] = math.ceil(ttft * 1.5)
            basis["ttft_ms(取p95,无则avg)"] = ttft
        tps = m.get("tokens_per_sec_avg")
        if tps:
            suggested["tokens_per_sec_min"] = math.floor(tps * 0.8 * 100) / 100
            basis["tokens_per_sec_avg"] = tps
        if not suggested:
            return _fail(f"运行 {run_identifier} 指标不足以推导阈值")
        return _out({
            "success": True,
            "run_identifier": run.identifier,
            "suggested_thresholds": suggested,
            "basis_metrics": basis,
            "note": "建议值=实测值按经验系数放宽(时延×1.5/吞吐×0.8/错误率宽松),units: error_rate_max 是百分数。"
                    "用户确认后用 update_perf_scenario 的 thresholds 参数整体写入;严格 SLO 场景请按业务目标而非本建议拍板",
        })
