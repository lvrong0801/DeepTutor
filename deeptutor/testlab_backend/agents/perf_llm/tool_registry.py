"""LLM-only MCP registry; graph-scoped schema and dataset module are not shared."""
from deeptutor.testlab_backend.agents.perf.domain_registry import get_domain_tools


def get_local_tools():
    return get_domain_tools("llm")
