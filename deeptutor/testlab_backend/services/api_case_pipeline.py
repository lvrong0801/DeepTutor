"""
API 用例生成管线

四阶段任务化生成:接口调研 → 提取测试点 → 生成用例 → 生成脚本。
- 只有常驻 backend 持有执行器;临时 agent 工具进程经内部 REST 启动/查询。
- 事件持久化,支持迟到的游标/SSE 重放;backend 重启明确收口为取消。
- 文件以 case UUID 隔离;编号只用于展示,不是脚本归属依据。
"""

import asyncio
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import re
from typing import Any
from uuid import UUID, uuid4

from langchain_core.messages import HumanMessage
from sqlalchemy import select

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.models.api_case import APICase
from deeptutor.testlab_backend.models.api_endpoint import APIEndpoint
from deeptutor.testlab_backend.models.folder import Folder
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.services.case_gen_state import (
    TaskOwnerLost,
    finish_task_state,
)
from deeptutor.testlab_backend.services.testcase_pipeline import _gather_bounded, _llm_json

logger = logging.getLogger(__name__)

TERMINAL_EVENTS = {"complete", "error", "cancelled"}

_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_APITEST_ROOT = _PROJECT_ROOT / "backend" / "workspace" / "apitest"

STAGES = [
    ("research", "接口调研"),
    ("points", "提取测试点"),
    ("cases", "生成用例"),
    ("scripts", "生成脚本"),
]


class _TaskEntry:
    __slots__ = ("runner", "subscribers", "seq", "events", "info", "cancelled", "event_lock")

    def __init__(self, task_id: str, info: dict[str, Any]) -> None:
        self.runner: asyncio.Task | None = None
        self.subscribers: list[asyncio.Queue] = []
        self.seq = 0
        self.events: list[tuple[int, dict[str, Any]]] = []
        self.info = info  # {"id", "status", "mode", "endpoint_ids", "created_at", "error"}
        self.cancelled = False
        # Sequence allocation and persistence are one ordered operation. Parallel
        # script tasks must not let a later seq commit before an earlier event.
        self.event_lock = asyncio.Lock()


class APICaseTaskManager:
    """进程内生成任务注册表(事件缓冲重放,单 worker 部署假设)"""

    def __init__(self) -> None:
        self._entries: dict[str, _TaskEntry] = {}

    def create(self, info: dict[str, Any]) -> _TaskEntry:
        entry = _TaskEntry(info["id"], info)
        self._entries[info["id"]] = entry
        return entry

    def get(self, task_id: str) -> _TaskEntry | None:
        return self._entries.get(task_id)

    def list_tasks(self, project_id: str) -> list[dict[str, Any]]:
        return [
            e.info
            for e in sorted(
                (x for x in self._entries.values() if x.info.get("project_id") == project_id),
                key=lambda x: x.info["created_at"],
                reverse=True,
            )
        ]

    def release(self, task_id: str) -> None:
        """Discard only an unstarted registration; never cancel a persisted runner."""
        entry = self._entries.get(task_id)
        if entry is not None and entry.runner is not None:
            raise RuntimeError("有执行器的任务不能由读取方释放")
        self._entries.pop(task_id, None)

    def has_runner(self, task_id: str) -> bool:
        entry = self._entries.get(task_id)
        return bool(entry and entry.runner and not entry.runner.done())

    def subscribe(self, task_id: str) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue()
        entry = self._entries[task_id]
        entry.subscribers.append(queue)
        return queue

    def unsubscribe(self, task_id: str, queue: asyncio.Queue) -> None:
        entry = self._entries.get(task_id)
        if entry and queue in entry.subscribers:
            entry.subscribers.remove(queue)

    async def emit(self, task_id: str, event_type: str, data: dict[str, Any]) -> int:
        entry = self._entries[task_id]
        from deeptutor.testlab_backend.services.case_gen_state import append_event

        # State is authoritative for tools in other processes. Allocate and
        # persist a sequence atomically within this runner, then notify viewers.
        async with entry.event_lock:
            entry.seq += 1
            seq = entry.seq
            frame = {"seq": seq, "type": event_type, **data}
            await append_event(task_id, frame)
            entry.events.append((seq, frame))
            for queue in list(entry.subscribers):
                queue.put_nowait((seq, frame))
        return seq

    def request_cancel(self, task_id: str) -> bool:
        entry = self._entries.get(task_id)
        if not entry:
            return False
        entry.cancelled = True
        if entry.runner and not entry.runner.done():
            entry.runner.cancel()
            return True
        return False


task_manager = APICaseTaskManager()


