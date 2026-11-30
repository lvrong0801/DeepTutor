"""Re-authorize and dispatch the original CLI-app tool inside a dsh bridge."""
from __future__ import annotations

import json
from typing import Any

from deeptutor.multi_user.grants import GrantStorageError
from deeptutor.services.cli_apps.agent_assignments import assigned_app_ids
from deeptutor.services.cli_apps.models import TOOL_PREFIX
from deeptutor.services.cli_apps.provider import build_app_tools
from deeptutor.testlab_backend.agents._shared.dsh_cli_assets import (
    CliToolAuthorization,
    bind_current_account,
    child_workdir,
)


async def invoke_authorized_cli(
    name: str,
    args: Any,
    timeout_s: Any,
    *,
    agent_slug: str,
    app_id: str,
    account: CliToolAuthorization,
    grant_snapshot: frozenset[str] | None,
    exec_snapshot: bool | None,
) -> dict[str, Any]:
    """The call-time guard cannot rely on the start-of-run tool listing."""
    if name != f"{TOOL_PREFIX}{app_id}" or not agent_slug:
        return {"success": False, "error": "CLI 工具与本次平台绑定不一致"}
    try:
        # Re-read the identity record, including its role. An environment value
        # can select the account associated with this bridge, never promote it.
        with bind_current_account(account) as owner:
            from deeptutor.multi_user.tool_access import allowed_cli_apps, exec_override
            from deeptutor.testlab_backend.agents._shared.dsh_cli_assets import (
                current_authorized_apps,
            )

            current_grants = allowed_cli_apps()
            current_exec = exec_override()
            if grant_snapshot is not None:
                if current_grants is None:
                    current_grants = set(grant_snapshot)
                else:
                    current_grants &= set(grant_snapshot)
            if exec_snapshot is False:
                current_exec = False
            access = current_authorized_apps(
                owner,
                granted=current_grants,
                exec_allowed=current_exec,
                selected=assigned_app_ids(agent_slug) & {app_id},
            )
            tools = {tool.get_definition().name: tool for tool in build_app_tools(access.apps)}
            tool = tools.get(name)
            if tool is None:
                return {
                    "success": False,
                    "error": "该 CLI 应用当前未分配给此 agent，或账户未授权、已停用、无执行权限",
                }
            with child_workdir() as (workdir, mounts):
                result = await tool.execute(
                    args=args,
                    timeout_s=timeout_s,
                    _sandbox_user_id=owner.owner_id,
                    _sandbox_workdir=workdir,
                    _sandbox_mounts=mounts,
                    _sandbox_env={},
                    _workspace_id="",
                    _workspace_root=workdir,
                )
    except (OSError, ValueError, RuntimeError, KeyError, TypeError,
            json.JSONDecodeError, GrantStorageError) as exc:
        return {"success": False, "error": f"{type(exc).__name__}: {exc}"}
    return {
        "success": result.success,
        "content": result.content,
        "metadata": result.metadata,
        "sources": result.sources,
    }


__all__ = ["invoke_authorized_cli"]
