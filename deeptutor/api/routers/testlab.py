"""testlab 工作台 API：把测试平台业务接口代理给 DeepTutor 前端。

前端只与基座对话；基座按 TestlabSettings 转发到 :8002。错误统一翻译为
HTTP 502/504，由前端按 detail 文本展示（不暴露内部堆栈）。
"""

from __future__ import annotations

import asyncio
import io
import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from deeptutor.api.routers.auth import require_admin
from deeptutor.testlab.rest import DEFAULT_REST_BASE, TestlabRestClient, TestlabRestError
from deeptutor.testlab.settings import TestlabSettings

logger = logging.getLogger(__name__)

router = APIRouter()


class CaseStepsBody(BaseModel):
    name: str = Field(min_length=1)
    module: str = ""
    priority: str = "medium"
    description: str = ""
    preconditions: str = ""
    steps: list[str] = Field(default_factory=list)
    folder_id: str = ""
    project_identifier: str = ""


class ProjectCreateBody(BaseModel):
    name: str = Field(min_length=1)
    description: str = ""


# 项目制工作台：各域列表的透传允许列表（kind → 相对路径模板，{p}=项目标识）
_RECORD_KINDS: dict[str, str] = {
    "cases": "/projects/{p}/testcase/cases",
    "api-cases": "/projects/{p}/api-cases",
    "api-tests": "/projects/{p}/api-tests",
    "web-tests": "/projects/{p}/web-tests",
    "perf-scenarios": "/projects/{p}/perf-scenarios",
    "perf-runs": "/projects/{p}/perf-runs",
    "pentests": "/projects/{p}/pentests",
    "android": "/projects/{p}/android-tests/scenarios",
    "scheduled": "/projects/{p}/scheduled-tasks",
    "plans": "/projects/{p}/test-plans",
    "runs": "/projects/{p}/test-runs",
    "infra": "/projects/{p}/infra-targets",
    # ---- 用例生成域（/testcase/*）：批次 / 测试点 / 任务 / 用例库 ----
    "points": "/projects/{p}/testcase/points",
    "batches": "/projects/{p}/testcase/analysis-batches",
    "tasks": "/projects/{p}/testcase/tasks",
    # ---- 数据集与报告 ----
    # 数据集接口按模块（api/web/perf）分开，路径相同、靠固定 query 区分
    "datasets-api": "/projects/{p}/datasets",
    "datasets-web": "/projects/{p}/datasets",
    "datasets-perf": "/projects/{p}/datasets",
    "reports": "/projects/{p}/reports/summary",
    "documents": "/projects/{p}/testcase/documents",
}

# 少数域需要固定查询参数（kind → 参数）
_RECORD_FIXED_PARAMS: dict[str, dict[str, Any]] = {
    "datasets-api": {"module": "api"},
    "datasets-web": {"module": "web"},
    "datasets-perf": {"module": "perf"},
}

# 少数域的项目标识走查询参数而不是路径（测试平台原样如此）：kind → (路径, 查询键)
_QUERY_RECORD_KINDS: dict[str, tuple[str, str]] = {
    "scenarios": ("/scenarios", "project_id"),
}

# 平台级资源库（不随项目变化）
_PLATFORM_RECORD_KINDS: dict[str, str] = {
    "skills": "/skill-store",
    "mcp": "/mcp-servers",
}


def _project(project_identifier: str | None) -> str:
    return (project_identifier or TestlabSettings.load().project_identifier).strip()


@router.get("/projects")
async def list_projects(page: int = 1, page_size: int = 50) -> Any:
    return await _run(
        lambda rest: rest.list_projects(page=page, page_size=page_size)
    )


@router.post("/projects")
async def create_project(body: ProjectCreateBody) -> Any:
    return await _run(
        lambda rest: rest.create_project({"name": body.name, "description": body.description})
    )


