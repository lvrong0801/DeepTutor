"""Queue workers inherit the same runtime selection as the graph API."""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from unittest.mock import AsyncMock, patch

from scripts import start_langgraph_2026 as startup


def test_startup_heals_stale_case_gen_tasks_in_separate_loop(monkeypatch):
    monkeypatch.setenv("DEBUG", "false")
    with (
        patch(
            "deeptutor.testlab_backend.services.case_gen_state.heal_stale_task_states",
            new=AsyncMock(return_value=2),
        ) as heal,
        patch(
            "sqlalchemy.ext.asyncio.engine.AsyncEngine.dispose",
            new=AsyncMock(),
        ) as dispose,
    ):
        startup._heal_case_gen_task_state()
        heal.assert_awaited_once_with()
        dispose.assert_awaited_once_with()


def test_actual_db_connections_from_startup_are_reused_on_worker_loop(monkeypatch, tmp_path):
    """The launcher's temporary loop must not poison the shared asyncpg pool."""
    if sys.platform != "win32":
        import pytest

        pytest.skip("Windows Selector event loop regression")
    from deeptutor.testlab_backend.config.settings import _ROOT_ENV

    if not _ROOT_ENV.is_file():
        import pytest

        pytest.skip("缺少本地测试环境配置，不创建外部数据库连接")
    monkeypatch.setenv("DEBUG", "false")
    script = r'''
import asyncio
from sqlalchemy import text
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
from scripts.start_langgraph_2026 import _build_env_overrides, _heal_case_gen_task_state
import os
os.environ.update(_build_env_overrides())
_heal_case_gen_task_state()
async def verify_same_pool_on_worker_loop():
    from deeptutor.testlab_backend.config.database import engine
    try:
        async with engine.connect() as connection:
            assert (await connection.execute(text("SELECT 1"))).scalar_one() == 1
    finally:
        await engine.dispose()
asyncio.run(verify_same_pool_on_worker_loop())
'''
    # Exercise the same source runtime as production, including pywin32/site.pth
    # initialization instead of using a bare base interpreter.
    from deeptutor.runtime.source_python import source_python_command
    script_path = tmp_path / "startup_worker_event_loop.py"
    script_path.write_text("import sys\n" + script, encoding="utf-8")
    completed = subprocess.run(
        source_python_command(startup.DEEP_ROOT, [str(script_path)]),
        cwd=startup.DEEP_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert completed.returncode == 0, (
        f"stdout:\n{completed.stdout[-2000:]}\n"
        f"stderr:\n{completed.stderr[-2000:]}"
    )


def test_startup_healing_failure_is_nonfatal(capsys):
    with (
        patch(
            "deeptutor.testlab_backend.services.case_gen_state.heal_stale_task_states",
            new=AsyncMock(side_effect=RuntimeError("database unavailable")),
        ) as heal,
        patch(
            "sqlalchemy.ext.asyncio.engine.AsyncEngine.dispose",
            new=AsyncMock(),
        ) as dispose,
    ):
        startup._heal_case_gen_task_state()
        heal.assert_awaited_once_with()
        dispose.assert_awaited_once_with()
    assert "case gen" in capsys.readouterr().out


def test_worker_launcher_registers_only_the_single_dsh_graph_mapping(monkeypatch, tmp_path):
    monkeypatch.setattr(startup, "DEEP_ROOT", tmp_path)
    monkeypatch.setenv("TESTLAB_ENV_FILE", str(tmp_path / "missing.env"))
    env = startup._build_env_overrides()
    registered = json.loads(env["LANGSERVE_GRAPHS"])
    assert set(registered) == {
        "testcase_generator_agent", "chat_agent", "api_agent", "web_agent",
        "perf_agent", "perf_llm_agent", "perf_business_agent",
        "security_agent", "android_agent", "scheduler_agent", "infra_agent",
    }
    assert all(item["path"].endswith("agent.py:agent") for item in registered.values())
    assert not hasattr(startup, "AGENT_RUNTIME_ENV_KEYS")
    assert not any(key.endswith("_AGENT_RUNTIME") for key in env)