def _load_api_skills(*names: str) -> str:
    """读取 api skill 全文拼为方法论约束块(每次运行重读文件)。

    查找顺序:测试平台自身 skills 根 → 基座个性化技能库(skill_bridge)。
    """
    from deeptutor.testlab_backend.services.skill_bridge import find_skill_text

    parts: list[str] = []
    for name in names:
        text = find_skill_text("api", name)
        if not text:
            continue
        parts.append(f"### Skill「{name}」全文\n{text}")
    if not parts:
        return ""
    return (
        "\n\n# 强制方法论规范(以下规范为团队正式工作标准,必须逐条遵循)"
        + "\n\n".join(parts)
        + "\n\n# 产出内容必须体现上述规范;与规范冲突时以规范为准。\n"
    )


def _endpoint_brief(ep: APIEndpoint, folder_name: str | None) -> str:
    """把接口规格压成 prompt 用文本"""
    def _j(value: Any) -> str:
        if not value:
            return ""
        text = json.dumps(value, ensure_ascii=False)
        return text[:1500]

    lines = [
        f"接口: {ep.method} {ep.path}",
        f"目录: {folder_name or '未分组'}",
        f"名称: {ep.summary or ep.display_name or ''}",
        f"描述: {(ep.description or '')[:500]}",
        f"鉴权: {'有(security 定义存在)' if ep.security else '无'}",
    ]
    if ep.parameters:
        lines.append(f"参数(parameters): {_j(ep.parameters)}")
    if ep.request_body:
        lines.append(f"请求体(request_body): {_j(ep.request_body)}")
    if ep.responses:
        lines.append(f"响应(responses): {_j(ep.responses)}")
    if ep.tags:
        lines.append(f"标签: {', '.join(ep.tags)}")
    return "\n".join(lines)


async def _generate_script(prompt: str) -> str:
    """非 JSON 输出:直接取文本并剥 markdown 围栏,瞬时错误有限重试"""
    from deeptutor.testlab_backend.core.llms import get_backup_text_model, text_model

    last_error: Exception | None = None
    for model in (text_model, get_backup_text_model()):
        if model is None:
            continue
        for _ in range(3):
            try:
                resp = await model.ainvoke([HumanMessage(content=prompt)])
                content = resp.content if isinstance(resp.content, str) else "".join(
                    c.get("text", "") for c in resp.content if isinstance(c, dict)
                )
                code = content.strip()
                fenced = re.search(r"```(?:python)?\s*(.+?)```", code, re.DOTALL)
                if fenced:
                    code = fenced.group(1).strip()
                if "def test_" in code:
                    return code
                last_error = ValueError("脚本中未找到 def test_ 函数")
            except Exception as exc:
                last_error = exc
                await asyncio.sleep(1.5)
    raise ValueError(f"脚本生成失败: {last_error}")


def _check_cancelled(entry: _TaskEntry) -> None:
    if entry.cancelled:
        raise asyncio.CancelledError()