@router.get("/records/{kind}")
async def list_records(
    kind: str,
    project_identifier: str = "",
    page: int = 1,
    page_size: int = 20,
    status: str = "",
) -> Any:
    """一个项目下某个测试域的列表透传。

    三种挂载方式：路径内含项目标识、项目标识走查询参数、平台级资源库。
    都只允许白名单内的相对路径，前端无法借此访问任意内部接口。
    """
    params: dict[str, Any] = {"page": page, "page_size": page_size}
    if status:
        params["status"] = status

    platform_path = _PLATFORM_RECORD_KINDS.get(kind)
    if platform_path is not None:
        return await _run(lambda rest: rest.raw_get(platform_path, **params))

    query_spec = _QUERY_RECORD_KINDS.get(kind)
    if query_spec is not None:
        path, key = query_spec
        params[key] = _project(project_identifier)
        return await _run(lambda rest: rest.raw_get(path, **params))

    template = _RECORD_KINDS.get(kind)
    if template is None:
        raise HTTPException(status_code=404, detail=f"未知记录类型：{kind}")
    params.update(_RECORD_FIXED_PARAMS.get(kind, {}))
    path = template.format(p=_project(project_identifier))
    return await _run(lambda rest: rest.raw_get(path, **params))


async def _run(fn: Any, *args: Any, **kwargs: Any) -> Any:
    base = (TestlabSettings.load().rest_base_url or DEFAULT_REST_BASE).rstrip("/")
    try:
        async with TestlabRestClient(base) as rest:
            return await fn(rest, *args, **kwargs)
    except TestlabRestError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/cases/{identifier}")
async def get_case(identifier: str, project_identifier: str = "") -> dict[str, Any]:
    project = project_identifier or TestlabSettings.load().project_identifier
    return await _run(lambda rest: rest.get_test_case(project, identifier))


@router.post("/cases")
async def create_case(body: CaseStepsBody) -> dict[str, Any]:
    settings = TestlabSettings.load()
    project = body.project_identifier or settings.project_identifier
    folder_id = body.folder_id or settings.folder_id
    payload: dict[str, Any] = {"name": body.name, "template": "test_case"}
    if body.description:
        payload["description"] = body.description
    if body.preconditions:
        payload["preconditions"] = body.preconditions
    if body.module:
        payload["custom_fields"] = {"module": body.module}
    priority = body.priority.strip().lower()
    payload["priority"] = priority if priority in {"low", "medium", "high", "critical"} else "medium"
    if body.steps:
        payload["test_case_steps"] = [{"step": step} for step in body.steps if str(step).strip()]
    created = await _run(lambda rest: rest.create_test_case(project, folder_id, payload))
    from deeptutor.testlab.knowledge import record_creation

    record_creation(
        identifier=str(created.get("identifier", "")),
        name=str(created.get("name", body.name)),
        origin="api:workbench",
        priority=str(created.get("priority", payload["priority"])),
        module=body.module,
    )
    return created


@router.get("/runs")
async def list_runs(project_identifier: str = "", limit: int = 20) -> Any:
    project = project_identifier or TestlabSettings.load().project_identifier
    params = {"page_size": limit} if limit else {}
    return await _run(lambda rest: rest.list_test_runs(project, **params))


@router.get("/plans")
async def list_plans(project_identifier: str = "") -> Any:
    project = project_identifier or TestlabSettings.load().project_identifier
    return await _run(lambda rest: rest.list_test_plans(project))


@router.get("/scheduled")
async def list_scheduled(project_identifier: str = "") -> Any:
    project = project_identifier or TestlabSettings.load().project_identifier
    return await _run(lambda rest: rest.list_scheduled_tasks(project))


# ---------------------------------------------------------------------------
# 平台级动作：全栈分析服务（gitnexus）状态与唤起
# ---------------------------------------------------------------------------


@router.get("/platform/gitnexus")
async def gitnexus_status() -> Any:
    return await _run(lambda rest: rest.raw_get("/gitnexus/status"))


@router.post("/platform/gitnexus/ensure")
async def gitnexus_ensure() -> Any:
    return await _run(lambda rest: rest.raw_post("/gitnexus/ensure"))


# ---------------------------------------------------------------------------
# 能力触发器：从工作台直接触发一个 testlab capability（非流式聚合返回）
# ---------------------------------------------------------------------------


@router.get("/knowledge")
async def list_knowledge(limit: int = 50) -> list[dict[str, Any]]:
    from deeptutor.testlab.knowledge import recent_creations

    return recent_creations(limit=max(1, min(limit, 200)))


