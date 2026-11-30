"""Isolation contracts of the two independently assembled performance MCP views."""
from types import SimpleNamespace

import pytest
from langchain_core.tools import StructuredTool, ToolException

from deeptutor.testlab_backend.agents.perf.domain_registry import (
    DomainExecutionMiddleware, DomainInputError, _wrapped, get_domain_tools,
)
from deeptutor.testlab_backend.agents.perf.tools.scenario_tools import run_perf_scenario


def test_real_tool_families_are_independent_and_do_not_authorize_connection_edits():
    llm = {tool.name: tool for tool in get_domain_tools("llm")}
    business = {tool.name: tool for tool in get_domain_tools("business")}
    assert "create_perf_dataset" in llm
    assert "save_dataset" in business and "create_perf_dataset" not in business
    assert "update_infra_target_connection" not in llm
    assert "update_infra_target_connection" not in business
    assert llm["run_perf_scenario"] is not run_perf_scenario
    assert business["run_perf_scenario"] is not llm["run_perf_scenario"]
    assert llm["create_perf_scenario"].description != business["create_perf_scenario"].description


@pytest.mark.asyncio
@pytest.mark.parametrize("domain", ["llm", "business"])
async def test_new_schema_rejects_other_domains_before_execution(domain, monkeypatch):
    middleware = DomainExecutionMiddleware(domain)
    checked = middleware.check_values({
        "project_identifier": "PR-1", "base_run_identifier": "PFR-2",
        "compare_run_identifier": "PFR-3",
    }, "compare_perf_runs")
    assert checked["project_identifier"] == "PR-1"

    with pytest.raises(DomainInputError, match="不适用于"):
        middleware.check_values({
            "project_identifier": "PR-1", "scenario_config": {
            **({"method": "POST"} if domain == "llm" else {"max_tokens": 12}),
            },
        }, "create_perf_scenario")
    with pytest.raises(DomainInputError, match="graph_id|不属于"):
        middleware.check_values({
            "project_identifier": "PR-1", "scenario_identifier": "PS-1", "graph_id": "api_agent",
        }, "get_perf_scenario_detail")


@pytest.mark.asyncio
async def test_query_external_dataset_is_rejected_before_original_tool(monkeypatch):
    called = []
    async def original(project_identifier: str, identifier: str) -> str:
        called.append((project_identifier, identifier))
        return "{}"
    protected_run = StructuredTool.from_function(coroutine=original, name="run_perf_scenario", description="test original")
    monkeypatch.setattr(DomainExecutionMiddleware, "check_ownership", lambda *args: (_ for _ in ()).throw(ToolException("wrong-domain dataset")))
    wrapper = _wrapped(protected_run, DomainExecutionMiddleware("llm"))
    with pytest.raises(ToolException, match="wrong-domain"):
        await wrapper.ainvoke({"project_identifier": "PR-1", "identifier": "PS-3"})
    assert called == []


@pytest.mark.asyncio
async def test_run_membership_is_checked_with_project_and_domain(monkeypatch):
    middleware = DomainExecutionMiddleware("business")
    project = SimpleNamespace(id="project-id")
    class Result:
        def __init__(self, value): self.value = value
        def scalar_one_or_none(self): return self.value
    class Database:
        def __init__(self): self.index = 0
        async def execute(self, _query):
            self.index += 1
            return Result(project if self.index == 1 else SimpleNamespace(category="llm"))
    from contextlib import asynccontextmanager
    @asynccontextmanager
    async def factory():
        yield Database()
    monkeypatch.setattr("deeptutor.testlab_backend.agents.perf.domain_registry.async_session_factory", factory)
    with pytest.raises(ToolException, match="拒绝跨域"):
        await middleware.check_ownership({
            "project_identifier": "PR-1", "identifier": "PS-4",
        }, "run_perf_scenario")


@pytest.mark.asyncio
async def test_runner_and_http_dataset_scope_match_the_selected_domain():
    from uuid import uuid4
    from fastapi import HTTPException
    from deeptutor.testlab_backend.services import perf_runner
    from deeptutor.testlab_backend.api.v2 import perf_tests

    project_id = uuid4()
    dataset_id = uuid4()
    row = SimpleNamespace(project_id=project_id, module="perf_business")
    class Database:
        async def get(self, *_args): return row
    with pytest.raises(perf_runner.PerfConfigError, match="不是当前llm"):
        await perf_runner._load_dataset_rows(Database(), project_id, {"dataset_id": str(dataset_id)}, "llm")
    accepted = await perf_runner._load_dataset_rows(Database(), project_id, {"dataset_id": str(dataset_id)}, "business")
    assert accepted is row
    with pytest.raises(HTTPException):
        await perf_tests._validate_dataset_ref(Database(), SimpleNamespace(id=project_id), {"dataset_id": str(dataset_id)}, "llm")


@pytest.mark.asyncio
async def test_readonly_input_and_workflow_isolation(monkeypatch):
    middleware = DomainExecutionMiddleware("business")
    middleware.check_values({
        "project_identifier": "PR-1", "target_name": "mysql-prod",
        "sql": "EXPLAIN SELECT * FROM orders", "write": False,
    }, "run_sql_query")
    middleware.check_values({
        "project_identifier": "PR-1", "target_name": "api-worker", "command": "docker logs api-worker --since 1h",
    }, "run_ssh_command")
    for sql in ("DELETE FROM orders", "SELECT 1; DROP TABLE orders", "EXPLAIN ANALYZE DELETE FROM orders"):
        with pytest.raises(DomainInputError):
            middleware.check_values({
                "project_identifier": "PR-1", "target_name": "mysql-prod", "sql": sql,
            }, "run_sql_query")
    with pytest.raises(DomainInputError):
        middleware.check_values({
            "project_identifier": "PR-1", "target_name": "api-worker", "command": "rm -rf /var/lib/example",
        }, "run_ssh_command")
