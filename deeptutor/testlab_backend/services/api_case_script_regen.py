"""用例脚本重新生成

抽自 api_case_gen 路由 regenerate_case_script,供 REST 与 agent 工具共用:
按用例 13 列字段 + 关联接口规格生成 pytest 脚本,覆盖写入 tests/{项目}/,清 script_stale。
fix_hint 用于自愈场景:把上次失败原因注入提示词做针对性修复。
"""

import json
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from deeptutor.testlab_backend.models.api_case import APICase
from deeptutor.testlab_backend.models.api_endpoint import APIEndpoint
from deeptutor.testlab_backend.models.folder import Folder
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.services import api_case_pipeline as pipeline


async def regenerate_case_script_service(
    db: AsyncSession,
    project: Project,
    case: APICase,
    fix_hint: str | None = None,
) -> str:
    """重新生成单条用例的 pytest 脚本,返回相对 _APITEST_ROOT 的脚本路径。"""
    ep_ids = [UUID(x) for x in (case.endpoint_ids or []) if x]
    rows = []
    if ep_ids:
        rows = (
            await db.execute(
                select(APIEndpoint, Folder.name)
                .outerjoin(Folder, Folder.id == APIEndpoint.folder_id)
                .where(APIEndpoint.id.in_(ep_ids))
            )
        ).all()
    briefs = "\n\n---\n\n".join(pipeline._endpoint_brief(ep, folder) for ep, folder in rows) or "(接口规格缺失)"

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
    )
    if fix_hint and fix_hint.strip():
        hint = fix_hint.strip()[:1000]
        prompt += (
            "# 上次执行失败原因(请针对性修复,不要重蹈覆辙)\n"
            f"{hint}\n\n"
        )
    prompt += (
        "仅返回完整 python 脚本(可带 markdown 围栏),不要其他解释。"
        + pipeline._load_api_skills("script-writer")
    )
    code = await pipeline._generate_script(prompt)

    slug = (case.case_no or str(case.id)[:8]).lower().replace("-", "_")
    tests_dir = pipeline._APITEST_ROOT / "tests" / project.identifier
    tests_dir.mkdir(parents=True, exist_ok=True)
    path = tests_dir / f"test_{slug}.py"
    path.write_text(code, encoding="utf-8")

    case.script_path = str(path.relative_to(pipeline._APITEST_ROOT)).replace("\\", "/")
    case.script_stale = False
    if case.api_test_id is None:
        # 对话/手工用例第一次拿到脚本时补建执行层 APITest 并回填(管线同款惯例)——
        # 缺了它,run/run_api_cases/定时任务都会把该用例判为「暂无脚本」跳过(2026-10-30 实案)
        from deeptutor.testlab_backend.models.api_test import APITest

        existing = (
            await db.execute(
                select(APITest).where(
                    APITest.project_id == project.id, APITest.identifier == f"{project.identifier}-{case.case_no or slug.upper()}"
                )
            )
        ).scalar_one_or_none()
        if existing is None:
            existing = APITest(
                project_id=project.id,
                identifier=f"{project.identifier}-{case.case_no or slug.upper()}",
                name=case.title[:200],
                description=f"由对话/编辑生成脚本,关联用例 {case.case_no}",
                script_path=str(path),
                script_format="pytest",
                script_language="python",
                test_config={"case_id": str(case.id)},
                generated_by_agent="api_case_script_regen",
                total_endpoints=len(ep_ids) or 1,
                total_scenarios=1 if case.is_scenario else 0,
            )
            db.add(existing)
            await db.flush()
        case.api_test_id = existing.id
    await db.commit()
    return case.script_path