@router.get("/capabilities")
async def list_capabilities() -> list[dict[str, str]]:
    from deeptutor.modules.catalog import contribution_enabled, contribution_owner
    from deeptutor.runtime.bootstrap.builtin_capabilities import BUILTIN_CAPABILITY_SPECS

    return [
        {
            "name": name,
            "description": spec.manifest.description,
            "stages": "/".join(spec.manifest.stages),
        }
        for name, spec in BUILTIN_CAPABILITY_SPECS.items()
        if contribution_owner("capabilities", name) == "testlab"
        and contribution_enabled("capabilities", name)
    ]


class RunCapabilityBody(BaseModel):
    capability: str
    message: str = Field(min_length=1)
    language: str = "zh"
    project_identifier: str = ""
    config_overrides: dict[str, Any] = Field(default_factory=dict)


class EventRecord(BaseModel):
    type: str
    stage: str = ""
    content: str = ""


@router.post("/run-capability")
async def run_capability(body: RunCapabilityBody) -> dict[str, Any]:
    import asyncio
    import importlib

    from deeptutor.core.context import UnifiedContext
    from deeptutor.modules.catalog import contribution_enabled, contribution_owner
    from deeptutor.runtime.bootstrap.builtin_capabilities import BUILTIN_CAPABILITY_SPECS
    from deeptutor.runtime.stream_bus import StreamBus

    name = body.capability.strip()
    if not name or name not in BUILTIN_CAPABILITY_SPECS:
        raise HTTPException(status_code=404, detail=f"未知能力：{name}")
    if contribution_owner("capabilities", name) != "testlab" or not contribution_enabled(
        "capabilities", name
    ):
        raise HTTPException(
            status_code=403,
            detail="此入口只允许调用 testlab 模块下的能力",
        )

    spec = BUILTIN_CAPABILITY_SPECS[name]
    module_path, class_name = spec.class_path.rsplit(":", 1)
    capability_class = getattr(importlib.import_module(module_path), class_name)
    capability = capability_class()

    bus = StreamBus()
    events: list[dict[str, Any]] = []

    async def consume() -> None:
        async for event in bus.subscribe():
            events.append(event.to_dict())

    consumer = asyncio.create_task(consume())
    overrides = dict(body.config_overrides or {})
    if body.project_identifier:
        overrides.setdefault("project_identifier", body.project_identifier)
    context = UnifiedContext(
        session_id=f"testlab-ui-{name}",
        language=body.language,
        user_message=body.message,
        config_overrides=overrides,
    )
    try:
        await capability.run(context, bus)
    except Exception as exc:  # noqa: BLE001 - 工作台面需可靠可见
        raise HTTPException(status_code=500, detail=f"能力执行失败：{exc}") from exc
    finally:
        bus.mark_closed()
        await asyncio.sleep(0.2)
        consumer.cancel()

    result_payload: dict[str, Any] = {}
    ordered: list[EventRecord] = []
    for event in events:
        if event["type"] == "result":
            result_payload = event.get("metadata", {})
        ordered.append(
            EventRecord(
                type=event["type"],
                stage=event.get("stage", ""),
                content=event.get("content", "")[:500],
            )
        )
    return {
        "capability": name,
        "response": result_payload.get("response", ""),
        "testlab": result_payload.get("testlab", {}),
        "events": [record.model_dump() for record in ordered],
    }


# ---------------------------------------------------------------------------
# 技能库融合：测试平台 skill-store 协议 → DeepTutor 原生技能服务
#
# 测试平台的技能页按 skill-store 协议通信（列表/内容/安装/卸载）。这里不复用
# :8002 的独立存储，而是把协议适配到基座自己的 SkillService（/api/skills 同一
# 份数据）：Git/压缩包安装走 install_tree（整包导入，含辅助文件），Agent 绑定
# 在基座按用户/工作区生效，协议层保留但恒为空。
# ---------------------------------------------------------------------------


def _skill_service():
    from deeptutor.services.skill import get_skill_service

    return get_skill_service()


def _skill_item(info: Any) -> dict[str, Any]:
    source = getattr(info, "source", "user")
    return {
        "slug": info.name,
        "name": info.name,
        "description": info.description,
        "license": None,
        "source_type": source,
        "source_url": None,
        "source_ref": None,
        "group": None,
        "group_agent": None,
        "agents": [],
        "removable": source == "user",
        "created_at": None,
    }


def _agent_to_dict(spec: Any) -> dict[str, Any]:
    return {"name": spec.agent, "label": spec.label, "skills_dir": f".claude/skills/{spec.group}"}


