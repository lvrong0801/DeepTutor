"""
API Agent 的用例库工具

查询本平台 API 用例库(api_cases 表,由「用例设计」四阶段管线写入,编号 AC-NNN):
- query_api_cases: 按条件检索用例
- get_api_case_detail: 查看单条用例完整内容
- get_api_case_stats: 用例库整体统计(覆盖/分布)
- get_api_case_runs: 用例执行历史(ATR-* 运行记录)
- create_api_case / update_api_case / delete_api_cases: 用例维护
- run_api_cases: 执行单条/多条/按条件(含全量)用例脚本
"""

import json
import asyncio
import importlib.util
import logging
import os
import re
import sys
import urllib.error
import urllib.request
from typing import Any
from uuid import UUID

from langchain_core.tools import tool
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.config.database import get_db
from deeptutor.testlab_backend.config.settings import settings
from deeptutor.testlab_backend.models.api_case import APICase
from deeptutor.testlab_backend.models.api_scenario import APIScenario
from deeptutor.testlab_backend.models.api_test import APITestRun
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.services import api_case_runner as case_runner
from deeptutor.testlab_backend.services import api_case_script_regen as script_regen

logger = logging.getLogger(__name__)


async def _resolve_project(db: AsyncSession, project_identifier: str) -> Project | None:
    result = await db.execute(select(Project).where(Project.identifier == project_identifier))
    return result.scalar_one_or_none()


def _fail(message: str) -> str:
    return json.dumps({"success": False, "error": message}, ensure_ascii=False)


def _case_brief(c: APICase) -> dict[str, Any]:
    return {
        "case_no": c.case_no,
        "title": c.title,
        "case_type": c.case_type,
        "priority": c.priority,
        "status": c.status,
        "module": c.module,
        "sub_module": c.sub_module,
        "scenario": c.scenario,
        "is_scenario": c.is_scenario,
        "has_script": bool(c.script_path),
        "script_stale": c.script_stale,
        "related_interface": c.related_interface,
    }


@tool
async def query_api_scenarios(project_identifier: str, search: str | None = None) -> str:
    """列出项目「场景设计」页的现存场景行(id + 名字 + 案例数/脚本数)。

    创建场景类用例前先调用它核对:绑定已有场景就把 id 传给 create_api_case 的
    scenario_id;没有对应场景再 create_test_scenario,并用其返回的 api_scenario_id。
    禁止凭记忆/猜测写场景名字符串——历史实案:手填名字与场景行漂移,页面案例数=0。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        search: 可选按名字模糊过滤
    """
    async for db in get_db():
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        stmt = (
            select(
                APIScenario.id,
                APIScenario.name,
                APIScenario.folder_id,
                func.count(APICase.id),
                func.count(APICase.script_path),
            )
            .select_from(APIScenario)
            .outerjoin(
                APICase,
                (APICase.project_id == APIScenario.project_id) & (APICase.scenario == APIScenario.name),
            )
            .where(APIScenario.project_id == project.id)
            .group_by(APIScenario.id, APIScenario.name, APIScenario.folder_id)
            .order_by(APIScenario.created_at.desc())
        )
        if search:
            stmt = stmt.where(APIScenario.name.ilike(f"%{search}%"))
        rows = (await db.execute(stmt)).all()
        items = [
            {
                "id": str(r[0]),
                "name": r[1],
                "folder_id": str(r[2]) if r[2] else None,
                "total_cases": r[3],
                "with_script_count": r[4],
            }
            for r in rows
        ]
        return json.dumps(
            {"success": True, "total": len(items), "items": items},
            ensure_ascii=False, indent=2,
        )
    return _fail("数据库连接失败")


