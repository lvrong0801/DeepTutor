"""Trusted, per-run projection of installed CLI apps for a testlab agent.

A testlab UUID is not a base-platform account id. The parent resolves that
identity through the stored user record. The child receives only non-secret,
parent-derived account/grant values and re-checks the current stores before
calling the original ``CliAppTool``. Model arguments cannot supply any of the
identity, grant, mount or working-directory fields.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field, replace
import hashlib
import json
from pathlib import Path
from typing import Any, Iterator

from sqlalchemy import select

from deeptutor.multi_user.context import reset_current_user, set_current_user
from deeptutor.multi_user.identity import get_user
from deeptutor.multi_user.models import CurrentUser
from deeptutor.multi_user.paths import local_admin_user, scope_for_user
from deeptutor.services.cli_apps.agent_assignments import assigned_app_ids
from deeptutor.services.cli_apps.provider import authorized_apps
from deeptutor.services.sandbox.spec import Mount

_ENV_OWNER = "TESTLAB_CLI_OWNER"
_ENV_GRANTED = "TESTLAB_CLI_GRANTED"
_ENV_EXEC = "TESTLAB_CLI_EXEC"
_ENV_WORKDIR = "TESTLAB_CLI_WORKDIR"
_ENV_MOUNTS = "TESTLAB_CLI_MOUNTS"
_ENV_APPS = "TESTLAB_CLI_APPS"
_ENV_VIEW = "TESTLAB_CLI_VIEW"


from deeptutor.testlab_backend.agents._shared.cli_capability import (
    CliToolAuthorization, AgentCapabilityView,
)


@contextmanager
def bound_account(authorization: CliToolAuthorization) -> Iterator[None]:
    """Never use ``get_current_user``'s local-admin fallback for this child."""
    token = set_current_user(authorization.current_user())
    try:
        yield
    finally:
        reset_current_user(token)


def account_from_payload(value: Any = None) -> CliToolAuthorization:
    """Decode the server-created environment snapshot, with fail-closed admin."""
    import os

    payload = value if value is not None else json.loads(os.environ[_ENV_OWNER])
    if not isinstance(payload, dict):
        raise ValueError("Invalid CLI account binding")
    owner_id = str(payload.get("owner_id") or "").strip()
    username = str(payload.get("username") or "").strip()
    is_admin = payload.get("is_admin")
    if not owner_id or not username or not isinstance(is_admin, bool):
        raise ValueError("Incomplete CLI account binding")
    return CliToolAuthorization(owner_id, username, is_admin)


def current_authorized_apps(
    authorization: CliToolAuthorization,
    *,
    granted: set[str] | None,
    exec_allowed: bool | None,
    selected: set[str],
):
    """Local-admin is valid only in the strict single-user compatibility mode."""
    if authorization.owner_id == local_admin_user().id:
        from deeptutor.multi_user.identity import load_users
        from deeptutor.testlab_backend.config.settings import settings

        if not settings.auth_disabled or load_users() or not authorization.is_admin:
            raise ValueError("本机管理员兼容模式已失效，拒绝 CLI 执行")
    access = authorized_apps(
        owner_id=authorization.owner_id,
        granted=granted,
        exec_allowed=exec_allowed,
    )
    # Assignment must narrow the authorized catalog, never broaden it. The
    # underlying provider owns execution grants and user disable preferences.
    return replace(access, apps=tuple(app for app in access.apps if app.id in selected))


def _current_access():
    from deeptutor.multi_user.tool_access import allowed_cli_apps, exec_override

    return allowed_cli_apps(), exec_override()


