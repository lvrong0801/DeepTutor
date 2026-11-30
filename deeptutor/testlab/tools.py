"""testlab Level-1 工具：主 Agent 可直接调用的测试平台业务操作。

走 REST（FastAPI :8002），不经过远程 LangGraph agent——适合轻量查询与
单点写操作；需要"生成 + X 步推理"的复杂任务仍应走远程 Capability。

所有工具均为用户在 /settings/tools 可开关型；项目/目录默认取
``TestlabSettings``，每次调用可显式覆盖。
"""

from __future__ import annotations

import json
from typing import Any

from deeptutor.core.tool_protocol import BaseTool, ToolDefinition, ToolParameter, ToolResult
from deeptutor.testlab.rest import DEFAULT_REST_BASE, TestlabRestClient, TestlabRestError
from deeptutor.testlab.settings import TestlabSettings


def _settings() -> TestlabSettings:
    return TestlabSettings.load()


def _rest_base() -> str:
    # 业务接口地址：设置/环境变量优先，DEFAULT_REST_BASE 兜底
    return (TestlabSettings.load().rest_base_url or DEFAULT_REST_BASE).rstrip("/")


def _err(zh_hint: str) -> ToolResult:
    return ToolResult(
        content=f"[testlab] {zh_hint}\n请先确认测试平台业务后端已启动（:8002），项目:PR-0001 目录存在。",
        metadata={"code": "testlab_rest_error", "retryable": True},
    )


def _fmt(items: list[dict[str, Any]], fields: tuple[str, ...], empty: str = "（空）") -> str:
    if not items:
        return empty
    lines = []
    for item in items:
        pairs = [f"{k}={item.get(k, '')}" for k in fields if item.get(k) not in (None, "")]
        lines.append("• " + " | ".join(pairs))
    return "\n".join(lines)


def _as_list(payload: Any) -> list[dict[str, Any]]:
    """REST 返回可能是 list / {items: list} / {records: list}。"""
    if isinstance(payload, list):
        return [p for p in payload if isinstance(p, dict)]
    if isinstance(payload, dict):
        for key in ("items", "records", "results", "data"):
            value = payload.get(key)
            if isinstance(value, list):
                return [p for p in value if isinstance(p, dict)]
    return []


class TestlabCaseLookupTool(BaseTool):
    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="testlab_case_lookup",
            description="按用例编号查询测试平台的测试用例详情（名称/优先级/步骤/状态/标签）",
            parameters=[
                ToolParameter(
                    name="identifier",
                    type="string",
                    description="用例编号，如 TC-644778",
                ),
                ToolParameter(
                    name="project_identifier",
                    type="string",
                    description="项目标识；缺省用 testlab 配置（PR-0001）",
                    required=False,
                ),
            ],
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        settings = _settings()
        project = kwargs.get("project_identifier") or settings.project_identifier
        identifier = str(kwargs.get("identifier") or "").strip()
        if not identifier:
            return ToolResult(content="请提供用例编号（identifier，如 TC-644778）。")
        try:
            async with TestlabRestClient(_rest_base()) as rest:
                case = await rest.get_test_case(project, identifier)
        except TestlabRestError as exc:
            return _err(str(exc))
        full = case.get("data") if isinstance(case.get("data"), dict) else case
        steps = full.get("steps") or full.get("test_case_steps") or []
        custom = full.get("custom_fields") or {}
        lines = [
            f"用例编号: {full.get('identifier') or identifier}",
            f"名称: {full.get('name')}",
            f"模块: {custom.get('module') or ''}",
            f"优先级: {full.get('priority')}",
            f"状态: {full.get('state') or full.get('status')}",
            f"模板: {full.get('template')}",
            f"描述: {full.get('description') or ''}",
        ]
        tags = full.get("tags") or []
        if tags:
            lines.append(f"标签: {', '.join(str(t) for t in tags)}")
        if steps:
            lines.append("步骤:")
            for i, step in enumerate(steps, start=1):
                if isinstance(step, dict):
                    action = step.get("action") or step.get("step") or ""
                    expected = step.get("expected_result")
                    suffix = f" | 预期: {expected}" if expected else ""
                    lines.append(f"  {i}. {action}{suffix}")
                else:
                    lines.append(f"  {i}. {step}")
        return ToolResult(content="\n".join(lines), metadata={"case": full})


