"""Two default-deny performance domains, sharing only their measured executors.

The old perf_agent keeps its mixed registry. These adapters are per-agent MCP
middleware: category, dataset module and row ownership are checked before the
legacy business function can mutate anything or issue load. They never select
concurrency tiers, alter measurement windows, or drive a remote queue.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from langchain_core.tools import BaseTool
from langchain_core.tools import StructuredTool
from sqlalchemy import select

from deeptutor.testlab_backend.agents.base.dataset_tools import (
    make_dataset_tools, public_dataset_content,
)
from deeptutor.testlab_backend.agents.base.infra_tools import get_infra_tools
from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.models.dataset import Dataset
from deeptutor.testlab_backend.models.perf_test import PerfRun, PerfScenario
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.services.perf_domains import run_domains


@dataclass(frozen=True)
class PerfDomainSpec:
    category: str
    dataset_module: str
    config_keys: frozenset[str]
    threshold_keys: frozenset[str]
    purpose: str


_COMMON_KEYS = frozenset({
    "concurrency", "duration_seconds", "total_requests", "ramp_seconds",
    "timeout_seconds", "dataset_id", "dataset_field", "cooldown_seconds",
    "gpu_telemetry_target", "abort_on_threshold_breach",
})
DOMAINS = {
    "llm": PerfDomainSpec(
        "llm", "perf_llm",
        _COMMON_KEYS | {
            "base_url", "model", "api_key", "prompt", "max_tokens",
            "tokenizer_path", "min_prompt_length", "max_prompt_length",
            "llm_env_profile_id", "pricing",
        },
        frozenset({"p95_ms_max", "error_rate_max", "rps_min", "ttft_ms_max", "tokens_per_sec_min"}),
        "算力服务器上的大模型推理负载、有效吞吐、延迟与资源证据",
    ),
    "business": PerfDomainSpec(
        "business", "perf_business",
        _COMMON_KEYS | {"method", "url", "headers", "body"},
        frozenset({"p95_ms_max", "error_rate_max", "rps_min"}),
        "传统互联网业务负载、调用链、数据库、缓存与主机证据关联定位",
    ),
}


def _failure(reason: str) -> str:
    import json
    return json.dumps({"success": False, "error": reason}, ensure_ascii=False)


class DomainInputError(ValueError):
    pass


class DomainExecutionMiddleware:
    """A pre-call ownership gate; one instance belongs to exactly one agent MCP."""

    def __init__(self, domain: str):
        self.spec = DOMAINS[domain]

    def check_values(self, values: dict[str, Any], tool_name: str) -> dict[str, Any]:
        category = self.spec.category
        allowed = {
            "project_identifier", "search", "limit", "name", "description", "category",
            "scenario_config", "thresholds", "row_count", "limit", "run_identifier",
            "identifier", "scenario_identifier", "base_run_identifier", "worker_name",
            "compare_run_identifier", "identifiers", "target_name", "target_name",
            "kind", "host", "port", "test_after_update", "sql", "write", "command",
            "dataset_name", "rows_json", "overwrite", "prompts",
        }
        unknown = set(values) - allowed
        if unknown:
            raise DomainInputError(f"性能域工具不接受未知参数: {sorted(unknown)}")
        if (not str(values.get("project_identifier") or "").strip()
                and tool_name in {"create_perf_scenario", "update_perf_scenario", "delete_perf_scenarios",
                                  "create_perf_dataset", "save_dataset", "run_perf_scenario", "cancel_perf_run"}):
            raise DomainInputError("未绑定当前项目上下文，禁止写入任何演示或默认项目")
        supplied_category = values.get("category")
        if supplied_category is not None and str(supplied_category).strip().lower() != category:
            raise DomainInputError(f"性能类别由当前 Agent 固定为 {category}，禁止跨域指定其他类别")
        # 原工具 schema 允许 query 缺省、create 必填；同域显式值也保持合法。
        if values.keys() & {"langgraph_url", "graph_id", "message", "sweep_analysis"}:
            raise DomainInputError(f"{tool_name} 不属于本性能域的能力")
        if tool_name == "query_perf_scenarios":
            values["category"] = category
        elif tool_name == "create_perf_scenario":
            values["category"] = category
        elif tool_name == "create_perf_dataset":
            values["dataset_module"] = self.spec.dataset_module
        elif tool_name == "delete_perf_scenarios":
            identifiers = str(values.get("identifiers") or "")
            if not identifiers.strip():
                raise DomainInputError("删除前必须传入已核验的场景编号")
        config = values.get("scenario_config")
        if config is not None:
            if not isinstance(config, dict):
                raise DomainInputError("scenario_config 必须是对象")
            if config.get("engine") == "capacity_framework":
                if category != "llm" or config.get("scenario_type") != "llm_capacity":
                    raise DomainInputError("capacity_framework 只允许大模型性能域的 llm_capacity 场景")
                from deeptutor.testlab_backend.services import perf_capacity
                try:
                    perf_capacity.normalize(config)
                except ValueError as exc:
                    raise DomainInputError(f"原产能框架配置不合法: {exc}") from exc
                if values.get("thresholds"):
                    raise DomainInputError("原产能框架使用内置固定 SLO，不接受 EvalScope 阈值覆盖")
            else:
                extra = set(config) - self.spec.config_keys
                if extra:
                    raise DomainInputError(f"不适用于{category}域的执行参数: {sorted(extra)}")
        thresholds = values.get("thresholds") or {}
        extra = set(thresholds) - self.spec.threshold_keys
        if extra:
            raise DomainInputError(f"不适用于{category}域的阈值: {sorted(extra)}")
        if tool_name == "run_sql_query":
            statement = str(values.get("sql") or "").strip()
            if (values.get("write") or not re.match(r"(?is)^(?:SELECT|EXPLAIN|SHOW|WITH)\b", statement)
                    or re.search(r";\s*\S", statement) or re.search(r"\bANALYZE\b", statement, re.I)):
                raise DomainInputError("性能域 SQL 只允许单条只读 SELECT / EXPLAIN / SHOW / WITH")
        if tool_name == "run_ssh_command":
            command = str(values.get("command") or "").strip()
            safe = re.match(
                r"(?i)^(?:hostname|date|uptime|whoami|ps|top|free|vmstat|df|du|iostat|mpstat|ss|netstat|ip|nvidia-smi|lscpu|lsblk|cat|tail|head|ls|docker\s+(?:ps|stats|images|inspect|logs)|journalctl)(?:\s+[^;&|<>`$\r\n]*)?$",
                command,
            )
            if not safe:
                raise DomainInputError("SSH 只允许预先核验的只读系统/日志/容器查看命令，禁止组合或写入命令")
        return values

    async def check_ownership(self, values: dict[str, Any], tool_name: str) -> None:
        identifiers: list[tuple[str, str]] = []
        for field, kind in (("identifier", "scenario"), ("scenario_identifier", "scenario"),
                            ("run_identifier", "run"), ("base_run_identifier", "run"),
                            ("compare_run_identifier", "run")):
            if values.get(field):
                identifiers.append((kind, str(values[field])))
        if tool_name == "delete_perf_scenarios":
            import re
            identifiers.extend(("scenario", item) for item in re.split(r"[,\s]+", str(values["identifiers"])) if item)
        dataset_id = (values.get("scenario_config") or {}).get("dataset_id")
        from langchain_core.tools import ToolException
        async with async_session_factory() as db:
            project = (await db.execute(select(Project).where(
                Project.identifier == str(values["project_identifier"])
            ))).scalar_one_or_none()
            if project is None:
                raise ToolException(f"项目 {values['project_identifier']} 不存在")
            for kind, identifier in identifiers:
                model = PerfScenario if kind == "scenario" else PerfRun
                obj = (await db.execute(select(model).where(
                    model.project_id == project.id,
                    model.identifier == identifier.strip().upper(),
                ))).scalar_one_or_none()
                if obj is None:
                    raise ToolException(f"{kind} {identifier} 不存在")
                domains = [obj.category] if kind == "scenario" else run_domains(obj)
                if self.spec.category not in domains:
                    raise ToolException(f"{kind} {identifier} 不属于{self.spec.category}域，拒绝跨域读取或操作")
            if dataset_id:
                dataset = await db.get(Dataset, str(dataset_id))
                if (not dataset or str(dataset.project_id) != str(project.id)
                        or dataset.module not in {self.spec.dataset_module, "perf"}):
                    raise ToolException("数据集不属于当前性能域，拒绝跨域使用")

    async def __call__(self, delegate: BaseTool, values: dict[str, Any]) -> Any:
        from langchain_core.tools import ToolException
        from langchain_core.runnables import ensure_config
        runtime = ensure_config().get("configurable") or {}
        current_project = str(runtime.get("project_identifier") or "").strip()
        requested_project = str(values.get("project_identifier") or "").strip()
        if current_project and requested_project and current_project != requested_project:
            raise DomainInputError(f"工具请求的项目 {requested_project} 与当前运行绑定项目 {current_project} 不一致，拒绝跨项目操作")
        checked = self.check_values(dict(values), delegate.name)
        await self.check_ownership(checked, delegate.name)
        return await delegate.ainvoke(checked)


def _wrapped(original: BaseTool, middleware: DomainExecutionMiddleware) -> BaseTool:
    """Retain real descriptor/name while replacing invocation with pre-call guard."""
    return StructuredTool(name=original.name, description=f"仅限{middleware.spec.category}性能域。{original.description}",
                          args_schema=original.args_schema,
                          coroutine=lambda **values: middleware(original, values))


def _dataset_readers(domain: str) -> list[BaseTool]:
    """Fresh DB tool family: legacy perf is read-only, never copied to both new trees."""
    from langchain_core.tools import tool
    spec = DOMAINS[domain]
    modules = {spec.dataset_module, "perf"}

    @tool
    async def list_datasets(project_identifier: str) -> str:
        """列出当前性能域数据集；历史 perf 仅作为兼容来源，不改变其类别。"""
        import json
        async with async_session_factory() as db:
            project = (await db.execute(select(Project).where(Project.identifier == project_identifier))).scalar_one_or_none()
            if project is None:
                return _failure(f"项目 {project_identifier} 不存在")
            rows = (await db.execute(select(Dataset).where(
                Dataset.project_id == project.id, Dataset.module.in_(sorted(modules)),
            ).order_by(Dataset.created_at))).scalars().all()
            return json.dumps({"success": True, "module": spec.dataset_module, "total": len(rows), "items": [{
                "id": str(row.id), "name": row.name, "module": row.module, "kind": row.kind,
                "row_count": row.row_count, "content_chars": len(row.content or ""),
                "description": row.description, "legacy_compatible": row.module == "perf",
            } for row in rows]}, ensure_ascii=False)

    @tool
    async def read_dataset(project_identifier: str, dataset_name: str) -> str:
        """读取当前域数据集，结构化凭据只显示别名，不读取或返回真实密钥。"""
        import json
        async with async_session_factory() as db:
            project = (await db.execute(select(Project).where(Project.identifier == project_identifier))).scalar_one_or_none()
            if project is None:
                return _failure(f"项目 {project_identifier} 不存在")
            row = (await db.execute(select(Dataset).where(
                Dataset.project_id == project.id, Dataset.name == dataset_name.strip(),
                Dataset.module.in_(sorted(modules)),
            ).order_by((Dataset.module == spec.dataset_module).desc(), Dataset.created_at.desc()))).scalars().first()
            if row is None:
                return _failure("数据集不属于当前性能域，先用 list_datasets 核实名称")
            content, masked = public_dataset_content(row.content or "", row.kind or "table")
            limit = 50_000
            return json.dumps({"success": True, "name": row.name, "module": row.module,
                               "kind": row.kind, "row_count": row.row_count,
                               "content": content[:limit], "truncated": len(content) > limit,
                               "credentials_masked": masked or None}, ensure_ascii=False)
    return [list_datasets, read_dataset]


def get_domain_tools(domain: str) -> list[BaseTool]:
    """Create an independent default-deny registry. No tool from the other graph is borrowed."""
    if domain not in DOMAINS:
        raise ValueError(f"未知性能域: {domain}")
    middleware = DomainExecutionMiddleware(domain)
    from deeptutor.testlab_backend.agents.perf.tools.scenario_tools import (
        query_perf_scenarios, get_perf_scenario_detail, create_perf_scenario,
        update_perf_scenario, delete_perf_scenarios, create_perf_dataset,
        run_perf_scenario, get_perf_run_detail, cancel_perf_run,
        get_perf_run_trend, compare_perf_runs, suggest_perf_thresholds,
    )
    originals = [query_perf_scenarios, get_perf_scenario_detail, create_perf_scenario,
                 update_perf_scenario, delete_perf_scenarios, run_perf_scenario,
                 get_perf_run_detail, cancel_perf_run, get_perf_run_trend,
                 compare_perf_runs, suggest_perf_thresholds, *get_infra_tools()]
    originals = [original for original in originals if original.name != "update_infra_target_connection"]
    if domain == "llm":
        originals.append(create_perf_dataset)
    else:
        from deeptutor.testlab_backend.agents.base.dataset_tools import make_dataset_tools
        save = next(t for t in make_dataset_tools(DOMAINS[domain].dataset_module, include_write=True)
                    if t.name == "save_dataset")
        originals.append(save)
    return [_wrapped(original, middleware) for original in [*originals, *_dataset_readers(domain)]]
