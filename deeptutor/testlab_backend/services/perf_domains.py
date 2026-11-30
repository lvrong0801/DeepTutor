"""Domain mappings for new performance workspaces and historical compatibility."""
from __future__ import annotations

from pathlib import Path
from typing import Any

DOMAIN_ROOT_NAMES = {"llm": "perftest_llm", "business": "perftest_business"}


def workspace_domain(script_path: str | None) -> str | None:
    first = (script_path or "").replace("\\", "/").split("/", 1)[0]
    return first if first in DOMAIN_ROOT_NAMES else None


def workspace_root_for_domain(domain: str | None = None) -> Path:
    from deeptutor.testlab_backend.services.perf_script import workspace_root

    root_name = DOMAIN_ROOT_NAMES.get(domain or "")
    return workspace_root().with_name(root_name) if root_name else workspace_root()


def workspace_root_for_script(script_path: str | None) -> Path:
    return workspace_root_for_domain(workspace_domain(script_path))


def run_domains(row: Any) -> list[str]:
    """Include mixed historical runs in every matching domain report.

    The full group is assembled before this predicate is applied, so a child
    from another category is not silently removed from the same execution.
    """
    category = getattr(row, "category", "")
    if category in {"llm", "business"}:
        return [category]
    config = getattr(row, "config", None) or {}
    if category in {"agent"}:
        return []
    children = (config.get("selected_scenarios") or config.get("scenarios")
                or (getattr(row, "metrics", None) or {}).get("scenarios") or [])
    categories = {item.get("category") for item in children if isinstance(item, dict)}
    return sorted(categories.intersection(DOMAIN_ROOT_NAMES))
