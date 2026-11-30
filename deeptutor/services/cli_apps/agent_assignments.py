"""Administrator's routing of installed CLI apps to testlab agents.

This is routing, not a second app catalog or a user grant. The deployment's
install state and the account's ``grant.cli_apps`` and preferences remain in
:mod:`deeptutor.services.cli_apps.state`. An unassigned app is not injected into
a testlab agent; even an assigned one still has to pass :func:`authorized_apps`
when the run starts and again when the tool is invoked.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Iterable

from deeptutor.multi_user.paths import SYSTEM_ROOT
from deeptutor.services.cli_apps.models import APP_ID_RE
from deeptutor.testlab_backend.services.skill_registry import AGENT_SKILL_TARGETS

# ``web_cli_agent`` is deliberately just another test module here. The shared
# CLI-apps feature is not its alias and does not inherit its shell tools.
AGENT_IDS = frozenset(AGENT_SKILL_TARGETS)
_FILENAME = "testlab-cli-agent-assignments.json"


def assignments_path() -> Path:
    return SYSTEM_ROOT / _FILENAME


def agent_labels() -> dict[str, str]:
    return {
        agent: str(info["label"])
        for agent, info in AGENT_SKILL_TARGETS.items()
    }


def assigned_app_ids(agent: str) -> set[str]:
    """Only an explicit assignment includes an installed app in an agent."""
    if agent not in AGENT_IDS:
        return set()
    path = assignments_path()
    if not path.exists():
        return set()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        # Never widen access because routing configuration is unreadable.
        return set()
    rows = payload.get("agents") if isinstance(payload, dict) else None
    values = rows.get(agent) if isinstance(rows, dict) else None
    if not isinstance(values, list):
        return set()
    return {
        str(value) for value in values
        if isinstance(value, str) and APP_ID_RE.fullmatch(value)
    }


def load_assignments() -> dict[str, set[str]]:
    """Read only the named file, never one supplied by a child or by a tool."""
    path = assignments_path()
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    rows = payload.get("agents") if isinstance(payload, dict) else None
    if not isinstance(rows, dict):
        return {}
    return {
        str(agent): {
            str(value) for value in values
            if isinstance(value, str) and APP_ID_RE.fullmatch(value)
        }
        for agent, values in rows.items()
        if isinstance(values, list)
    }



def app_agent_ids(app_id: str) -> set[str]:
    return {
        agent for agent, apps in load_assignments().items()
        if agent in AGENT_IDS and app_id in apps
    }


def set_app_agent_ids(app_id: str, agents: Iterable[str]) -> set[str]:
    if APP_ID_RE.fullmatch(app_id) is None:
        raise ValueError(f"Invalid CLI app id: {app_id!r}")
    selected = set(agents)
    unknown = sorted(selected - AGENT_IDS)
    if unknown:
        raise ValueError(f"Unknown testlab agents: {', '.join(unknown)}")

    rows = load_assignments()
    for agent in AGENT_IDS:
        current = rows.get(agent, set())
        current.discard(app_id)
        rows[agent] = current
    for agent in selected:
        rows[agent].add(app_id)

    path = assignments_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(
                {
                    "version": 1,
                    "agents": {
                        agent: sorted(rows[agent]) for agent in sorted(rows) if rows[agent]
                    },
                },
                handle,
                ensure_ascii=False,
                indent=2,
            )
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return selected


__all__ = [
    "AGENT_IDS",
    "agent_labels",
    "app_agent_ids",
    "assigned_app_ids",
    "assignments_path",
    "set_app_agent_ids",
]