async def resolve_capability_view(
    agent_slug: str,
    context: dict[str, str],
    *,
    owner_resolver: Any = None,
) -> AgentCapabilityView:
    """The first filter: agent assignment ∩ account grant ∩ user preference."""
    selected = frozenset(assigned_app_ids(agent_slug))
    if not selected:
        return AgentCapabilityView(agent_slug=agent_slug)
    resolver = owner_resolver or _resolve_platform_account
    authorization = await resolver(context.get("user_id", ""))
    if authorization is None:
        return AgentCapabilityView(agent_slug=agent_slug, selected_cli_apps=selected)
    from deeptutor.services.cli_apps.provider import build_app_tools

    with bound_account(authorization):
        granted, exec_allowed = _current_access()
        apps = current_authorized_apps(
            authorization,
            granted=granted,
            exec_allowed=exec_allowed,
            selected=set(selected),
        ).apps
    # Keep the original tool catalog gate: an unlisted installed package must
    # not become a nameless MCP tool just because it was assigned.
    definitions = {tool.get_definition().name.removeprefix("cli_"): tool.get_definition()
                   for tool in build_app_tools(apps)}
    app_ids = tuple(sorted(definitions))
    return AgentCapabilityView(
        agent_slug=agent_slug,
        selected_cli_apps=selected,
        cli_app_ids=app_ids,
        cli_authorization=authorization if app_ids else None,
        cli_grants=frozenset(granted) if granted is not None else None,
        cli_exec_allowed=exec_allowed,
        cli_tool_definitions=definitions,
    )


async def _resolve_platform_account(testlab_user_id: str) -> CliToolAuthorization | None:
    """Resolve testlab UUID → stored username → base identity, without SQL writes."""
    from deeptutor.testlab_backend.config.database import async_session_factory
    from deeptutor.testlab_backend.config.settings import settings
    from deeptutor.testlab_backend.models.user import User

    if not testlab_user_id:
        if not settings.auth_disabled:
            return None
        testlab_user_id = settings.default_user_id
    async with async_session_factory() as session:
        user = (await session.execute(
            select(User).where(User.id == testlab_user_id)
        )).scalar_one_or_none()
    username = str(user.username) if user is not None and user.is_active else ""
    if not username:
        return None
    record = _active_account(username, get_user(username))
    if record is not None:
        return record
    from deeptutor.multi_user.identity import load_users

    admin = local_admin_user()
    if (
        settings.auth_disabled
        and username == admin.username
        and testlab_user_id == settings.default_user_id
        and not load_users()
    ):
        # Explicit single-user mode only; never for an arbitrary or unknown UUID.
        return CliToolAuthorization(admin.id, admin.username, True)
    return None


def _active_account(username: str, record: Any = None) -> CliToolAuthorization | None:
    """The child repeats the parent's identity check; no is_admin env override."""
    from deeptutor.multi_user.identity import get_user as lookup

    stored = lookup(username) if record is None else record
    if not isinstance(stored, dict) or stored.get("disabled"):
        return None
    owner_id = str(stored.get("id") or "").strip()
    role = stored.get("role")
    if not owner_id or role not in ("admin", "teacher", "student", "user"):
        return None
    # Reject malformed role data rather than turning it into an unrestricted acct.
    return CliToolAuthorization(owner_id, username, role == "admin")


def environment_for_view(
    view: AgentCapabilityView, *, workdir: Path, app_id: str,
) -> dict[str, str]:
    """Project exactly one approved application into one stdio child."""
    account = view.cli_authorization
    if account is None or app_id not in view.cli_app_ids:
        return {}
    from uuid import uuid4

    namespace = uuid4().hex  # Concurrency-safe, unique even within one agent thread.
    workdir = (workdir / namespace).resolve()
    workdir.mkdir(parents=True, exist_ok=False)
    mounts = [Mount(str(workdir), str(workdir), read_only=False)]
    return {
        _ENV_OWNER: json.dumps({
            "owner_id": account.owner_id,
            "username": account.username,
            "is_admin": account.is_admin,
        }),
        _ENV_GRANTED: json.dumps(
            sorted(view.cli_grants) if view.cli_grants is not None else None
        ),
        _ENV_EXEC: json.dumps(view.cli_exec_allowed),
        _ENV_APPS: json.dumps([app_id]),
        _ENV_VIEW: view.fingerprint(),
        _ENV_WORKDIR: str(workdir),
        _ENV_MOUNTS: json.dumps([{
            "host_path": m.host_path, "sandbox_path": m.sandbox_path, "read_only": m.read_only,
        } for m in mounts]),
    }