class TestlabRunListTool(BaseTool):
    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="testlab_run_list",
            description="列出测试平台项目的测试运行（test run）及其状态",
            parameters=[
                ToolParameter(
                    name="project_identifier",
                    type="string",
                    description="项目标识；缺省用 testlab 配置（PR-0001）",
                    required=False,
                ),
                ToolParameter(
                    name="limit",
                    type="integer",
                    description="返回上限，默认 20",
                    required=False,
                    default=20,
                ),
            ],
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        settings = _settings()
        project = kwargs.get("project_identifier") or settings.project_identifier
        params = {}
        limit = kwargs.get("limit")
        for key in ("page_size", "limit"):
            if limit:
                params[key] = limit
                break
        try:
            async with TestlabRestClient(_rest_base()) as rest:
                payload = await rest.list_test_runs(project, **params)
        except TestlabRestError as exc:
            return _err(str(exc))
        items = _as_list(payload)
        if not items:
            return ToolResult(content="当前项目暂无测试运行。", metadata={"items": []})
        text = _fmt(items, ("identifier", "name", "status", "passed", "failed", "total"))
        return ToolResult(content=f"共 {len(items)} 个测试运行：\n{text}", metadata={"items": items})


class TestlabRunDetailTool(BaseTool):
    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="testlab_run_detail",
            description="查询指定测试运行的执行统计与详情",
            parameters=[
                ToolParameter(
                    name="identifier",
                    type="string",
                    description="运行编号，如 TR-xxxx",
                ),
                ToolParameter(
                    name="project_identifier",
                    type="string",
                    description="项目标识；缺省用 testlab 配置（PR-0001）",
                    required=False,
                ),
            ],
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        settings = _settings()
        project = kwargs.get("project_identifier") or settings.project_identifier
        identifier = str(kwargs.get("identifier") or "").strip()
        if not identifier:
            return ToolResult(content="请提供运行编号（identifier，如 TR-xxxx）。")
        try:
            async with TestlabRestClient(_rest_base()) as rest:
                run = await rest.get_test_run(project, identifier)
        except TestlabRestError as exc:
            return _err(str(exc))
        lines = [f"{k}: {run.get(k)}" for k in ("identifier", "name", "status", "passed", "failed", "blocked", "skipped", "total", "started_at", "finished_at") if run.get(k) not in (None, "")]
        return ToolResult(content="\n".join(lines), metadata={"run": run})


class TestlabPlanListTool(BaseTool):
    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="testlab_plan_list",
            description="列出测试平台项目的测试计划",
            parameters=[
                ToolParameter(
                    name="project_identifier",
                    type="string",
                    description="项目标识；缺省用 testlab 配置（PR-0001）",
                    required=False,
                ),
            ],
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        settings = _settings()
        project = kwargs.get("project_identifier") or settings.project_identifier
        try:
            async with TestlabRestClient(_rest_base()) as rest:
                payload = await rest.list_test_plans(project)
        except TestlabRestError as exc:
            return _err(str(exc))
        items = _as_list(payload)
        if not items:
            return ToolResult(content="当前项目暂无测试计划。", metadata={"items": []})
        text = _fmt(items, ("identifier", "name", "status", "total_cases", "pass_rate"))
        return ToolResult(content=f"共 {len(items)} 个测试计划：\n{text}", metadata={"items": items})