def _scan_skill_roots(root: Path) -> list[Path]:
    """找出 root 下所有含 SKILL.md 的目录（根目录本身优先）。"""
    if (root / "SKILL.md").is_file():
        return [root]
    found: list[Path] = []
    skip_parts = {".git", "node_modules", "__pycache__", ".venv"}
    for path in sorted(root.rglob("SKILL.md")):
        if any(part in skip_parts for part in path.parts):
            continue
        found.append(path.parent)
    return found


def _install_roots(
    roots: list[Path],
    origin_type: str,
    origin_ref: str,
) -> dict[str, Any]:
    from deeptutor.services.skill.service import (
        SkillExistsError,
        SkillImportError,
    )

    service = _skill_service()
    installed: list[dict[str, Any]] = []
    warnings: list[str] = []
    for source_dir in roots:
        try:
            result = service.install_tree(
                source_dir,
                origin={"type": origin_type, "ref": origin_ref} if origin_ref else None,
                extra_tags=[origin_type] if origin_type else None,
            )
        except SkillExistsError as exc:
            warnings.append(f"{source_dir.name} 已存在，跳过：{exc}")
            continue
        except SkillImportError as exc:
            warnings.append(f"{source_dir.name} 导入失败：{exc}")
            continue
        installed.append(_skill_item(result.info))
        if result.skipped:
            warnings.extend(
                f"{source_dir.name}/{rel} 未导入：{reason}" for rel, reason in result.skipped
            )
    return {"installed": installed, "count": len(installed), "warnings": warnings}


class SkillGitInstallBody(BaseModel):
    url: str = Field(min_length=1)
    subdir: str = ""


@router.post("/skill-store/install")
async def skill_store_install_git(payload: SkillGitInstallBody) -> dict[str, Any]:
    """浅克隆 Git 仓库，扫描含 SKILL.md 的目录并整包导入基座技能库。"""
    import subprocess
    import tempfile

    url = payload.url.strip()
    if not url:
        raise HTTPException(status_code=400, detail="请提供 git 仓库地址")

    with tempfile.TemporaryDirectory(prefix="skill-git-") as tmp:
        target = Path(tmp) / "repo"
        proc = await asyncio.to_thread(
            subprocess.run,
            ["git", "clone", "--depth", "1", "--single-branch", url, str(target)],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if proc.returncode != 0:
            raise HTTPException(
                status_code=502,
                detail=f"git clone 失败：{(proc.stderr or proc.stdout).strip()[:400]}",
            )
        scan_root = target
        if payload.subdir.strip():
            sub = (target / payload.subdir.strip()).resolve()
            if not sub.is_relative_to(target.resolve()) or not sub.is_dir():
                raise HTTPException(status_code=400, detail=f"子目录不存在：{payload.subdir}")
            scan_root = sub
        roots = await asyncio.to_thread(_scan_skill_roots, scan_root)
        if not roots:
            raise HTTPException(status_code=400, detail="仓库中没有找到包含 SKILL.md 的目录")
        return await asyncio.to_thread(
            _install_roots, roots, "git", url
        )


@router.post("/skill-store/upload")
async def skill_store_upload_zip(file: UploadFile) -> dict[str, Any]:
    """接收技能压缩包，安全解压后整包导入基座技能库。"""
    import tempfile
    import zipfile

    data = await file.read()
    if len(data) > 100 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="压缩包超过 100MB 上限")

    with tempfile.TemporaryDirectory(prefix="skill-zip-") as tmp:
        target = Path(tmp) / "pkg"
        target.mkdir()
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                for member in archive.infolist():
                    name = member.filename
                    if not name or name.startswith("/") or ".." in Path(name).parts:
                        raise HTTPException(
                            status_code=400, detail=f"压缩包包含不安全路径：{name}"
                        )
                    if member.is_dir():
                        continue
                    dest = (target / name).resolve()
                    if not dest.is_relative_to(target.resolve()):
                        raise HTTPException(
                            status_code=400, detail=f"压缩包包含不安全路径：{name}"
                        )
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(archive.read(member))
        except zipfile.BadZipFile as exc:
            raise HTTPException(status_code=400, detail=f"无法读取压缩包：{exc}") from exc
        roots = await asyncio.to_thread(_scan_skill_roots, target)
        if not roots:
            raise HTTPException(status_code=400, detail="压缩包中没有找到包含 SKILL.md 的目录")
        return await asyncio.to_thread(
            _install_roots, roots, "upload", file.filename or ""
        )