async def _run_pipeline(task_id: str, payload: dict) -> None:
    entry = task_manager.get(task_id)
    assert entry is not None
    emit = lambda t, d: task_manager.emit(task_id, t, d)  # noqa: E731
    project_id = UUID(payload["project_id"])
    user_id = UUID(payload["user_id"])
    endpoint_ids = [UUID(x) for x in payload["endpoint_ids"]]
    mode = payload.get("mode", "single")  # single | combined
    extra_notes = (payload.get("notes") or "").strip()

    # 场景定向生成(2026-11-09):场景设计页「AI 生成测试」/ agent 工具
    # generate_cases_for_api_scenario 会带 scenario_name + scenario_folder_id,
    # 全部用例统一落该场景;不传则沿用 LLM 自判断 + 逐名 get-or-create 的路线。
    target_scenario_name = (payload.get("scenario_name") or "").strip() or None
    target_scenario_folder = payload.get("scenario_folder_id") or None  # str|None|"" (""与None等价:根)
    should_bind_folder = "scenario_folder_id" in payload and target_scenario_name is not None

    try:
        entry.info["status"] = "running"

        # ---------- 阶段 1:接口调研 ----------
        await emit("stage_start", {"stage": "research", "label": "接口调研"})
        async with async_session_factory() as session:
            project = (
                await session.execute(select(Project).where(Project.id == project_id))
            ).scalar_one_or_none()
            if not project:
                raise ValueError("项目不存在")
            rows = (
                await session.execute(
                    select(APIEndpoint, Folder.name)
                    .outerjoin(Folder, Folder.id == APIEndpoint.folder_id)
                    .where(APIEndpoint.project_id == project_id, APIEndpoint.id.in_(endpoint_ids))
                )
            ).all()
        if len(rows) != len(endpoint_ids):
            found = {str(ep.id) for ep, _ in rows}
            missing = [str(x) for x in endpoint_ids if str(x) not in found]
            raise ValueError(f"以下接口不存在: {missing}")
        endpoints = [(ep, folder) for ep, folder in rows]
        for ep, folder in endpoints:
            await emit("endpoint", {
                "endpoint_id": str(ep.id),
                "method": ep.method,
                "path": ep.path,
                "summary": ep.summary or ep.display_name or "",
                "module": folder or "未分组",
            })
        briefs = "\n\n---\n\n".join(_endpoint_brief(ep, folder) for ep, folder in endpoints)
        await emit("stage_end", {"stage": "research", "label": "接口调研", "count": len(endpoints)})
        _check_cancelled(entry)

        # ---------- 阶段 2:提取测试点 ----------
        await emit("stage_start", {"stage": "points", "label": "提取测试点"})
        skill_block = _load_api_skills("planner")
        if target_scenario_name:
            mode_desc = (
                f"本次为场景定向生成:「{target_scenario_name}」场景既有用例已给出,"
                "只提取其中没有覆盖的测试点,避免重复设计(scope 全部为 single)。"
            )
        elif mode == "combined" and len(endpoints) > 1:
            mode_desc = "本次为多接口组合场景模式:除每个接口的单接口测试点外,必须提炼跨接口业务流程场景点(基本流+备选流)。"
        elif mode == "incremental":
            mode_desc = "本次为增量生成模式:只针对新增或规格已变更的接口提取测试点并生成用例(scope 全部为 single),避免与既有用例重复设计。"
        else:
            mode_desc = "本次为单接口模式:仅提取每个接口自身的测试点(scope 全部为 single)。"
        existing_titles_block = ""
        if target_scenario_name:
            async with async_session_factory() as session:
                title_rows = (
                    await session.execute(
                        select(APICase.title).where(
                            APICase.project_id == project_id,
                            APICase.scenario == target_scenario_name,
                        )
                    )
                ).scalars().all()
            if title_rows:
                listed = "\n".join(f"- {t[:200]}" for t in title_rows[:50])
                existing_titles_block = (
                    f"# 场景「{target_scenario_name}」既有用例标题(共 {len(title_rows)} 条)\n"
                    f"{listed}\n\n"
                )
            await emit("stage_info", {
                "stage": "points", "label": "提取测试点",
                "message": f"场景定向目标「{target_scenario_name}」,既有用例 {len(title_rows)} 条",
            })
        points_prompt = (
            "你是资深接口测试工程师。请基于下列接口规格提取测试点。\n\n"
            f"# 生成模式\n{mode_desc}\n\n"
            f"{existing_titles_block}"
            f"# 接口规格\n{briefs}\n\n"
            + (f"# 用户补充要求\n{extra_notes}\n\n" if extra_notes else "")
            + "仅返回 JSON,格式见规范。"
            + skill_block
        )
        points_data = await _llm_json(points_prompt)
        points = points_data.get("points") or []
        if not points:
            raise ValueError("未提取到任何测试点")
        for p in points:
            await emit("test_point", {
                "id": p.get("id"),
                "scope": p.get("scope", "single"),
                "title": p.get("title", ""),
                "category": p.get("category", ""),
                "priority": p.get("priority", "P1"),
                "endpoint": p.get("endpoint", ""),
            })
        await emit("stage_end", {"stage": "points", "label": "提取测试点", "count": len(points)})
        _check_cancelled(entry)

        # ---------- 阶段 3:生成用例 ----------
        await emit("stage_start", {"stage": "cases", "label": "生成用例"})
        case_skill = _load_api_skills("case-design")
        points_json = json.dumps(points, ensure_ascii=False)

        from deeptutor.testlab_backend.services.api_case_identity import allocate_case_no

        async def _gen_cases_for_point(idx: int, point: dict) -> APICase | None:
            prompt = (
                "你是资深接口测试工程师。请把给定测试点展开为一条接口测试用例(Excel 13 列对齐)。\n\n"
                f"# 测试点\n{json.dumps(point, ensure_ascii=False)}\n\n"
                f"# 接口规格\n{briefs}\n\n"
                + (f"# 用户补充要求\n{extra_notes}\n\n" if extra_notes else "")
                + "仅返回 {\"cases\": [单个用例对象]} 格式的 JSON。"
                + case_skill
            )
            data = await _llm_json(prompt)
            cases = data.get("cases") or []
            if not cases:
                return None
            c = cases[0]
            related_eps = [
                str(ep.id) for ep, _ in endpoints
                if f"{ep.method} {ep.path}" in (c.get("related_interface") or point.get("endpoint") or "")
            ] or [str(ep.id) for ep, _ in endpoints]
            case = APICase(
                project_id=project_id,
                user_id=user_id,
                task_id=task_id,
                case_no=None,
                endpoint_ids=related_eps,
                is_scenario=True if target_scenario_name else (point.get("scope") == "scenario"),
                title=(c.get("title") or point.get("title") or "")[:500],
                module=(c.get("module") or endpoints[0][1] or "未分组")[:200],
                sub_module=(c.get("sub_module") or "")[:300] or None,
                scenario=(
                    (target_scenario_name or (c.get("scenario") or ""))[:200] or None
                ),
                feature_point=(c.get("feature_point") or "")[:300] or None,
                case_type=(c.get("case_type") or ("接口/场景" if point.get("scope") == "scenario" else "接口/正常"))[:50],
                priority=(c.get("priority") or point.get("priority") or "P1")[:10],
                preconditions=c.get("preconditions") or None,
                steps=c.get("steps") or [],
                expected_result=c.get("expected_result") or None,
                test_data=c.get("test_data") or None,
                related_interface=(c.get("related_interface") or point.get("endpoint") or "")[:500],
                remarks=c.get("remarks") or None,
                # 2026-11-15 用户钦定:生成的脚本/用例直接生效,不走"采纳"工位
                # (前端 api-scenario-artifacts 已同步移除采纳按钮/统计卡;
                #  后端 run_case 本就不查 status,这里只是让 status 标签与"已生效"语义对齐)
                status="adopted",
            )
            _check_cancelled(entry)
            async with async_session_factory() as session:
                # Number and commit in the same project-locked transaction.
                case.case_no = await allocate_case_no(session, project_id)
                session.add(case)
                await session.flush()
                await session.commit()
            return case

        results = await _gather_bounded(
            [_gen_cases_for_point(i, p) for i, p in enumerate(points)],
            propagate=(TaskOwnerLost,),
        )
        cases: list[APICase] = [c for c in results if c is not None]
        if not cases:
            raise ValueError("用例生成全部失败")
        for case in cases:
            await emit("case", {
                "id": str(case.id),
                "case_no": case.case_no,
                "title": case.title,
                "case_type": case.case_type,
                "priority": case.priority,
                "is_scenario": case.is_scenario,
                "related_interface": case.related_interface,
            })
        await emit("stage_end", {"stage": "cases", "label": "生成用例", "count": len(cases)})
        _check_cancelled(entry)

        # 场景实体同步:为本次产出用例的 scenario 名 get-or-create api_scenarios 行,
        # 让「场景设计」页能按实体展示/归档/改名
        from deeptutor.testlab_backend.models.api_scenario import APIScenario
        scenario_names = {c.scenario for c in cases if c.scenario}
        if target_scenario_name:
            # 场景定向:实体已存在(或新创建后已由调用方落库),只需回填 folder_id
            async with async_session_factory() as session:
                target_row = (
                    await session.execute(
                        select(APIScenario).where(
                            APIScenario.project_id == project_id,
                            APIScenario.name == target_scenario_name,
                        )
                    )
                ).scalar_one_or_none()
                if target_row is not None and should_bind_folder:
                    target_row.folder_id = UUID(target_scenario_folder) if target_scenario_folder else None
                    await session.commit()
        elif scenario_names:
            async with async_session_factory() as session:
                existing = (
                    await session.execute(
                        select(APIScenario.name).where(
                            APIScenario.project_id == project_id,
                            APIScenario.name.in_(scenario_names),
                        )
                    )
                ).scalars().all()
                for name in scenario_names - set(existing):
                    session.add(APIScenario(project_id=project_id, name=name))
                await session.commit()

        # ---------- 阶段 4:生成脚本 ----------
        await emit("stage_start", {"stage": "scripts", "label": "生成脚本"})
        script_skill = _load_api_skills("script-writer")
        tests_dir = _APITEST_ROOT / "tests" / project.identifier
        tests_dir.mkdir(parents=True, exist_ok=True)

        async def _gen_script_for_case(case: APICase) -> tuple[APICase, str] | None:
            case_json = json.dumps({
                "case_no": case.case_no,
                "title": case.title,
                "priority": case.priority,
                "preconditions": case.preconditions,
                "steps": case.steps,
                "expected_result": case.expected_result,
                "test_data": case.test_data,
                "related_interface": case.related_interface,
                "is_scenario": case.is_scenario,
            }, ensure_ascii=False)
            prompt = (
                "你是资深接口自动化工程师。请把下列接口用例写成可直接运行的 pytest 脚本。\n\n"
                f"# 用例\n{case_json}\n\n"
                f"# 接口规格\n{briefs}\n\n"
                + (f"# 用户补充要求\n{extra_notes}\n\n" if extra_notes else "")
                + "仅返回完整 python 脚本(可带 markdown 围栏),不要其他解释。"
                + script_skill
            )
            code = ""
            try:
                code = await _generate_script(prompt)
                quality_report = None
                from deeptutor.testlab_backend.services.generated_script_quality import (
                    validate_generated_script,
                )

                quality_report = await validate_generated_script(code)
                _check_cancelled(entry)
                from deeptutor.testlab_backend.services.api_case_identity import publish_case_script

                async with async_session_factory() as session:
                    current_project = await session.get(Project, project_id)
                    if current_project is None:
                        raise ValueError("项目不存在")
                    rel_path = await publish_case_script(
                        session, current_project, case, _APITEST_ROOT, code,
                        "api_case_pipeline",
                        {"task_id": task_id, "mode": mode, "quality_check": quality_report}, task_id,
                    )
                await emit("script", {
                    "case_id": str(case.id),
                    "case_no": case.case_no,
                    "script_path": rel_path,
                })
            except TaskOwnerLost:
                raise
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                entry.info.setdefault("artifact_errors", []).append(
                    f"{case.case_no}: {str(exc)[:400]}"
                )
                logger.warning("API case script failed for %s: %s", case.id, exc)
                return None
            return case, rel_path

        script_results = await _gather_bounded(
            [_gen_script_for_case(c) for c in cases],
            propagate=(TaskOwnerLost,),
        )
        scripts = [s for s in script_results if s is not None]
        if len(scripts) != len(cases):
            detail = (entry.info.get("artifact_errors") or [""])[0]
            raise ValueError(
                f"仅 {len(scripts)}/{len(cases)} 个脚本通过质量门并保存成功，"
                f"任务不得伪装为完整成功{('；' + detail) if detail else ''}"
            )
        await emit("stage_end", {"stage": "scripts", "label": "生成脚本", "count": len(scripts)})

        entry.info["status"] = "done"
        await finish_task_state(task_id, "done")
        await emit("summary", {
            "endpoints": len(endpoints),
            "points": len(points),
            "cases": len(cases),
            "scripts": len(scripts),
        })
        await emit("complete", {"message": f"生成完成:{len(cases)} 条用例,{len(scripts)} 个脚本"})
    except asyncio.CancelledError:
        entry.info["status"] = "cancelled"
        await finish_task_state(task_id, "cancelled", "任务已取消")
        await emit("cancelled", {"message": "任务已取消"})
        return
    except TaskOwnerLost as exc:
        entry.info["status"] = "cancelled"
        entry.info["error"] = str(exc)[:500]
        logger.warning("API case task owner lost; the recovered task must not write completion: %s", exc)
    except Exception as exc:
        logger.exception("api case pipeline failed: %s", exc)
        entry.info["status"] = "error"
        entry.info["error"] = str(exc)[:500]
        await finish_task_state(task_id, "error", str(exc)[:500])
        await emit("error", {"message": str(exc)[:500]})


async def create_task(project_id: UUID, user_id: UUID, payload: dict) -> dict[str, Any]:
    """创建生成任务并后台执行,返回任务信息"""
    task_id = uuid4().hex[:16]
    info = {
        "id": task_id,
        "project_id": str(project_id),
        "status": "pending",
        "mode": payload.get("mode", "single"),
        "endpoint_count": len(payload.get("endpoint_ids") or []),
        "error": None,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    entry = task_manager.create(info)
    # 运行状态落库(进程重启后可由启动疗伤扶正,2026-10-31 实案防线)
    from deeptutor.testlab_backend.services import case_gen_state

    try:
        await case_gen_state.create_task_state(
            task_id, project_id,
            {**payload, "project_id": str(project_id), "user_id": str(user_id)},
        )
    except Exception as exc:
        task_manager.release(task_id)
        raise RuntimeError(f"生成任务未能持久化，未启动后台执行器: {exc}") from exc
    entry.runner = asyncio.create_task(
        _run_pipeline(task_id, {**payload, "project_id": str(project_id), "user_id": str(user_id)})
    )
    return info