def read_child_access() -> tuple[frozenset[str], CliToolAuthorization, frozenset[str] | None, bool | None]:
    """Decode the platform adapter's trusted stdio configuration."""
    import os

    account = account_from_payload()
    raw_grants = json.loads(os.environ.get(_ENV_GRANTED, "null"))
    if raw_grants is not None and (
        not isinstance(raw_grants, list)
        or any(not isinstance(item, str) for item in raw_grants)
    ):
        raise ValueError("Invalid CLI grant snapshot")
    grants = frozenset(raw_grants) if raw_grants is not None else None
    exec_allowed = json.loads(os.environ.get(_ENV_EXEC, "null"))
    if not isinstance(exec_allowed, (bool, type(None))):
        raise ValueError("Invalid exec override")
    raw_apps = json.loads(os.environ.get(_ENV_APPS, "[]"))
    if not isinstance(raw_apps, list) or any(not isinstance(item, str) for item in raw_apps):
        raise ValueError("Invalid CLI app snapshot")
    apps = frozenset(raw_apps)
    if os.environ.get("TESTLAB_AGENT_SLUG", "") != os.environ.get("TESTLAB_CLI_AGENT", ""):
        raise ValueError("CLI agent binding is missing")
    return apps, account, grants, exec_allowed


@contextmanager
def bind_current_account(authorization: CliToolAuthorization) -> Iterator[CliToolAuthorization]:
    """Resolve a stored account again; an env role can never elevate it."""
    stored = _active_account(authorization.username)
    if stored is None:
        # Match the parent's strict single-user exception, if it still applies.
        from deeptutor.multi_user.identity import load_users
        from deeptutor.testlab_backend.config.settings import settings
        admin = local_admin_user()
        if not (settings.auth_disabled and authorization.owner_id == admin.id
                and authorization.username == admin.username and not load_users()):
            raise ValueError("CLI 账户不存在、已停用或身份映射失效")
        owner_id = authorization.owner_id
    else:
        owner_id = stored.owner_id
    # The record's current ID, not an environment-supplied ID, owns preferences
    # and grants. A deleted account cannot fall back to local administrator.
    owner = (stored if stored is not None
             else CliToolAuthorization(owner_id, authorization.username, True))
    with bind_current_account_context(owner):
        yield owner


@contextmanager
def bind_current_account_context(authorization: CliToolAuthorization) -> Iterator[None]:
    with bound_account(authorization):
        yield



@contextmanager
def child_workdir() -> Iterator[tuple[str, tuple[Mount, ...]]]:
    import os

    workdir = os.environ.get(_ENV_WORKDIR, "")
    raw_mounts = json.loads(os.environ.get(_ENV_MOUNTS, "[]"))
    if not isinstance(raw_mounts, list) or len(raw_mounts) != 1:
        raise ValueError("CLI sandbox mounts are invalid")
    row = raw_mounts[0]
    if not isinstance(row, dict) or row.get("read_only") is not False:
        raise ValueError("CLI sandbox requires exactly one writable workspace")
    mount = Mount(str(row.get("host_path") or ""), str(row.get("sandbox_path") or ""), read_only=False)
    mounts = (mount,)
    if (not workdir or Path(workdir).resolve() != Path(os.environ.get("TESTLAB_WORKSPACE_ROOT", "")).resolve()
            or Path(mount.host_path).resolve() != Path(workdir).resolve()
            or Path(mount.sandbox_path).resolve() != Path(workdir).resolve()):
        raise ValueError("CLI sandbox does not match the current agent workspace")
    yield workdir, mounts


__all__ = [
    "AgentCapabilityView",
    "CliToolAuthorization",
    "account_from_payload",
    "bound_account",
    "child_workdir",
    "environment_for_view",
    "read_child_access",
    "resolve_capability_view",
]