@tool
async def query_api_cases(
    project_identifier: str,
    status: str | None = None,
    priority: str | None = None,
    case_type: str | None = None,
    module: str | None = None,
    scenario: str | None = None,
    is_scenario: bool | None = None,
    search: str | None = None,
    has_script: bool | None = None,
    limit: int = 50,
) -> str:
    """按条件检索 API 用例库,返回简洁列表(编号/测试目的/类型/优先级/状态/测试场景/是否场景用例/脚本情况)。

    Args:
        project_identifier: 项目标识(如 "PR-1"),由运行时上下文注入,不要询问用户
        status: 状态过滤,draft(草稿)/adopted(已采纳)/archived(已归档)
        priority: 优先级过滤,P0/P1/P2/P3
        case_type: 类型过滤,如 接口/正常、接口/边界、接口/异常、接口/鉴权、接口/场景
        module: 所属模块模糊过滤
        scenario: 测试场景过滤(业务场景名,如 "登录场景")
        is_scenario: True 只看多接口组合场景用例,False 只看单接口用例
        search: 编号、测试目的或测试场景模糊搜索
        has_script: True 只看已生成脚本的,False 只看未生成脚本的
        limit: 最多返回条数(默认 50,上限 200)
    """
    async for db in get_db():
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        conds = [APICase.project_id == project.id]
        if status:
            conds.append(APICase.status == status)
        if priority:
            conds.append(APICase.priority == priority)
        if case_type:
            conds.append(APICase.case_type == case_type)
        if module:
            conds.append(APICase.module.ilike(f"%{module}%"))
        if scenario:
            conds.append(APICase.scenario.ilike(f"%{scenario}%"))
        if is_scenario is not None:
            conds.append(APICase.is_scenario == is_scenario)
        if has_script is True:
            conds.append(APICase.script_path.isnot(None))
        elif has_script is False:
            conds.append(APICase.script_path.is_(None))
        if search:
            like = f"%{search}%"
            conds.append(or_(
                APICase.title.ilike(like),
                APICase.case_no.ilike(like),
                APICase.scenario.ilike(like),
            ))

        total = (
            await db.execute(select(func.count()).select_from(APICase).where(*conds))
        ).scalar_one()
        rows = (
            await db.execute(
                select(APICase)
                .where(*conds)
                .order_by(APICase.case_no.asc())
                .limit(max(1, min(limit, 200)))
            )
        ).scalars().all()
        return json.dumps(
            {"success": True, "total": total, "items": [_case_brief(c) for c in rows]},
            ensure_ascii=False,
            indent=2,
        )
    return _fail("数据库连接不可用")


@tool
async def get_api_case_detail(project_identifier: str, case_no: str) -> str:
    """查看单条 API 用例的完整内容:13 列字段、测试步骤、脚本路径与状态。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        case_no: 用例编号,如 "AC-008"
    """
    async for db in get_db():
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        case = (
            await db.execute(
                select(APICase).where(
                    APICase.project_id == project.id,
                    APICase.case_no == case_no,
                )
            )
        ).scalar_one_or_none()
        if not case:
            return _fail(f"用例 {case_no} 不存在,可先调用 query_api_cases 检索实际编号")
        return json.dumps(
            {
                "success": True,
                "data": {
                    **_case_brief(case),
                    "feature_point": case.feature_point,
                    "preconditions": case.preconditions,
                    "steps": case.steps,
                    "expected_result": case.expected_result,
                    "test_data": case.test_data,
                    "remarks": case.remarks,
                    "script_path": case.script_path,
                    "created_at": case.created_at.isoformat() if case.created_at else None,
                    "updated_at": case.updated_at.isoformat() if case.updated_at else None,
                },
            },
            ensure_ascii=False,
            indent=2,
        )
    return _fail("数据库连接不可用")


@tool
async def get_api_case_stats(project_identifier: str) -> str:
    """统计 API 用例库整体情况:总数、优先级/类型/状态/模块分布、场景用例数、脚本覆盖率、待更新与接口变更数。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
    """
    async for db in get_db():
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        base = select(APICase).where(APICase.project_id == project.id)

        async def group_counts(column) -> dict[str, int]:
            rows = (
                await db.execute(
                    select(column, func.count())
                    .where(APICase.project_id == project.id)
                    .group_by(column)
                )
            ).all()
            return {str(k) if k is not None else "(空)": n for k, n in rows}

        total = (
            await db.execute(
                select(func.count()).select_from(APICase).where(APICase.project_id == project.id)
            )
        ).scalar_one()
        scenarios = (
            await db.execute(
                select(func.count()).select_from(base.where(APICase.is_scenario.is_(True)))
            )
        ).scalar_one()
        with_script = (
            await db.execute(
                select(func.count()).select_from(base.where(APICase.script_path.isnot(None)))
            )
        ).scalar_one()
        script_stale = (
            await db.execute(
                select(func.count()).select_from(base.where(APICase.script_stale.is_(True)))
            )
        ).scalar_one()
        return json.dumps(
            {
                "success": True,
                "data": {
                    "total": total,
                    "by_priority": await group_counts(APICase.priority),
                    "by_case_type": await group_counts(APICase.case_type),
                    "by_status": await group_counts(APICase.status),
                    "by_module": await group_counts(APICase.module),
                    "scenario_cases": scenarios,
                    "with_script": with_script,
                    "without_script": total - with_script,
                    "script_stale": script_stale,
                },
            },
            ensure_ascii=False,
            indent=2,
        )
    return _fail("数据库连接不可用")