@router.get("/skill-store/agents")
async def skill_store_agents() -> dict[str, Any]:
    """返回测试平台各 agent 的归属列表(用于按 agent 分组与绑定)"""
    from deeptutor.testlab_backend.services.skill_registry import all_agents

    return {"items": [_agent_to_dict(spec) for spec in all_agents()]}


@router.get("/skill-store")
async def skill_store_list() -> dict[str, Any]:
    """合并基座个性化技能(builtin/user)+ 测试平台各 agent 声明的方法论技能"""
    from deeptutor.testlab_backend.services.skill_registry import list_all_testlab_skills

    base_items = [_skill_item(info) for info in _skill_service().list_skills()]
    testlab_items = list_all_testlab_skills()
    items = base_items + testlab_items
    return {"items": items, "total": len(items)}


@router.get("/skill-store/{slug}/content")
async def skill_store_content(slug: str) -> dict[str, Any]:
    from deeptutor.services.skill.service import SkillNotFoundError

    # testlab 技能 slug 是 "<group>/<name>"
    if "/" in slug:
        from deeptutor.testlab_backend.services.skill_registry import read_skill_content

        content = read_skill_content(slug)
        if content is None:
            raise HTTPException(status_code=404, detail=f"技能文件不存在:{slug}")
        return {"slug": slug, "content": content}

    try:
        detail = _skill_service().get_detail(slug)
    except SkillNotFoundError:
        raise HTTPException(status_code=404, detail=f"技能不存在：{slug}") from None
    return {"slug": slug, "content": detail.content}


class SkillToggleBody(BaseModel):
    agent: str
    enabled: bool


class SkillAgentScanBody(BaseModel):
    url: str
    subdir: str = ""


class SkillAgentInstallBody(BaseModel):
    url: str
    subdir: str = ""
    in_repo_path: str
    skill_name: str = ""
    agents: list[str]


@router.post("/skill-store/scan-git")
async def skill_store_scan_git(body: SkillAgentScanBody) -> dict[str, Any]:
    """克隆 Git 仓库并列出其中所有 SKILL.md 候选(不落盘)"""
    from deeptutor.testlab_backend.services.agent_skill_installer import scan_git

    try:
        return await scan_git(body.url, body.subdir or None)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/skill-store/install-git-agent")
async def skill_store_install_git_agent(body: SkillAgentInstallBody) -> dict[str, Any]:
    """把仓库里某个 SKILL.md 所在目录同时拷到多个 agent 组目录"""
    from deeptutor.testlab_backend.services.agent_skill_installer import install_to_agents

    if not body.agents:
        raise HTTPException(status_code=400, detail="至少选择一个 agent")
    try:
        return await asyncio.to_thread(
            install_to_agents,
            url=body.url,
            subdir=body.subdir or None,
            in_repo_path=body.in_repo_path,
            skill_name=body.skill_name or None,
            agents=body.agents,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/skill-store/{slug}/toggle")
async def skill_store_toggle(slug: str, body: SkillToggleBody) -> dict[str, Any]:
    """启停 testlab 某 agent 下的一个方法论技能。

    slug = "<group>/<name>"。仅对 testlab 声明技能有效;基座技能不受此开关控制。
    """
    from deeptutor.testlab_backend.services.skill_registry import (
        agent_spec,
        is_skill_enabled,
        scan_group_skills,
        set_skill_enabled,
    )

    if "/" not in slug:
        raise HTTPException(status_code=400, detail="toggle 仅适用于 testlab 技能(slug 形如 <group>/<name>)")
    group, _, name = slug.partition("/")
    spec = agent_spec(body.agent)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"未知 agent:{body.agent}")
    if spec.group != group:
        raise HTTPException(status_code=400, detail=f"技能 {slug} 不属于 agent {body.agent}(归属组={spec.group})")
    if name not in {n for n, _ in scan_group_skills(spec.group)}:
        raise HTTPException(status_code=404, detail=f"agent {body.agent} 未声明技能 {name}")

    set_skill_enabled(body.agent, name, body.enabled)
    return {
        "slug": slug,
        "agent": body.agent,
        "enabled": is_skill_enabled(body.agent, name),
    }