class TestlabScheduledListTool(BaseTool):
    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="testlab_scheduled_list",
            description="列出测试平台项目的定时测试任务（cron/启停/下次运行）",
            parameters=[
                ToolParameter(
                    name="project_identifier",
                    type="string",
                    description="项目标识；缺省用 testlab 配置（PR-0001）",
                    required=False,
                ),
            ],
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        settings = _settings()
        project = kwargs.get("project_identifier") or settings.project_identifier
        try:
            async with TestlabRestClient(_rest_base()) as rest:
                payload = await rest.list_scheduled_tasks(project)
        except TestlabRestError as exc:
            return _err(str(exc))
        items = _as_list(payload)
        if not items:
            return ToolResult(content="当前项目暂无定时任务。", metadata={"items": []})
        text = _fmt(items, ("id", "name", "cron_expression", "enabled", "target_type", "next_run_at"))
        return ToolResult(content=f"共 {len(items)} 个定时任务：\n{text}", metadata={"items": items})


class TestlabCaseCreateTool(BaseTool):
    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="testlab_case_create",
            description=(
                "在默认目录下创建一条测试用例（普通步骤模板）。"
                "适合 Agent 在解答过程中直接沉淀单条用例；批量生成/按知识库检索的场景请走 testcase_generate capability。"
            ),
            parameters=[
                ToolParameter(name="name", type="string", description="用例名称"),
                ToolParameter(
                    name="module",
                    type="string",
                    description="所属模块（如 用例管理）；缺省不写",
                    required=False,
                ),
                ToolParameter(
                    name="priority",
                    type="string",
                    description="优先级：low|medium|high|critical；默认 medium",
                    required=False,
                    default="medium",
                ),
                ToolParameter(
                    name="description",
                    type="string",
                    description="用例描述/目的",
                    required=False,
                ),
                ToolParameter(
                    name="preconditions",
                    type="string",
                    description="前置条件",
                    required=False,
                ),
                ToolParameter(
                    name="steps",
                    type="array",
                    description="步骤文本数组，如 ['打开登录页', '输入账号密码', '点击登录']",
                    required=False,
                ),
                ToolParameter(
                    name="folder_id",
                    type="string",
                    description="目录 ID；缺省用 testlab 配置（默认目录）",
                    required=False,
                ),
                ToolParameter(
                    name="project_identifier",
                    type="string",
                    description="项目标识；缺省用 testlab 配置（PR-0001）",
                    required=False,
                ),
            ],
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        settings = _settings()
        project = kwargs.get("project_identifier") or settings.project_identifier
        folder_id = kwargs.get("folder_id") or settings.folder_id
        name = str(kwargs.get("name") or "").strip()
        if not name:
            return ToolResult(content="请提供用例名称（name）。")

        payload: dict[str, Any] = {"name": name}
        for key in ("description", "preconditions"):
            value = kwargs.get(key)
            if value:
                payload[key] = value
        # TestCaseCreate 没有 module 顶级字段；随 custom_fields 透传（平台当前实现的习惯）
        module = str(kwargs.get("module") or "").strip()
        if module:
            payload["custom_fields"] = {"module": module}
        priority = str(kwargs.get("priority") or "medium").strip().lower()
        payload["priority"] = priority if priority in {"low", "medium", "high", "critical"} else "medium"
        payload["template"] = "test_case"

        steps = kwargs.get("steps")
        if isinstance(steps, list) and steps:
            payload["test_case_steps"] = [{"step": str(s)} for s in steps]

        try:
            async with TestlabRestClient(_rest_base()) as rest:
                case = await rest.create_test_case(project, folder_id, payload)
        except TestlabRestError as exc:
            return _err(str(exc))
        identifier = case.get("identifier") or ""
        # 知识沉淀：原生 loop / REST 工具共同收口到 testlab 创建记录
        from deeptutor.testlab.knowledge import record_creation

        record_creation(
            identifier=identifier,
            name=str(case.get("name", name)),
            origin="tool:testlab_case_create",
            priority=str(case.get("priority", priority)),
            module=module,
        )
        return ToolResult(
            content=f"已创建：用例编号 {identifier} | 名称 {case.get('name')} | 优先级 {case.get('priority')}",
            metadata={"case": case},
        )


__all__ = [
    "TestlabCaseLookupTool",
    "TestlabCaseCreateTool",
    "TestlabPlanListTool",
    "TestlabRunDetailTool",
    "TestlabRunListTool",
    "TestlabScheduledListTool",
]
