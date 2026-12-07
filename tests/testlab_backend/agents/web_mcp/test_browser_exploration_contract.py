from dataclasses import replace
from pathlib import Path

import pytest

from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import (
    DshAgentAssets, _guard_payload_for_assets, _list_skill_names,
)
from deeptutor.testlab_backend.agents.web_mcp.profile import SYSTEM_PROMPT


def test_explorer_skill_and_server_derived_browser_order_are_explicit():
    skill = (Path(__file__).resolve().parents[4] / ".claude/skills/web_mcp/explorer/SKILL.md").read_text(encoding="utf-8")
    assert "BrowserSkill 是默认探索入口，不是随机备选" in skill
    assert "始终 Python + Playwright" in skill
    assert "本轮仅切换一次到 Playwright" in skill
    bound = DshAgentAssets(agent_slug="web_agent", prompt_base_file=Path(__file__), extra_mcp_servers=[{
        "name": "browserskill", "command": "bsk", "args": ["mcp"],
    }])
    assert _guard_payload_for_assets(bound)["requireBrowserSkillFirst"] is True
    assert "allowPlaywrightLogin" not in _guard_payload_for_assets(bound)
    assert "allowPlaywrightLogin" not in _guard_payload_for_assets(bound, {"browser_auth_dataset": "authorized-dataset"})
    assert "TESTLAB_DATA_PASSWORD" in skill
    assert "login_bootstrap" not in skill
    assert "Cookie/localStorage 注入" in skill
    unbound = DshAgentAssets(agent_slug="web_agent", prompt_base_file=Path(__file__))
    assert "requireBrowserSkillFirst" not in _guard_payload_for_assets(unbound)
    other = DshAgentAssets(agent_slug="testcase_generator_agent", prompt_base_file=Path(__file__), extra_mcp_servers=bound.extra_mcp_servers)
    assert "requireBrowserSkillFirst" not in _guard_payload_for_assets(other)


def test_browser_skill_first_with_playwright_fallback_and_preserved_script_engine():
    assert "BrowserSkill**（本目录实际注入的 `mcp__browserskill__bsk_*`）" in SYSTEM_PROMPT
    assert "**explorer** skill" in SYSTEM_PROMPT
    assert "确定性顺序用 BrowserSkill" in SYSTEM_PROMPT
    assert "确 不可用" not in SYSTEM_PROMPT
    for phrase in (
        "确实不可用", "明示原因并切换", "两路共用失败预算",
        "脚本统一为 Python + Playwright", "正式执行通道",
    ):
        assert phrase in SYSTEM_PROMPT


def test_orchestrator_separates_deterministic_execution_and_incremental_exploration():
    root = Path(__file__).resolve().parents[4] / ".claude/skills/web_mcp"
    assert {"orchestrator", "explorer", "prerequisite", "generator", "executor"} <= set(_list_skill_names([root]))
    router = (root / "orchestrator/SKILL.md").read_text(encoding="utf-8")
    prerequisite = (root / "prerequisite/SKILL.md").read_text(encoding="utf-8")
    generator = (root / "generator/SKILL.md").read_text(encoding="utf-8")
    assert "Agent 是大脑" in router
    assert "**常规执行直接调用 `run_webtest_suite(web_test_id=...)`**" in router
    assert "只验证指定的一条前置成功案例" in router
    assert "list_webtest_suite_cases" in router
    assert "不取第一条，也不退回完整套件" in router
    assert "不逐页思考" in router
    assert "只探索新增案例所需的未知页面" in router
    assert "前置脚本不自动把 pytest 的页面交给 BrowserSkill" in router
    assert "super_admin_state" in prerequisite and "admin_page" in prerequisite
    assert "必须最终落到共享 fixture/helper" in prerequisite
    assert "不能只是测试计划、用例 JSON 或脚本 docstring 中的一行文字" in prerequisite
    assert "增量新增案例" in generator
    assert "不逐页思考" not in generator
    for phrase in (
        "Agent 与脚本硬边界", "已有脚本执行/重跑", "已有场景增量新增案例",
        "依赖必须可执行", "**orchestrator**",
    ):
        assert phrase in SYSTEM_PROMPT


def test_exploration_stops_without_progress_instead_of_repeated_navigation_and_sample_runs():
    assert "不得反向造步骤" in SYSTEM_PROMPT
    assert "两路共用失败预算" in SYSTEM_PROMPT
    assert "页面加载超时、登录/断言失败、验证码/安全确认不是换一条通道掩盖问题的理由" in SYSTEM_PROMPT
    assert "`networkidle` 不是所有页面的成功条件" in SYSTEM_PROMPT
    assert "禁止用反复整页导航代替局部等待" in SYSTEM_PROMPT


@pytest.mark.asyncio
async def test_production_asset_preparation_mirrors_orchestrator_and_final_prompt(tmp_path, monkeypatch):
    from deeptutor.testlab_backend.agents.web_mcp import dsh_assets as assets_module
    from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_graph import _get_web_agent_assets

    # Keep the test runtime representative of production, not a deeply nested
    # pytest name that itself exceeds legacy Windows file-open path limits.
    monkeypatch.setattr(assets_module, "RUNTIME_ROOT", tmp_path.parents[2] / "web-bsk-runtime")
    assets = replace(_get_web_agent_assets(), memory_ws_root=tmp_path / "memory")
    prepared = await assets_module.prepare_runtime_config(
        assets, False, {"project_identifier": "PR-skill-validation"},
        thread_id="web-skill-routing-contract",
    )
    await assets_module.render_patch_yml_for_assets(
        assets, "web-skill-routing-contract", prepared=prepared,
    )
    source = Path(__file__).resolve().parents[4] / ".claude/skills/web_mcp/orchestrator/SKILL.md"
    assert {"orchestrator", "browser-skill"} <= set(_list_skill_names(prepared.skills_dirs))
    mirrored = next(path / "orchestrator/SKILL.md" for path in prepared.skills_dirs if (path / "orchestrator/SKILL.md").is_file())
    assert mirrored.read_bytes() == source.read_bytes()
    cooperation = next(path / "browser-skill/references/cooperation.md" for path in prepared.skills_dirs if (path / "browser-skill/SKILL.md").is_file())
    assert "context_id" in cooperation.read_text(encoding="utf-8")
    for server in prepared.servers:
        if server.get("name") in {"browserskill", "bsk", "playwright"} and server.get("transport") == "stdio":
            assert server["_runtime_env"]["TESTLAB_DSH_BROWSER_LOCK_SCOPE"] == prepared.execution_id
    prompt = (prepared.execution_root / "agent_prompt.txt").read_text(encoding="utf-8")
    assert "Agent 与脚本硬边界" in prompt
    assert "已有场景增量新增案例" in prompt
    for name in ("orchestrator", "explorer", "prerequisite", "generator", "executor"):
        assert name in prompt
