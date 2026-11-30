"""性能域工具 category 参数回归；不连接 DB、网关或压测机。"""
from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from deeptutor.testlab_backend.agents.perf.domain_registry import (
    DomainExecutionMiddleware, DomainInputError, _wrapped,
)
from deeptutor.testlab_backend.agents.perf.tools.scenario_tools import create_perf_scenario


@pytest.mark.asyncio
async def test_real_create_tool_accepts_same_domain_category_without_db_or_traffic(monkeypatch):
    middleware = DomainExecutionMiddleware("llm")
    monkeypatch.setattr(middleware, "check_ownership", AsyncMock(return_value=None))
    from langchain_core.tools import StructuredTool
    delegated = AsyncMock(return_value="accepted-without-model-or-DB")
    async def accept(**values):
        return await delegated(values)
    original = StructuredTool(name=create_perf_scenario.name,
                              description=create_perf_scenario.description,
                              args_schema=create_perf_scenario.args_schema, coroutine=accept)
    wrapped = _wrapped(original, middleware)
    result = await wrapped.ainvoke({
        "project_identifier": "PR-1", "name": "离线参数契约验证", "category": "llm",
        "description": "仅验证参数，不保存或运行",
        "scenario_config": {
            "model": "Deepseek-V4.1-Flash", "base_url": "http://model.invalid/v1",
            "api_key": "offline-only", "concurrency": 1, "duration_seconds": 60,
        },
    })
    assert result == "accepted-without-model-or-DB"
    delegated.assert_awaited_once()
    assert delegated.await_args.args[0]["category"] == "llm"


def test_missing_context_is_not_a_demo_project_write():
    from deeptutor.testlab_backend.agents.perf.domain_registry import DomainInputError
    gate = DomainExecutionMiddleware("llm")
    with pytest.raises(DomainInputError, match="未绑定当前项目"):
        gate.check_values({"project_identifier": "", "category": "llm"}, "create_perf_scenario")


@pytest.mark.asyncio
async def test_runtime_binding_rejects_explicit_other_project(monkeypatch):
    from langchain_core.tools import StructuredTool
    from deeptutor.testlab_backend.agents.perf.tools.scenario_tools import create_perf_scenario
    middleware = DomainExecutionMiddleware("llm")
    async def never_called(**_values):
        raise AssertionError("跨项目上下文不得进入原业务工具或创建记录")
    original = StructuredTool(name=create_perf_scenario.name,
                              description=create_perf_scenario.description,
                              args_schema=create_perf_scenario.args_schema, coroutine=never_called)
    with pytest.raises(DomainInputError, match="拒绝跨项目操作"):
        await _wrapped(original, middleware).ainvoke({
            "project_identifier": "PR-0001", "category": "llm", "name": "must-not-create",
        }, config={"configurable": {"project_identifier": "PR-1"}})


def test_matching_and_blank_categories_work_while_cross_domain_is_rejected():
    for domain, category in (("llm", "llm"), ("business", "business")):
        gate = DomainExecutionMiddleware(domain)
        assert gate.check_values({"project_identifier": "PR-1"}, "create_perf_scenario")["category"] == category
        assert gate.check_values({"project_identifier": "PR-1", "category": category},
                                 "query_perf_scenarios")["category"] == category
        with pytest.raises(DomainInputError, match="禁止跨域"):
            gate.check_values({"project_identifier": "PR-1", "category": "agent" if category == "llm" else "llm"},
                              "create_perf_scenario")
