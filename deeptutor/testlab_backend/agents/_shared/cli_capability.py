"""Dependency-light CLI capability declaration.

Actual account/project authorization is resolved by ``dsh_cli_assets`` only
when a run enables CLI tools. Merely loading DSH assets does not grant access.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from typing import Any


@dataclass(frozen=True, slots=True)
class CliToolAuthorization:
    """An account explicitly resolved by the trusted parent, never a fallback."""
    owner_id: str
    username: str
    is_admin: bool

    def current_user(self):
        from deeptutor.multi_user.models import CurrentUser
        from deeptutor.multi_user.paths import scope_for_user
        return CurrentUser(
            id=self.owner_id, username=self.username,
            role="admin" if self.is_admin else "user",
            scope=scope_for_user(self.owner_id, is_admin=self.is_admin),
        )


@dataclass(frozen=True, slots=True)
class AgentCapabilityView:
    """Original skills/MCP remain in DshAgentAssets; no grants are added here."""
    agent_slug: str
    selected_cli_apps: frozenset[str] = frozenset()
    cli_app_ids: tuple[str, ...] = ()
    cli_authorization: CliToolAuthorization | None = None
    cli_grants: frozenset[str] | None = field(default=None, repr=False)
    cli_exec_allowed: bool | None = field(default=None, repr=False)
    cli_tool_definitions: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    def fingerprint(self) -> str:
        payload = {
            "agent_slug": self.agent_slug,
            "selected_cli_apps": sorted(self.selected_cli_apps),
            "cli_app_ids": self.cli_app_ids,
            "owner_id": self.cli_authorization.owner_id if self.cli_authorization else "",
            "grants": sorted(self.cli_grants) if self.cli_grants is not None else None,
            "exec_allowed": self.cli_exec_allowed,
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
