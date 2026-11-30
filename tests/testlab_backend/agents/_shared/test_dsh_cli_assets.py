"""dsh CLI 能力视图与调用时复验。

这里没有真实第三方 CLI 子进程；``.venv`` 安装状态、授权存储和「原工具执行」都被
替换，验证的是五层条件与桥接边界的语义是否真实成立：

1. 部署已安装；
2. agent 分配（``agent_assignments`` 的唯一写入面）；
3. 账户 ``grant.cli_apps``；
4. 账户自身启停；
5. exec 许可。

以及两条调用期红线：伪造工具名/跨 agent 绑定必拒绝、运行开始后的授权撤销能
立即生效。"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator

import pytest

from deeptutor.multi_user.grants import save_grant
from deeptutor.multi_user.paths import scope_for_user
from deeptutor.multi_user.models import CurrentUser
from deeptutor.multi_user.context import reset_current_user, set_current_user
from deeptutor.services.cli_apps.agent_assignments import set_app_agent_ids
from deeptutor.services.cli_apps.models import AppRuntime, InstallKind
from deeptutor.services.cli_apps.paths import abi_stamp
from deeptutor.services.cli_apps.provider import CliAppTool
from deeptutor.services.cli_apps.state import InstalledApp, record_install, set_app_enabled
from deeptutor.services.sandbox.spec import ExecResult
from deeptutor.testlab_backend.agents._shared import dsh_cli_assets as cli_assets
from deeptutor.testlab_backend.agents._shared.dsh_cli_assets import (
    CliToolAuthorization,
    environment_for_view,
    resolve_capability_view,
)
from deeptutor.testlab_backend.agents.mcp.testlab_platform_cli import invoke_authorized_cli

APP_ID = "blender"
AGENT = "web_agent"
OTHER_AGENT = "api_agent"


@pytest.fixture
def roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    from deeptutor.multi_user import paths

    admin_root = (tmp_path / "data").resolve()
    monkeypatch.setattr(paths, "ADMIN_WORKSPACE_ROOT", admin_root)
    monkeypatch.setattr(paths, "USERS_ROOT", admin_root / "users")
    monkeypatch.setattr(paths, "SYSTEM_ROOT", admin_root / "system")
    monkeypatch.setattr(paths, "_path_services", {})
    # 分配存储直接引用 SYSTEM_ROOT 模块常量；路径 fixture 必须一起覆盖。
    monkeypatch.setattr(
        "deeptutor.services.cli_apps.agent_assignments.SYSTEM_ROOT",
        admin_root / "system",
    )
    # ``identity.USERS_FILE`` 和 ``cli_apps.paths`` 都有导入时固化的路径；不 patch 会把
    # 账户和安装记录写进真实部署，既污染开发机又让授权测试看的是别人状态。
    monkeypatch.setattr(
        "deeptutor.multi_user.identity.USERS_FILE",
        admin_root / "system" / "auth" / "users.json",
    )
    monkeypatch.setattr(
        "deeptutor.services.cli_apps.paths.cli_apps_root",
        lambda: admin_root / "cli-apps",
    )
    # state.py 在导入时把 state_path 绑定成本地名；pytest patch 必须精确到两个模块。
    monkeypatch.setattr(
        "deeptutor.services.cli_apps.state.state_path",
        lambda: admin_root / "cli-apps" / "state.json",
    )
    monkeypatch.setattr(
        "deeptutor.services.cli_apps.state.ensure_root",
        lambda: (admin_root / "cli-apps" / "apps").mkdir(parents=True, exist_ok=True)
        or admin_root / "cli-apps",
    )
    admin_root.mkdir(parents=True, exist_ok=True)
    yield admin_root


@pytest.fixture
def account(roots: Path) -> CliToolAuthorization:
    """固定 id/role 的非管理员账户；不把测试语义绑在“首个用户是管理员”上。

    直接写 users.json 并保持存储非空，而不是通过 ``save_user`` 的隐式首用户提权；
    该行为会把基座 AUTH_ENABLED 翻成 True，污染同进程其它测试的 401 断言。
    """
    import json

    # 已经由 roots fixture patch；重新读取一次以拿到重定向后的常量。
    from deeptutor.multi_user.identity import USERS_FILE

    USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    USERS_FILE.write_text(
        json.dumps(
            {
                "ada": {
                    "id": "u_ada",
                    "hash": "x",
                    "role": "user",
                    "created_at": "2026-07-29T00:00:00+00:00",
                    "disabled": False,
                }
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return CliToolAuthorization("u_ada", "ada", False)


@pytest.fixture
def install_app(roots: Path) -> None:
    record_install(
        InstalledApp(
            id=APP_ID,
            entry_point=f"cli-anything-{APP_ID}",
            runtime=AppRuntime.PYTHON,
            kind=InstallKind.PINNED_HARNESS,
            target="git+https://example.invalid/x.git@abc",
            pin="abc",
            abi=abi_stamp(),
            installed_at="2026-07-29T00:00:00+00:00",
        )
    )


@pytest.fixture
def grant(roots: Path, account: CliToolAuthorization) -> None:
    # 覆盖任何同 id 残留；grant 是此账户的完整状态，不是增量。
    save_grant(account.owner_id, {"cli_apps": [APP_ID], "exec_enabled": None, "enabled_tools": None, "mcp_tools": None})


@pytest.fixture
def assigned(roots: Path) -> None:
    set_app_agent_ids(APP_ID, [AGENT])


def _resolver(account: CliToolAuthorization):
    async def resolve(_user_id: str) -> CliToolAuthorization:
        return account

    return resolve


def _as(account: CliToolAuthorization):
    token = set_current_user(
        CurrentUser(
            id=account.owner_id,
            username=account.username,
            role="admin" if account.is_admin else "user",
            scope=scope_for_user(account.owner_id, is_admin=account.is_admin),
        )
    )
    return token


@pytest.mark.asyncio
async def test_unassigned_app_reaches_no_agent_view(roots, install_app, account, grant) -> None:
    view = await resolve_capability_view(AGENT, {"user_id": "t1"}, owner_resolver=_resolver(account))
    assert view.selected_cli_apps == frozenset()
    assert view.cli_app_ids == ()
    assert view.cli_authorization is None


@pytest.mark.asyncio
async def test_assignment_alone_does_not_override_grant(roots, install_app, account, assigned) -> None:
    # 显式空授权——与同 id 的自然语义一致，而不依赖 fixture 间无残留的假设。
    save_grant(account.owner_id, {"cli_apps": [], "exec_enabled": None, "enabled_tools": None, "mcp_tools": None})
    view = await resolve_capability_view(AGENT, {"user_id": "t1"}, owner_resolver=_resolver(account))
    assert view.selected_cli_apps == frozenset({APP_ID})
    assert view.cli_app_ids == (), "分配永远不能替代 grant.cli_apps"


@pytest.mark.asyncio
async def test_assignment_grant_and_preference_yield_one_definition(
    roots, install_app, account, grant, assigned
) -> None:
    view = await resolve_capability_view(AGENT, {"user_id": "t1"}, owner_resolver=_resolver(account))
    assert view.cli_app_ids == (APP_ID,)
    assert view.cli_authorization == account
    assert view.cli_tool_definitions[APP_ID].name == f"cli_{APP_ID}"
    assert view.fingerprint()


@pytest.mark.asyncio
async def test_user_disable_narrows_the_start_of_run_view(roots, install_app, account, grant, assigned) -> None:
    set_app_enabled(account.owner_id, APP_ID, False)
    view = await resolve_capability_view(AGENT, {"user_id": "t1"}, owner_resolver=_resolver(account))
    assert view.cli_app_ids == ()


@pytest.mark.asyncio
async def test_exec_denied_blocks_even_an_admin_style_unrestricted_grant(
    roots, install_app, account, assigned, monkeypatch: pytest.MonkeyPatch
) -> None:
    """exec 层是独立第五条件，不能因 cli_apps=None 而漏过。"""
    save_grant(account.owner_id, {"cli_apps": None, "exec_enabled": False, "enabled_tools": None, "mcp_tools": None})
    view = await resolve_capability_view(AGENT, {"user_id": "t1"}, owner_resolver=_resolver(account))
    assert view.cli_app_ids == ()
    assert view.cli_exec_allowed is False


@pytest.mark.asyncio
async def test_revoking_assignment_between_start_and_call_denies_execution(
    roots, install_app, account, grant, assigned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    view = await resolve_capability_view(AGENT, {"user_id": "t1"}, owner_resolver=_resolver(account))
    assert view.cli_app_ids == (APP_ID,)
    set_app_agent_ids(APP_ID, [])  # 管理员在同一 run 开始后撤销分配

    token = _as(account)
    try:
        payload = {
            "owner_id": account.owner_id,
            "username": account.username,
            "is_admin": account.is_admin,
        }
        (tmp_path / "ws").mkdir()
        monkeypatch.setenv("TESTLAB_CLI_OWNER", __import__("json").dumps(payload))
        monkeypatch.setenv("TESTLAB_CLI_GRANTED", "null")
        monkeypatch.setenv("TESTLAB_CLI_EXEC", "null")
        monkeypatch.setenv("TESTLAB_CLI_APPS", f'["{APP_ID}"]')
        monkeypatch.setenv("TESTLAB_CLI_WORKDIR", str(tmp_path / "ws"))
        monkeypatch.setenv(
            "TESTLAB_CLI_MOUNTS",
            __import__("json").dumps([
                {"host_path": str(tmp_path / "ws"), "sandbox_path": str(tmp_path / "ws"), "read_only": False}
            ]),
        )
        monkeypatch.setenv("TESTLAB_WORKSPACE_ROOT", str(tmp_path / "ws"))
        monkeypatch.setenv("TESTLAB_AGENT_SLUG", AGENT)
        monkeypatch.setenv("TESTLAB_CLI_AGENT", AGENT)

        called = False

        async def _never_run(self, **kwargs: Any):
            nonlocal called
            called = True
            raise AssertionError("授权撤销后原工具执行不得被调用")

        monkeypatch.setattr(CliAppTool, "execute", _never_run)
        result = await invoke_authorized_cli(
            f"cli_{APP_ID}", ["--help"], None,
            agent_slug=AGENT, app_id=APP_ID,
            account=account, grant_snapshot=None, exec_snapshot=None,
        )
    finally:
        reset_current_user(token)

    assert called is False
    assert result["success"] is False
    assert "未分配" in result["error"] or "未授权" in result["error"]


@pytest.mark.asyncio
async def test_forged_tool_name_is_rejected_before_execution(
    roots, install_app, account, grant, assigned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = _as(account)
    try:
        (tmp_path / "ws").mkdir()
        monkeypatch.setenv("TESTLAB_CLI_OWNER", __import__("json").dumps({
            "owner_id": account.owner_id, "username": account.username, "is_admin": False,
        }))
        monkeypatch.setenv("TESTLAB_CLI_WORKDIR", str(tmp_path / "ws"))
        monkeypatch.setenv(
            "TESTLAB_CLI_MOUNTS",
            __import__("json").dumps([
                {"host_path": str(tmp_path / "ws"), "sandbox_path": str(tmp_path / "ws"), "read_only": False}
            ]),
        )
        monkeypatch.setenv("TESTLAB_WORKSPACE_ROOT", str(tmp_path / "ws"))
        result = await invoke_authorized_cli(
            f"cli_{OTHER_AGENT}", ["--help"], None,
            agent_slug=AGENT, app_id=APP_ID,
            account=account, grant_snapshot=None, exec_snapshot=None,
        )
        mismatched_agent = await invoke_authorized_cli(
            f"cli_{APP_ID}", ["--help"], None,
            agent_slug=OTHER_AGENT, app_id=APP_ID,
            account=account, grant_snapshot=None, exec_snapshot=None,
        )
    finally:
        reset_current_user(token)

    assert result["success"] is False and "绑定不一致" in result["error"]
    assert mismatched_agent["success"] is False
    assert "未分配" in mismatched_agent["error"]


def test_environment_for_view_projects_exactly_one_app(roots, install_app, account, grant, assigned, tmp_path: Path) -> None:
    import asyncio

    view = asyncio.run(
        resolve_capability_view(AGENT, {"user_id": "t1"}, owner_resolver=_resolver(account))
    )
    env = environment_for_view(view, workdir=tmp_path / "run" / APP_ID, app_id=APP_ID)
    assert set(env) >= {
        "TESTLAB_CLI_OWNER", "TESTLAB_CLI_APPS", "TESTLAB_CLI_WORKDIR", "TESTLAB_CLI_MOUNTS",
    }
    assert __import__("json").loads(env["TESTLAB_CLI_APPS"]) == [APP_ID]
    workdir = Path(env["TESTLAB_CLI_WORKDIR"])
    assert workdir.is_dir() and workdir.parent == (tmp_path / "run" / APP_ID).resolve()
    assert environment_for_view(view, workdir=tmp_path / "other", app_id="sqlite") == {}