@tool
async def get_api_case_runs(
    project_identifier: str,
    case_no: str | None = None,
    limit: int = 10,
) -> str:
    """查看用例脚本执行历史(来源 api_test_runs,标识 ATR-*;由用例库执行动作产生)。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        case_no: 可选,指定用例编号(如 "AC-030")只看该用例;不指定返回最近全部
        limit: 最多返回条数(默认 10,上限 50)
    """
    async for db in get_db():
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        conds = [
            APITestRun.project_id == project.id,
            APITestRun.execution_config.has_key("case_no"),  # noqa: W601
        ]
        if case_no:
            conds.append(APITestRun.execution_config["case_no"].astext == case_no)
        rows = (
            await db.execute(
                select(APITestRun)
                .where(*conds)
                .order_by(APITestRun.created_at.desc())
                .limit(max(1, min(limit, 50)))
            )
        ).scalars().all()
        items = [
            {
                "identifier": r.identifier,
                "case_no": (r.execution_config or {}).get("case_no"),
                "status": r.status,
                "total": r.total_tests,
                "passed": r.passed_tests,
                "failed": r.failed_tests,
                "skipped": r.skipped_tests,
                "duration_ms": r.duration_ms,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
        return json.dumps(
            {"success": True, "total": len(items), "items": items},
            ensure_ascii=False,
            indent=2,
        )
    return _fail("数据库连接不可用")


# ---------- 用例维护(写) ----------


_SCRIPT_FIELDS = ("title", "preconditions", "steps", "expected_result", "test_data", "related_interface")


def _parse_steps(raw: str | None) -> list[dict[str, Any]] | str:
    if raw is None:
        return []
    try:
        data = json.loads(raw)
    except ValueError:
        return "steps 不是合法 JSON,应为 [{\"action\": ..., \"expected\": ...}] 数组"
    if not isinstance(data, list) or any(not isinstance(item, dict) for item in data):
        return "steps 必须是对象数组,[{\"action\": ..., \"expected\": ...}]"
    return data


async def _next_case_no(db: AsyncSession, project) -> str:
    rows = (
        await db.execute(
            select(APICase.case_no).where(
                APICase.project_id == project.id, APICase.case_no.isnot(None)
            )
        )
    ).scalars().all()
    max_n = 0
    for no in rows:
        m = re.match(r"^AC-(\d+)$", no or "")
        if m:
            max_n = max(max_n, int(m.group(1)))
    return f"AC-{max_n + 1:03d}"


@tool
async def create_api_case(
    project_identifier: str,
    title: str,
    module: str | None = None,
    sub_module: str | None = None,
    scenario: str | None = None,
    feature_point: str | None = None,
    case_type: str = "接口/正常",
    priority: str = "P1",
    preconditions: str | None = None,
    steps: str | None = None,
    expected_result: str | None = None,
    test_data: str | None = None,
    related_interface: str | None = None,
    remarks: str | None = None,
    endpoint_ids: str | None = None,
    with_script: bool = True,
    scenario_id: str | None = None,
) -> str:
    """在用例库新增一条 API 用例(状态 draft,自动分配编号 AC-NNN)。对话生成用例时默认一并生成 pytest 脚本(with_script=True,脚本按 script-writer 规范生成、复用内建框架,可直接执行);用户明确只录草稿时传 with_script=False。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        title: 测试目的(必填)
        module: 所属模块
        sub_module: 二级菜单
        scenario: 测试场景,业务场景短名,统一「XX场景」格式(如 登录场景);同场景的用例复用同名;当提供 scenario_id 时忽略此参数
        scenario_id: 已建场景的 ID(create_test_scenario 的返回或 query_api_scenarios 查询所得)——**推荐方式,精确绑定,杜绝场景名手填漂移**(历史实案:案例写到与场景不一致的名字,页面案例数=0)
        feature_point: 功能点
        case_type: 接口/正常、接口/边界、接口/异常、接口/鉴权、接口/场景
        priority: P0/P1/P2/P3
        preconditions: 前置条件
        steps: 测试步骤,JSON 字符串,如 '[{"action":"调用接口","expected":"返回 200"}]'
        expected_result: 预期结果
        test_data: 测试数据
        related_interface: 关联接口,如 "POST /admin/users"
        remarks: 备注/设计方法
        endpoint_ids: 关联接口的 endpoint_id,逗号分隔(从 list_api_endpoints/get_endpoint_details 获取);带上后脚本按接口规格生成,接口变更也会被追踪提醒,强烈建议传
        with_script: 默认 True,创建后立即生成 pytest 脚本可直接执行;False 仅落库为无脚本草稿
    """
    parsed_steps = _parse_steps(steps)
    if isinstance(parsed_steps, str) and parsed_steps:
        return _fail(parsed_steps)
    ep_ids: list[str] = []
    if endpoint_ids:
        for raw in endpoint_ids.split(","):
            raw = raw.strip()
            if not raw:
                continue
            try:
                UUID(raw)
            except ValueError:
                return _fail(f"endpoint_id {raw!r} 不是合法 UUID")
            ep_ids.append(raw)
    async for db in get_db():
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        # scenario_id 精确绑定:兼容「场景设计」行 id 与 create_test_scenario 返回的
        # 业务流场景 id(两种都按名字解析,杜绝手填字符串漂移——名称不一致会断计数)
        if scenario_id:
            scen_row = await db.get(APIScenario, UUID(scenario_id))
            if scen_row and scen_row.project_id == project.id:
                scenario = scen_row.name
            else:
                from deeptutor.testlab_backend.models.test_scenario import TestScenario

                ts = await db.get(TestScenario, UUID(scenario_id))
                if ts and ts.project_id == project.id:
                    scenario = ts.name
                    existing = (
                        await db.execute(
                            select(APIScenario).where(
                                APIScenario.project_id == project.id,
                                APIScenario.name == ts.name,
                            )
                        )
                    ).scalar_one_or_none()
                    if not existing:
                        db.add(APIScenario(project_id=project.id, name=ts.name))
                else:
                    return _fail(f"scenario_id {scenario_id} 不存在或不属于本项目")
        else:
            # 结构闸门:「接口/场景」类用例必须 scenario_id 绑定——自由填名字是历次"案例数 0"漂移的病根;
            # 报错里带现存场景候选,agent 当场就能改正,不会留下孤儿场景行
            if (case_type or "").strip() == "接口/场景":
                rows = (
                    await db.execute(
                        select(APIScenario.id, APIScenario.name).where(
                            APIScenario.project_id == project.id
                        )
                    )
                ).all()
                candidates = [{"id": str(r[0]), "name": r[1]} for r in rows][-10:]
                return _fail(
                    "「接口/场景」类用例必须传 scenario_id(candidates 内选择);"
                    "若没有你要的场景,先 create_test_scenario 用返回的 api_scenario_id。"
                    f"现有场景候选: {json.dumps(candidates, ensure_ascii=False)}"
                )
            # 普通用例允许名字落地:get-or-create 保持;但已存在且同音近名时提示而不是再造重名行
            if scenario:
                scen_rows = (
                    await db.execute(
                        select(APIScenario.id, APIScenario.name).where(
                            APIScenario.project_id == project.id
                        )
                    )
                ).all()
                exact = {n: i for i, n in scen_rows}
                if scenario not in exact and scen_rows:
                    import difflib

                    near = [
                        {"id": str(i), "name": n, "ratio": round(difflib.SequenceMatcher(None, scenario, n).ratio(), 2)}
                        for i, n in scen_rows
                        if difflib.SequenceMatcher(None, scenario, n).ratio() >= 0.6
                    ]
                    if near:
                        near.sort(key=lambda x: -x["ratio"])
                        return _fail(
                            f"场景「{scenario}」不存在,但发现近似行——是要挂到这些已有场景(改用 scenario_id),"
                            f"还是确属新场景?新场景请微调名字消除歧义或先 create_test_scenario。候选: "
                            f"{json.dumps(near[:5], ensure_ascii=False)}"
                        )
        case_no = await _next_case_no(db, project)
        case = APICase(
            project_id=project.id,
            user_id=project.created_by,
            case_no=case_no,
            endpoint_ids=ep_ids,
            is_scenario=(case_type == "接口/场景"),
            title=title[:500],
            module=(module or None),
            sub_module=(sub_module or None),
            scenario=(scenario or None),
            feature_point=(feature_point or None),
            case_type=case_type[:50],
            priority=priority[:10],
            preconditions=preconditions or None,
            steps=parsed_steps or [],
            expected_result=expected_result or None,
            test_data=test_data or None,
            related_interface=(related_interface or "")[:500] or None,
            remarks=remarks or None,
            status="draft",
        )
        db.add(case)
        if case.scenario:
            # 场景实体 get-or-create,让「场景设计」页按实体展示/归档/改名
            existing_scenario = (
                await db.execute(
                    select(APIScenario).where(
                        APIScenario.project_id == project.id,
                        APIScenario.name == case.scenario,
                    )
                )
            ).scalar_one_or_none()
            if not existing_scenario:
                db.add(APIScenario(project_id=project.id, name=case.scenario))
        await db.commit()
        data: dict[str, Any] = {**_case_brief(case), "id": str(case.id)}
        if not with_script:
            data["message"] = "已创建(无脚本草稿)。如需执行,可稍后 regenerate_api_case_script 补脚本"
        else:
            try:
                script_path = await script_regen.regenerate_case_script_service(db, project, case)
                data["script_path"] = script_path
                data["has_script"] = True
                data["message"] = "已创建并生成 pytest 脚本(script-writer 规范、复用内建框架),可直接执行"
            except Exception as exc:  # noqa: BLE001
                logger.warning("用例 %s 创建后脚本生成失败: %s", case.case_no, exc)
                data["script_error"] = (
                    f"脚本生成失败({type(exc).__name__}: {exc}),用例已保留为无脚本草稿;"
                    "可稍后 regenerate_api_case_script 重试"
                )
        return json.dumps({"success": True, "data": data}, ensure_ascii=False, indent=2)
    return _fail("数据库连接不可用")


@tool
async def update_api_case(
    project_identifier: str,
    case_no: str,
    title: str | None = None,
    module: str | None = None,
    sub_module: str | None = None,
    scenario: str | None = None,
    feature_point: str | None = None,
    case_type: str | None = None,
    priority: str | None = None,
    preconditions: str | None = None,
    steps: str | None = None,
    expected_result: str | None = None,
    test_data: str | None = None,
    related_interface: str | None = None,
    remarks: str | None = None,
    status: str | None = None,
) -> str:
    """编辑单条 API 用例的字段(只传要改的字段)。改动影响脚本内容的字段(标题/前置/步骤/预期/数据/接口)会自动标记脚本待更新。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        case_no: 用例编号,如 "AC-050"(不确定时先用 query_api_cases 查)
        title: 测试目的
        module: 所属模块
        sub_module: 二级菜单
        scenario: 测试场景(业务场景名,如 登录场景)
        feature_point: 功能点
        case_type: 接口/正常、接口/边界、接口/异常、接口/鉴权、接口/场景
        priority: P0/P1/P2/P3
        preconditions: 前置条件
        steps: 测试步骤,JSON 字符串数组
        expected_result: 预期结果
        test_data: 测试数据
        related_interface: 关联接口
        remarks: 备注
        status: draft/adopted/archived
    """
    parsed_steps: list[dict[str, Any]] | str | None = None
    if steps is not None:
        parsed = _parse_steps(steps)
        if isinstance(parsed, str) and parsed:
            return _fail(parsed)
        parsed_steps = parsed
    async for db in get_db():
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        case = (
            await db.execute(
                select(APICase).where(
                    APICase.project_id == project.id, APICase.case_no == case_no
                )
            )
        ).scalar_one_or_none()
        if not case:
            return _fail(f"用例 {case_no} 不存在,可先调用 query_api_cases 检索实际编号")

        updates: dict[str, Any] = {
            "title": title, "module": module, "sub_module": sub_module,
            "scenario": scenario,
            "feature_point": feature_point, "case_type": case_type, "priority": priority,
            "preconditions": preconditions, "expected_result": expected_result,
            "test_data": test_data, "related_interface": related_interface,
            "remarks": remarks, "status": status,
        }
        applied = [k for k, v in updates.items() if v is not None]
        if parsed_steps is not None:
            applied.append("steps")
        if not applied:
            return _fail("没有要修改的字段")
        for k, v in updates.items():
            if v is not None:
                setattr(case, k, v)
        if parsed_steps is not None:
            case.steps = parsed_steps
        if case_type is not None:
            case.is_scenario = case.case_type == "接口/场景"
        if set(applied) & set(_SCRIPT_FIELDS) and case.script_path:
            case.script_stale = True
        await db.commit()
        return json.dumps(
            {"success": True,
             "data": {**_case_brief(case),
                      "updated_fields": applied,
                      "script_stale": case.script_stale}},
            ensure_ascii=False,
            indent=2,
        )
    return _fail("数据库连接不可用")


@tool
async def delete_api_cases(project_identifier: str, case_nos: str) -> str:
    """删除一条或多条 API 用例(只删用例记录;磁盘上的 pytest 脚本与历史运行记录保留)。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        case_nos: 用例编号,多条用逗号/空格分隔,如 "AC-050, AC-051"(不确定编号时先用 query_api_cases 查,禁止盲删)
    """
    nos = [x.strip() for x in re.split(r"[,\s,]+", case_nos) if x.strip()]
    if not nos:
        return _fail("case_nos 为空")
    async for db in get_db():
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        rows = (
            await db.execute(
                select(APICase).where(
                    APICase.project_id == project.id, APICase.case_no.in_(nos)
                )
            )
        ).scalars().all()
        found = {c.case_no for c in rows}
        missing = [n for n in nos if n not in found]
        for row in rows:
            await db.delete(row)
        await db.commit()
        return json.dumps(
            {"success": True, "deleted": len(rows),
             "deleted_case_nos": sorted(found), "missing": missing},
            ensure_ascii=False,
            indent=2,
        )
    return _fail("数据库连接不可用")


@tool
async def run_api_cases(
    project_identifier: str,
    case_nos: str | None = None,
    search: str | None = None,
    status: str | None = None,
    priority: str | None = None,
    only_with_script: bool = True,
    max_cases: int = 50,
) -> str:
    """执行 API 用例脚本(逐条跑 pytest,写 ATR-* 运行记录并回报通过率)。支持四种指定方式,优先级从高到低:
    1) case_nos 指定编号列表;2) search 关键字模糊过滤;3) status/priority 过滤;4) 都不传 = 项目全部带脚本用例。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        case_nos: 用例编号,多条用逗号/空格分隔,如 "AC-050,AC-051";不传则按过滤条件执行
        search: 关键字模糊匹配(编号/测试目的/模块/关联接口/测试场景),如 "登录"、"POST /login"、"登录场景";用户说"执行某接口/场景的所有用例"时用它
        status: 状态过滤 draft/adopted/archived
        priority: 优先级过滤 P0/P1/P2/P3
        only_with_script: 保留参数;无脚本的用例物理上无法执行,总会被跳过并在结果 skipped_no_script 中列出
        max_cases: 单次最多执行条数(默认 50,上限 100;超过会拒绝,请先收窄范围)
    """
    limit = max(1, min(max_cases, 100))
    async for db in get_db():
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        conds = [APICase.project_id == project.id]
        if case_nos:
            nos = [x.strip() for x in re.split(r"[,\s,]+", case_nos) if x.strip()]
            conds.append(APICase.case_no.in_(nos))
        if search and search.strip():
            kw = f"%{search.strip()}%"
            conds.append(
                or_(
                    APICase.case_no.ilike(kw),
                    APICase.title.ilike(kw),
                    APICase.module.ilike(kw),
                    APICase.sub_module.ilike(kw),
                    APICase.scenario.ilike(kw),
                    APICase.related_interface.ilike(kw),
                )
            )
        if status:
            conds.append(APICase.status == status)
        if priority:
            conds.append(APICase.priority == priority)
        total = (
            await db.execute(select(func.count()).select_from(APICase).where(*conds))
        ).scalar_one()
        rows = (
            await db.execute(
                select(APICase).where(*conds).order_by(APICase.case_no.asc())
            )
        ).scalars().all()
        skipped_no_script = [c.case_no for c in rows if not c.script_path or not c.api_test_id]
        runnable = [c for c in rows if c.script_path and c.api_test_id]
        if len(runnable) > limit:
            return _fail(
                f"符合条件的可执行用例共 {len(runnable)} 条,超过本次上限 {limit}。"
                "请收窄范围后重试:指定 case_nos、给 search 关键字或加 status/priority 过滤,"
                "或调大 max_cases(<=100)。注意:用与本次完全相同的参数重试结果不会变化,禁止重复相同调用"
            )
        if not runnable:
            return _fail(
                f"符合条件的用例共 {total} 条,但都没有可执行脚本"
                "(可在「用例设计」重新生成,或对已入库用例点「重新生成脚本」)"
            )

        results: list[dict[str, Any]] = []
        for case in runnable:
            res = await case_runner.execute_case_script(db, project, case)
            entry: dict[str, Any] = {
                "case_no": case.case_no,
                "title": case.title,
                "identifier": res.get("identifier"),
                "status": res.get("status"),
                "passed": res.get("passed"),
                "failed": res.get("failed"),
                "skipped": res.get("skipped"),
                "duration_ms": res.get("duration_ms"),
                "error": res.get("error") or ((res.get("output_tail") or "")[-600:] or None),
            }
            if res.get("failure_category"):
                entry["failure_category"] = res["failure_category"]
                entry["suggestion"] = res.get("suggestion")
            if res.get("memory_hint"):
                entry["memory_hint"] = res["memory_hint"]
            results.append(entry)
        passed_n = sum(1 for r in results if r["status"] == "completed")
        failed_nos = [r["case_no"] for r in results if r["status"] != "completed"]
        payload: dict[str, Any] = {
            "success": True,
            "summary": {
                "executed": len(results),
                "passed_cases": passed_n,
                "failed_cases": len(results) - passed_n,
                "skipped_no_script": skipped_no_script,
            },
            "results": results,
        }
        if failed_nos:
            payload["next_step"] = (
                "存在失败/超时用例,按 failure_category 自愈:"
                "env_config→先 check_api_test_env 再报告;"
                "service_unreachable→不要空跑,报告用户服务不可达;"
                "assertion/script_error/auth/timeout→regenerate_api_case_script(带 fix_hint)修复后复跑,同一用例最多 3 轮,"
                "3 轮仍失败则停止并向用户输出人工介入说明。需要更详细堆栈时用 get_case_run_detail"
            )
        return json.dumps(payload, ensure_ascii=False, indent=2)
    return _fail("数据库连接不可用")


# ---------- 失败自愈(诊断 + 修复) ----------


@tool
async def check_api_test_env(project_identifier: str) -> str:
    """预检 API 用例执行环境:生效的 BASE_URL 及来源、被测服务可达性探针、pytest/allure/requests 依赖、鉴权相关环境变量配置情况(不回显账号密码)。批量执行前或出现 env_config/service_unreachable 类失败时使用。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
    """
    async for db in get_db():
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")

        env = os.environ
        apitest_env = env.get("APITEST_ENV", "dev")

        # 与 pytest 子进程完全同源的 base_url 解析(复用框架实现):
        # APITEST_BASE_URL 环境变量 → APITEST_ENV_DATASET 指定数据集 url 字段
        # → 项目里唯一带 url 字段的数据集(零配置自动发现) → 框架 config/settings 默认
        from deeptutor.testlab_backend.services.api_case_pipeline import _APITEST_ROOT

        root = str(_APITEST_ROOT)
        if root not in sys.path:
            sys.path.insert(0, root)
        os.environ.setdefault("APITEST_PLATFORM_URL", settings.platform_rest_url)
        os.environ.setdefault("APITEST_PLATFORM_TOKEN", settings.internal_api_token or "")
        os.environ.setdefault("APITEST_PROJECT_IDENTIFIER", project.identifier)
        from utils.data_loader import pick_env_dataset_url  # noqa: E402
        import config.settings as frame_settings  # noqa: E402

        base_url = frame_settings.BASE_URL
        if env.get("APITEST_BASE_URL"):
            base_url_source = "APITEST_BASE_URL 环境变量"
        elif env.get("APITEST_ENV_DATASET"):
            base_url_source = f"数据集「{env.get('APITEST_ENV_DATASET')}」的 url 字段(APITEST_ENV_DATASET 指定)"
        else:
            ds_name, _ = pick_env_dataset_url(project.identifier)
            base_url_source = (
                f"数据集「{ds_name}」的 url 字段(自动发现)"
                if ds_name
                else f"框架 config/settings.py [{apitest_env}] 默认值"
            )

        def _probe(url: str) -> dict[str, Any]:
            try:
                with urllib.request.urlopen(url, timeout=5) as resp:
                    return {"reachable": True, "http_status": resp.status}
            except urllib.error.HTTPError as exc:
                return {"reachable": True, "http_status": exc.code}
            except Exception as exc:  # noqa: BLE001
                return {"reachable": False, "error": f"{type(exc).__name__}: {exc}"}

        probe = await asyncio.to_thread(_probe, base_url)
        deps = {
            name: bool(importlib.util.find_spec(name))
            for name in ("pytest", "allure_pytest", "requests", "yaml")
        }
        env_vars = {
            "APITEST_ENV": env.get("APITEST_ENV") or "(未设置,默认 dev)",
            "APITEST_BASE_URL": env.get("APITEST_BASE_URL") or "(未设置,回退数据集/默认配置)",
            "APITEST_ENV_DATASET": env.get("APITEST_ENV_DATASET") or "(未设置=自动发现唯一带 url 字段的数据集)",
            "APITEST_TIMEOUT": env.get("APITEST_TIMEOUT") or "(未设置,默认 10s)",
            "APITEST_LOGIN_PATH": "已配置" if env.get("APITEST_LOGIN_PATH") else "未配置(需鉴权的用例会失败)",
            "APITEST_USERNAME/PASSWORD": "已配置" if (env.get("APITEST_USERNAME") and env.get("APITEST_PASSWORD")) else "未配置(脚本可从平台数据集读账号)",
            "APITEST_TOKEN_HEADER": env.get("APITEST_TOKEN_HEADER") or "(默认 Authorization)",
            "APITEST_TOKEN_PREFIX": env.get("APITEST_TOKEN_PREFIX") or "(默认空前缀)",
        }
        dep_missing = [k for k, ok in deps.items() if not ok]
        if dep_missing:
            verdict = "problem: 缺少依赖 " + ",".join(dep_missing)
        elif not probe.get("reachable"):
            verdict = "problem: 被测服务不可达(请先确认服务已启动、BASE_URL 指向正确环境,不要反复执行空耗)"
        elif base_url_source.startswith("框架 config/settings.py"):
            verdict = "warning: BASE_URL 来自框架默认值(未走环境变量或数据集);若目标不是该地址请配置 APITEST_BASE_URL 或在数据集页维护唯一带 url 字段的环境数据集"
        else:
            verdict = "ok"
        return json.dumps(
            {
                "success": True,
                "data": {
                    "base_url": base_url,
                    "base_url_source": base_url_source,
                    "probe": probe,
                    "dependencies": deps,
                    "env_vars": env_vars,
                    "verdict": verdict,
                    "note": "BASE_URL 解析顺序与 pytest 子进程一致:APITEST_BASE_URL → APITEST_ENV_DATASET 数据集 url 字段 → 唯一带 url 字段的数据集(自动发现) → 框架默认",
                },
            },
            ensure_ascii=False,
            indent=2,
        )
    return _fail("数据库连接不可用")


@tool
async def get_case_run_detail(
    project_identifier: str,
    case_no: str | None = None,
    run_identifier: str | None = None,
) -> str:
    """查看用例执行的完整错误信息:状态、error_message(pytest 输出尾部)、逐条断言失败堆栈。超时/报错的排查入口,先看这里再决定怎么修。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        case_no: 用例编号(如 "AC-008"),取该用例最近一次运行
        run_identifier: 运行标识(如 "ATR-20261023-AB12CD"),精确取该次运行;与 case_no 二选一,优先用它
    """
    if not run_identifier and not case_no:
        return _fail("case_no 与 run_identifier 至少传一个")
    async for db in get_db():
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        conds = [APITestRun.project_id == project.id]
        if run_identifier:
            conds.append(APITestRun.identifier == run_identifier)
        else:
            conds.append(APITestRun.execution_config["case_no"].astext == case_no)
        run = (
            await db.execute(
                select(APITestRun).where(*conds).order_by(APITestRun.created_at.desc()).limit(1)
            )
        ).scalar_one_or_none()
        if not run:
            return _fail("未找到对应运行记录,可先 get_api_case_runs 查历史")
        config = run.execution_config or {}
        category = config.get("failure_category")
        if not category and run.status != "completed":
            msg = run.error_message or ""
            category = case_runner._classify_failure(
                msg,
                {"failures": run.failed_tests or 0, "errors": 0},
                msg.startswith("执行超时"),
                1,
            )
        cases = [
            {
                "name": c.get("name"),
                "status": c.get("status"),
                "duration_ms": c.get("duration_ms"),
                "message": (c.get("message") or "")[:500] or None,
                "trace": (c.get("trace") or "")[-800:] or None,
            }
            for c in (config.get("cases") or [])[:10]
        ]
        return json.dumps(
            {
                "success": True,
                "data": {
                    "identifier": run.identifier,
                    "case_no": config.get("case_no"),
                    "status": run.status,
                    "failure_category": category,
                    "suggestion": case_runner.FAILURE_SUGGESTIONS.get(category) if category else None,
                    "total": run.total_tests,
                    "passed": run.passed_tests,
                    "failed": run.failed_tests,
                    "skipped": run.skipped_tests,
                    "duration_ms": run.duration_ms,
                    "created_at": run.created_at.isoformat() if run.created_at else None,
                    "error_message": (run.error_message or "")[-1500:] or None,
                    "cases": cases,
                    "report_path": run.report_path,
                },
            },
            ensure_ascii=False,
            indent=2,
        )
    return _fail("数据库连接不可用")


@tool
async def regenerate_api_case_script(
    project_identifier: str,
    case_no: str,
    fix_hint: str | None = None,
) -> str:
    """重新生成指定用例的 pytest 脚本并覆盖保存(自动清除 script_stale)。自愈修复手段:脚本写错、字段不匹配、接口规格变更导致失败时使用;修复后应 run_api_cases 复跑验证。环境/服务不可达类失败不要用它。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        case_no: 用例编号,如 "AC-008"
        fix_hint: 上次失败原因摘要(来自 get_case_run_detail 的 error_message/trace),会注入生成提示词做针对性修复;强烈建议带上
    """
    async for db in get_db():
        project = await _resolve_project(db, project_identifier)
        if not project:
            return _fail(f"项目 {project_identifier} 不存在")
        case = (
            await db.execute(
                select(APICase).where(
                    APICase.project_id == project.id,
                    APICase.case_no == case_no,
                )
            )
        ).scalar_one_or_none()
        if not case:
            return _fail(f"用例 {case_no} 不存在,可先调用 query_api_cases 检索实际编号")
        script_path = await script_regen.regenerate_case_script_service(
            db, project, case, fix_hint=fix_hint
        )
        return json.dumps(
            {
                "success": True,
                "case_no": case.case_no,
                "script_path": script_path,
                "note": "脚本已重新生成并覆盖保存;请对该用例复跑验证修复效果",
            },
            ensure_ascii=False,
            indent=2,
        )
    return _fail("数据库连接不可用")