class SkillBindingBody(BaseModel):
    """testlab 技能的绑定以 enabled 为准:勾选 = enabled,不勾 = disabled(不重写目录)"""
    agents: list[str]


@router.put("/skill-store/{slug}/bindings")
async def skill_store_bindings(slug: str, body: SkillBindingBody | None = None) -> dict[str, Any]:
    from deeptutor.testlab_backend.services.skill_registry import (
        group_agent,
        is_skill_enabled,
        scan_group_skills,
        set_skill_enabled,
    )

    if "/" not in slug:
        return {
            "skill_ref": slug,
            "agents": [],
            "warnings": ["基座技能按用户/工作区全局生效,不需要 agent 绑定"],
        }

    group, _, name = slug.partition("/")
    desired = set(body.agents if body else [])
    warnings: list[str] = []
    # testlab 技能只属于其声明的那一个 agent;勾选=enable,不勾=disable
    # slug 的组段即归属,存在性按磁盘扫描判定
    target_agent = group_agent(group)
    if target_agent is None:
        raise HTTPException(status_code=404, detail=f"未知技能组:{group}")
    if name not in {n for n, _ in scan_group_skills(group)}:
        raise HTTPException(status_code=404, detail=f"未找到技能:{slug}")

    enable = target_agent in desired
    set_skill_enabled(target_agent, name, enable)
    return {
        "skill_ref": slug,
        "agents": [target_agent] if is_skill_enabled(target_agent, name) else [],
        "warnings": warnings,
    }


@router.delete("/skill-store/{slug}")
async def skill_store_delete(slug: str) -> dict[str, Any]:
    from deeptutor.services.skill.service import (
        SkillNotFoundError,
        SkillReadOnlyError,
    )

    try:
        _skill_service().delete(slug)
    except SkillNotFoundError:
        raise HTTPException(status_code=404, detail=f"技能不存在：{slug}") from None
    except SkillReadOnlyError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return {"deleted": True}


# Agent-scoped skill evolution is an independent admin surface. It never
# inherits the weaker authenticated-only policy of legacy Skill Store writes.
skill_evolution_router = APIRouter(
    prefix="/skill-evolution",
    dependencies=[Depends(require_admin)],
)


class SkillLearningBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    expected_revision: int = Field(ge=0)


class SkillEvaluationBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cases: list[dict[str, Any]] | None = None


class SkillDeploymentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_deployment_revision: int = Field(ge=0)
    reason: str = Field(default="", max_length=2000)


class SkillRevertBody(SkillDeploymentBody):
    target_revision_id: str = Field(min_length=36, max_length=36)


async def _skill_evolution_call(operation):
    from deeptutor.testlab_backend.services.skill_evolution_revisions import SkillEvolutionError

    try:
        return await operation
    except SkillEvolutionError as exc:
        raise exc.as_http_exception() from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Skill evolution operation failed")
        raise HTTPException(status_code=500, detail="Skill evolution operation failed") from exc


def _skill_evolution_payload(item: dict[str, Any]) -> dict[str, Any]:
    # Artifact paths are internal implementation details, not public evidence.
    return {
        key: value for key, value in item.items()
        if key not in {"package_path", "baseline_path"}
    }


@skill_evolution_router.get("/agents")
async def skill_evolution_agents():
    from deeptutor.testlab_backend.services.skill_evolution_service import list_learning_policies
    from deeptutor.testlab_backend.services.skill_registry import agent_spec
    from deeptutor.testlab_backend.services.skill_evolution_revisions import list_revisions

    return await _skill_evolution_call(_skill_evolution_agents_impl(
        list_learning_policies, agent_spec, list_revisions,
    ))


async def _skill_evolution_agents_impl(list_learning_policies, agent_spec, list_revisions):
    policies = await list_learning_policies()
    for policy in policies:
        policy.update({
            "label": agent_spec(policy["agent"]).label if agent_spec(policy["agent"]) else policy["agent"],
            "pending_count": len(await list_revisions(
                policy["agent"], ["draft", "evaluating", "ready"],
            )),
        })
    return {"items": policies}


