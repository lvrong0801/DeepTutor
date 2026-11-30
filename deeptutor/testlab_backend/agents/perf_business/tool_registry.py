"""Business-only MCP registry; workload and bottleneck-evidence scopes are isolated."""
from deeptutor.testlab_backend.agents.perf.domain_registry import get_domain_tools


def get_local_tools():
    return get_domain_tools("business")