@skill_evolution_router.put("/agents/{agent}/learning")
async def skill_evolution_learning(agent: str, body: SkillLearningBody):
    from deeptutor.testlab_backend.services.skill_evolution_service import set_learning_enabled

    return await _skill_evolution_call(set_learning_enabled(agent, body.enabled, body.expected_revision))


@skill_evolution_router.get("/agents/{agent}/candidates")
async def skill_evolution_candidates(agent: str):
    from deeptutor.testlab_backend.services.skill_evolution_revisions import list_revisions

    async def load():
        items = await list_revisions(agent)
        return {"items": [_skill_evolution_payload(item) for item in items]}

    return await _skill_evolution_call(load())


@skill_evolution_router.get("/agents/{agent}/candidates/{revision_id}")
async def skill_evolution_candidate(agent: str, revision_id: str):
    from deeptutor.testlab_backend.config.database import async_session_factory
    from deeptutor.testlab_backend.models.skill_evolution import SkillDeployment
    from deeptutor.testlab_backend.services.skill_evolution_revisions import revision_details

    async def load():
        item = await revision_details(revision_id)
        if item["agent"] != agent:
            raise HTTPException(status_code=404, detail="Candidate not found for this Agent")
        async with async_session_factory() as session:
            deployment = (await session.execute(
                select(SkillDeployment).where(
                    SkillDeployment.agent == agent,
                    SkillDeployment.skill_key == item["skill_key"],
                )
            )).scalar_one_or_none()
        item["deployment_revision"] = deployment.revision if deployment else 0
        return _skill_evolution_payload(item)

    return await _skill_evolution_call(load())


@skill_evolution_router.post("/agents/{agent}/candidates/{revision_id}/evaluate")
async def skill_evolution_evaluate(agent: str, revision_id: str, body: SkillEvaluationBody):
    from deeptutor.testlab_backend.services.skill_evolution_revisions import revision_details
    from deeptutor.testlab_backend.services.skill_evolution_replay import queue_evaluation

    async def run():
        if (await revision_details(revision_id))["agent"] != agent:
            raise HTTPException(status_code=404, detail="Candidate not found for this Agent")
        return await queue_evaluation(revision_id, body.cases)

    return await _skill_evolution_call(run())


@skill_evolution_router.post("/agents/{agent}/candidates/{revision_id}/adopt")
async def skill_evolution_adopt(agent: str, revision_id: str, body: SkillDeploymentBody):
    from deeptutor.testlab_backend.services.skill_evolution_revisions import (
        adopt_revision,
        revision_details,
    )

    async def run():
        if (await revision_details(revision_id))["agent"] != agent:
            raise HTTPException(status_code=404, detail="Candidate not found for this Agent")
        return await adopt_revision(revision_id, body.expected_deployment_revision)

    return await _skill_evolution_call(run())


@skill_evolution_router.post("/agents/{agent}/candidates/{revision_id}/reject")
async def skill_evolution_reject(agent: str, revision_id: str, body: SkillDeploymentBody):
    from deeptutor.testlab_backend.services.skill_evolution_revisions import (
        reject_revision,
        revision_details,
    )

    async def run():
        if (await revision_details(revision_id))["agent"] != agent:
            raise HTTPException(status_code=404, detail="Candidate not found for this Agent")
        return await reject_revision(revision_id, body.reason)

    return await _skill_evolution_call(run())


@skill_evolution_router.post("/agents/{agent}/revert")
async def skill_evolution_revert(agent: str, body: SkillRevertBody):
    from deeptutor.testlab_backend.services.skill_evolution_revisions import revert_skill

    return await _skill_evolution_call(
        revert_skill(agent, body.skill_key, body.target_revision_id, body.expected_deployment_revision)
    )


@skill_evolution_router.get("/jobs/{job_id}")
async def skill_evolution_job(job_id: str):
    from uuid import UUID

    from deeptutor.testlab_backend.config.database import async_session_factory
    from deeptutor.testlab_backend.models.skill_evolution import SkillEvolutionJob

    async def load():
        async with async_session_factory() as session:
            job = await session.get(SkillEvolutionJob, UUID(job_id))
            if job is None:
                raise KeyError("Evolution job not found")
            return {
                "id": str(job.id), "kind": job.kind, "agent": job.agent,
                "status": job.status, "result": job.result, "error": job.error,
            }

    return await _skill_evolution_call(load())


router.include_router(skill_evolution_router)


__all__ = ["router"]
