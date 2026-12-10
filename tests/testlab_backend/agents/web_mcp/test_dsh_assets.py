import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import UUID

import pytest
import yaml
from langchain_core.messages import HumanMessage

from deeptutor.testlab_backend.agents.web_mcp import dsh_assets as assets_module
from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import (
    DshAgentAssets,
    DshRunControl,
    build_runtime_env_for_assets,
    prepare_runtime_config,
    render_patch_yml_for_assets,
    _raw_mcp_tool_names,
    _mcp_entry,
    _original_tool_filters,
    resolve_bound_mcp_assets,
    scope_memory_workspace,
)


def make_assets(tmp_path, **changes):
    base = {
        "agent_slug": "web_agent",
        "prompt_base_file": None,
        "prompt_loader": lambda: "original prompt",
        "biz_mcp_url": "http://127.0.0.1:8007/mcp",
        "memory_ws_root": tmp_path / "workspace",
        "inherit_mcp_bindings": True,
        "enable_playwright_mcp": False,
        "skills_dirs": [tmp_path / "skills"],
    }
    base.update(changes)
    return DshAgentAssets(**base)


def write_skill(group, name):
    directory = group / name
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: test\n---\n# {name}\n", encoding="utf-8"
    )
    (directory / "reference.md").write_text("supporting content", encoding="utf-8")
    (directory / "references").mkdir()
    (directory / "references" / "detail.md").write_text("nested reference", encoding="utf-8")


@pytest.fixture(autouse=True)
def _disable_learning_for_unrelated_tests(monkeypatch):
    """旧运行装配测试不依赖本机学习策略或创建实际学习记录。"""
    from deeptutor.testlab_backend.services import skill_evolution_service

    monkeypatch.setattr(
        skill_evolution_service, "learning_enabled", AsyncMock(return_value=False),
    )


def _windows_user_sid_has_explicit_grant(path):

    sid = assets_module._current_windows_sid()
    aces = assets_module._windows_secret_acl_principals(Path(path))
    return any(entry_sid == sid and not inherited
               and mask & 0x120116 == 0x120116
               for entry_sid, inherited, mask in aces)


@pytest.mark.asyncio
async def test_web_reuse_repair_and_rebuild_contract_reaches_runtime_assets(tmp_path, monkeypatch):
    """Runtime Web assets route review, verified repair and explicit rebuild independently."""
    from dataclasses import replace
    from inspect import cleandoc

    from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_graph as driver
    from deeptutor.testlab_backend.agents.web_mcp.tools.test_artifacts_tools import (
        _script_conflict,
        save_web_test_script,
    )

    description = save_web_test_script.description
    assert description == cleandoc(save_web_test_script.coroutine.__doc__)
    for expected in ("整套重建", "局部修复", "最新稿", "expected_version"):
        assert expected in description
    conflict = _script_conflict("current-version")
    assert conflict["code"] == "script_version_conflict"
    assert conflict["current_version"] == "current-version"
    assert conflict["success"] is False
    for expected in ("整套重建", "局部修复", "最新稿", "新的 content_version"):
        assert expected in conflict["hint"]

    monkeypatch.setattr(assets_module, "RUNTIME_ROOT", tmp_path / "runtime")
    monkeypatch.setattr(driver, "_WEB_AGENT_ASSETS", None)
    assets = driver._get_web_agent_assets()
    assets = replace(assets, memory_ws_root=None)
    prepared = await prepare_runtime_config(assets, False, thread_id="rebuild-contract")
    await render_patch_yml_for_assets(
        assets, "rebuild-contract", prepared=prepared,
    )
    prompt = (prepared.execution_root / "agent_prompt.txt").read_text(encoding="utf-8")
    skills = prepared.skills_dirs[0]
    orchestrator = (skills / "orchestrator" / "SKILL.md").read_text(encoding="utf-8")
    generator = (skills / "generator" / "SKILL.md").read_text(encoding="utf-8")
    healer = (skills / "healer" / "SKILL.md").read_text(encoding="utf-8")

    for content in (prompt, orchestrator, generator, healer):
        assert "再次探索" in content or "重新探索" in content
        assert "整套重建" in content
        assert "find_web_test" in content
        assert "expected_version" in content
        assert "不调用" in content or "不重存" in content or "不进入" in content
    assert "用户只说“重新探索/复核页面/继续”时" in orchestrator
    assert "结果通过即复用完成" in orchestrator
    assert "save_web_test_plan/save_web_test_cases/save_web_test_script" in orchestrator
    assert "执行通过即复用完成" in prompt
    assert "不能以“页面看起来没变”代替真实执行通过" in prompt
    assert "没有明确新增/变更需求时" in orchestrator

    for content in (prompt, orchestrator, healer):
        assert "最小" in content or "只改" in content or "局部" in content
        assert "ARIA" in content and "变化" in content
        assert "fixture/helper" in content
        assert "web_test_id" in content and ("复跑" in content or "重跑" in content)
        assert "环境" in content and "凭证" in content and "业务" in content
    assert "新建脚本不需要 expected_version" in prompt
    executor = (skills / "executor" / "SKILL.md").read_text(encoding="utf-8")
    prerequisite = (skills / "prerequisite" / "SKILL.md").read_text(encoding="utf-8")
    for content in (prompt, orchestrator, executor, prerequisite):
        assert "list_webtest_suite_cases" in content
        assert "case_name" in content
        assert "整套" in content and "唯一" in content
    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import _load_dsh_rows
    patch_rows = _load_dsh_rows(prepared.execution_root / "cordis.patch.yml")
    row_ids = {row.get("id") for row in patch_rows if isinstance(row, dict)}
    assert "goal-round-driver" in row_ids
    assert {"goal", "tool-goal", "command-goal"} not in row_ids
    assert any(row.get("id") == "goal-round-driver" and row.get("disabled") is True for row in patch_rows)
    from deeptutor.testlab_backend.agents.web_mcp.tool_registry import (
        EXECUTION_TOOLS, get_local_tools, list_webtest_suite_cases,
    )
    assert list_webtest_suite_cases in EXECUTION_TOOLS
    assert sum(tool.name == "list_webtest_suite_cases" for tool in get_local_tools()) == 1

    for content in (prompt, generator, healer):
        assert "重新探索并整套重建" in content
    for content in (prompt, generator):
        assert "download_web_script" in content
        assert "完整用例集" in content
    assert "用户要求“重新探索/重新生成/覆盖旧脚本”时" not in prompt
    assert "默认整份替换" not in prompt
    assert "保存步骤（3、5、7）是强制性的" not in prompt
    assert "整份替换当前完整计划、用例集与脚本" in generator
    assert "单独的“重新探索/复核页面/继续”不满足此条件" in generator
    assert "确证" in healer and "最小必要局部修复" in healer
    for content in (prompt, generator):
        assert "不得直接清空" in content or "清空目录" in content
        assert "历史运行/报告" in content


def test_repo_root_resolves_real_vendor_and_business_bridge():
    assert assets_module.REPO_ROOT.name == "DeepTutor"
    assert (assets_module.REPO_ROOT / "vendor" / "deepseek-harness" / "package.json").is_file()
    assert assets_module.PLATFORM_TOOL_BRIDGE.is_file()
    assert not (assets_module.REPO_ROOT / "deeptutor" / "deeptutor").exists()


@pytest.mark.asyncio
async def test_platform_stdio_loads_venv_and_calls_readonly_health(tmp_path, monkeypatch):
    """Execute the generated command, not the bootstrap module fixture."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    monkeypatch.delenv("TESTLAB_PYTHON_EXECUTABLE", raising=False)
    memory = tmp_path / "workspace" / "memories" / "AGENTS.md"
    memory.parent.mkdir(parents=True)
    memory.write_text("isolated fixture", encoding="utf-8")
    server = assets_module._platform_server(make_assets(tmp_path), enable_rag=False)
    environment = server.pop("_runtime_env")
    assert server["args"][:2] == ["-m", "deeptutor.runtime.source_python"]
    assert environment["DEEPTUTOR_SOURCE_ROOT"] == str(assets_module.REPO_ROOT)
    assert environment["TEMP"] == environment["TMP"] == environment["TMPDIR"]
    parameters = StdioServerParameters(
        command=server["command"], args=server["args"],
        cwd=str(assets_module.REPO_ROOT), env=environment,
    )
    async with stdio_client(parameters) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            initialized = await asyncio.wait_for(session.initialize(), timeout=35)
            assert initialized.serverInfo.name == "testlab_platform"
            tools = await asyncio.wait_for(session.list_tools(), timeout=35)
            assert {tool.name for tool in tools.tools} == {
                "edit_file", "testlab_platform_health", "code_read_file",
                "code_edit_file", "code_create_file", "code_edit_scope",
            }
            result = await asyncio.wait_for(
                session.call_tool("testlab_platform_health", {}), timeout=35,
            )
            assert result.isError is False
            assert result.structuredContent["success"] is True
            assert result.structuredContent["memory_path"] == "AGENTS.md"


@pytest.mark.asyncio
async def test_business_stdio_loads_real_web_registry_and_tools(tmp_path, monkeypatch):
    """The bridge must also initialize deeptutor imports in a fresh process."""
    import json
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    monkeypatch.delenv("TESTLAB_PYTHON_EXECUTABLE", raising=False)
    server = assets_module._original_stdio_server(make_assets(tmp_path))
    environment = server.pop("_runtime_env")
    assert server["args"][:2] == ["-m", "deeptutor.runtime.source_python"]
    assert str(assets_module.REPO_ROOT) in environment["PYTHONPATH"].split(os.pathsep)
    parameters = StdioServerParameters(
        command=server["command"], args=server["args"],
        cwd=str(assets_module.REPO_ROOT), env=environment,
    )
    async with stdio_client(parameters) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            initialized = await asyncio.wait_for(session.initialize(), timeout=90)
            assert initialized.serverInfo.name == "testlab_biz"
            assert "mcp:testlab_biz" in (initialized.instructions or "")
            listed = await asyncio.wait_for(session.list_tools(), timeout=45)
            names = {tool.name for tool in listed.tools}
            assert names == set(server["enabled_tools"])
            assert names.isdisjoint(server["disabled_tools"])
            assert len(names) > 20
            health = await asyncio.wait_for(
                session.call_tool("testlab_health", {}), timeout=45,
            )
            assert health.isError is False
            payload = health.structuredContent or json.loads(health.content[0].text)
            assert payload["agent"] == "web"
            assert payload["tool_count"] == len(assets_module.load_original_tool_names("web"))


def test_explicit_bridge_python_preserves_direct_execution(monkeypatch, tmp_path):
    from deeptutor.runtime import source_python

    monkeypatch.setenv("TESTLAB_PYTHON_EXECUTABLE", r"D:\configured\python.exe")
    assert assets_module._tool_bridge_command(["worker.py", "--stdio"]) == (
        r"D:\configured\python.exe", ["worker.py", "--stdio"],
    )
    with patch.object(source_python, "configure_source_runtime") as configure:
        server = assets_module._platform_server(
            make_assets(tmp_path), enable_rag=False,
        )
    configure.assert_not_called()
    assert server["command"] == r"D:\configured\python.exe"
    assert server["args"] == [str(assets_module.PLATFORM_TOOL_BRIDGE)]
    assert server["_runtime_env"]["TEMP"] == server["_runtime_env"]["TMPDIR"]


@pytest.mark.asyncio
async def test_rendered_stdio_bridges_connect_with_dsh_node_client(tmp_path):
    """Exercise generated YAML and signed env through the actual DSH MCP SDK."""
    import json
    import shutil
    import subprocess
    from dataclasses import replace

    from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_graph as driver

    # Keep the real Web asset assembly, but use an isolated memory directory.
    assets = replace(
        driver._get_web_agent_assets(),
        memory_ws_root=tmp_path / "workspace", skills_dirs=[],
    )
    thread_id = "node-transport-smoke"
    prepared = await prepare_runtime_config(assets, False, thread_id=thread_id)
    patch_path = await render_patch_yml_for_assets(
        assets, thread_id, enable_rag=False, prepared=prepared,
    )
    node = shutil.which("node")
    assert node
    program = r"""
(async () => {
const fs = require('node:fs');
const { createRequire } = require('node:module');
const req = createRequire(process.cwd() + '/vendor/deepseek-harness/packages/mcp/mcp-client/package.json');
const yaml = req('js-yaml');
const { Client } = req('@modelcontextprotocol/client');
const { StdioClientTransport } = req('@modelcontextprotocol/client/stdio');
const expression = new yaml.Type('tag:yaml.org,2002:js', {
  kind: 'scalar', resolve: text => typeof text === 'string',
  construct: text => new Function('return ' + text)(),
});
const rows = yaml.load(fs.readFileSync(process.argv[1], 'utf8'), {
  schema: yaml.JSON_SCHEMA.extend(expression),
});
const results = {};
for (const row of rows.filter(item => item.insert)) {
  const config = row.insert[0].config;
  if (!['testlab_platform', 'testlab_biz'].includes(config.serverName)) continue;
  const transport = new StdioClientTransport({
    command: config.command, args: config.args, cwd: config.cwd,
    env: config.env, stderr: 'pipe',
  });
  const stderr = [];
  transport.stderr.on('data', data => stderr.push(data.toString()));
  const client = new Client({ name: 'rendered-dsh-probe', version: '1.0.0' });
  try {
    await client.connect(transport);
    const tools = await client.listTools();
    const health = config.serverName === 'testlab_platform'
      ? 'testlab_platform_health' : 'testlab_health';
    const response = await client.callTool({ name: health, arguments: {} });
    if (response.isError) throw new Error(health + ' failed');
    results[config.serverName] = {
      server: client.getServerVersion().name,
      toolCount: tools.tools.length,
      health: response.structuredContent,
    };
  } catch (error) {
    throw new Error(config.serverName + ': ' + error.message + '\n' + stderr.join('').slice(-2000));
  } finally {
    await client.close();
  }
}
console.log(JSON.stringify(results));
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    result = subprocess.run(
        [node, "--require", str(patch_path.parent / "mcp-env.cjs"),
         "--eval", program, str(patch_path)],
        cwd=assets_module.REPO_ROOT, env={**os.environ, **prepared.env},
        capture_output=True, text=True, encoding="utf-8", timeout=120, check=False,
    )
    assert result.returncode == 0, result.stderr[-4000:]
    payload = json.loads(result.stdout)
    assert payload["testlab_platform"]["server"] == "testlab_platform"
    assert payload["testlab_platform"]["health"]["success"] is True
    assert payload["testlab_biz"]["server"] == "testlab_biz"
    assert payload["testlab_biz"]["health"]["ok"] is True
    # The count follows the one Web registry, with its health probe accounted
    # for, rather than becoming stale whenever a permitted tool is added.
    from deeptutor.testlab_backend.agents.web_mcp.tool_registry import get_local_tools
    assert payload["testlab_biz"]["toolCount"] == len(get_local_tools()) + 1
    assert "clear_web_sub_function_artifacts" in payload["testlab_biz"]["health"]["tools"]


@pytest.mark.asyncio
async def test_prepared_runtime_is_single_source_for_servers_env_and_skills(tmp_path, monkeypatch):
    root = tmp_path / "skills"
    root.mkdir()
    write_skill(root, "planner")
    write_skill(root, "executor")
    (root / ".skills-disabled.json").write_text('{"disabled":["executor"]}', encoding="utf-8")
    runtime = tmp_path / "runtime"
    monkeypatch.setattr(assets_module, "RUNTIME_ROOT", runtime)
    assets = make_assets(tmp_path)
    context = {"project_id": "", "project_identifier": "PR-1", "folder_id": "folder-1", "user_id": ""}
    prepared = await prepare_runtime_config(assets, False, context, "test-runtime-id")
    environment = await build_runtime_env_for_assets(assets, "test-runtime-id", runtime_context=context, prepared=prepared)
    rendered = await render_patch_yml_for_assets(assets, "test-runtime-id", runtime_context=context, prepared=prepared)
    execution_root = runtime / "test-runtime-id" / "executions" / prepared.execution_id
    assert UUID(prepared.execution_id).version == 4
    assert prepared.execution_root == execution_root
    assert rendered.parent == execution_root
    assert (execution_root / "mcp-env.cjs").is_file()
    assert Path(prepared.env["TESTLAB_DSH_MCP_BINDING_DIR"]).is_relative_to(execution_root)
    assert [server["name"] for server in prepared.servers] == ["testlab_platform", "testlab_biz"]
    assert assets.extra_mcp_servers == []
    assert len(prepared.skills_dirs) == 1
    assert (prepared.skills_dirs[0] / "planner" / "SKILL.md").is_file()
    assert (prepared.skills_dirs[0] / "planner" / "reference.md").read_text(encoding="utf-8") == "supporting content"
    assert (prepared.skills_dirs[0] / "planner" / "references" / "detail.md").read_text(encoding="utf-8") == "nested reference"
    assert not (prepared.skills_dirs[0] / "executor").exists()
    class JsLoader(yaml.SafeLoader):
        pass

    JsLoader.add_constructor("tag:yaml.org,2002:js", lambda loader, node: loader.construct_scalar(node))
    patch = yaml.load(rendered.read_text(encoding="utf-8"), Loader=JsLoader)
    patch_text = rendered.read_text(encoding="utf-8")
    assert patch_text.count("serverName: testlab_biz") == 1
    assert patch_text.count("serverName: testlab_platform") == 1
    assert "PR-1" in (execution_root / "agent_prompt.txt").read_text(encoding="utf-8")
    assert prepared.skills_dirs[0] == execution_root / "skill_mirrors" / "web_agent" / "0-skills"
    assert prepared.skills_dirs[0].name == "0-skills"
    assert patch[0]["config"]["personaPrefixFile"] == (execution_root / "agent_prompt.txt").as_posix()
    assert next(row for row in patch if row.get("id") == "sandbox-policy")["config"]["workspaceRoot"] == execution_root.as_posix()
    assert environment["TESTLAB_PROJECT_IDENTIFIER"] == "PR-1"
    assert environment["TESTLAB_PROJECT_ID"] == ""
    child_env = prepared.servers[1]["_runtime_env"]
    assert child_env["TESTLAB_PROJECT_IDENTIFIER"] == "PR-1"
    assert child_env["TESTLAB_FOLDER_ID"] == "folder-1"
    assert child_env["TESTLAB_THREAD_ID"] == "test-runtime-id"
    assert prepared.servers[0]["_runtime_env"]["TESTLAB_WORKSPACE_ROOT"] == str(
        (tmp_path / "workspace").resolve()
    )
    assert prepared.servers[1]["timeout_ms"] == 2_045_000
    rows = yaml.load(rendered.read_text(encoding="utf-8"), Loader=JsLoader)
    business_config = next(
        item[0]["config"] for row in rows if (item := row.get("insert"))
        and item[0].get("id") == "mcp-testlab_biz"
    )
    assert business_config["toolCallTimeoutMs"] == 2_045_000
    # 红线 #71 钦定约束: dsh 自带 shell/fs/edit 插件必须被 disabled, 不允许以 config 形态残留
    for plug_id in ("tool-pwsh", "tool-bash", "tool-edit_file", "tool-fs"):
        assert next(
            item for item in patch if item.get("id") == plug_id
        )["disabled"] is True, f"{plug_id} 必须 disabled"


@pytest.mark.asyncio
async def test_execution_artifacts_isolate_live_baseline_and_candidate(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime"
    monkeypatch.setattr(assets_module, "RUNTIME_ROOT", runtime)

    def make_skill_variant(root, text):
        group = root / "live-skills"
        group.mkdir(parents=True)
        write_skill(group, "planner")
        (group / "planner" / "SKILL.md").write_text(text, encoding="utf-8")

    live_root = tmp_path / "live"
    baseline_root = tmp_path / "baseline"
    candidate_root = tmp_path / "candidate"
    make_skill_variant(live_root, "live-skill")
    make_skill_variant(baseline_root, "baseline-skill")
    make_skill_variant(candidate_root, "candidate-skill")
    assets = make_assets(
        tmp_path, biz_mcp_url=None, inherit_mcp_bindings=False,
        memory_ws_root=None, skills_dirs=[live_root / "live-skills"],
    )
    thread_id = "shared-thread"
    live = await prepare_runtime_config(assets, False, thread_id=thread_id)
    live_marker = live.skills_dirs[0] / "still-in-use.txt"
    live_marker.write_text("do not clean a sibling execution", encoding="utf-8")
    controls = [
        DshRunControl(
            origin="evaluation", skill_variant="baseline", learning_enabled=False,
            skills_snapshot_root=baseline_root,
        ),
        DshRunControl(
            origin="evaluation", skill_variant="candidate", learning_enabled=False,
            skills_snapshot_root=candidate_root,
        ),
    ]
    baseline, candidate = await asyncio.gather(*(
        prepare_runtime_config(
            assets, False, thread_id=thread_id, run_control=control,
        )
        for control in controls
    ))
    assert live_marker.is_file()
    prepared_runs = (live, baseline, candidate)
    patches = await asyncio.gather(*(
        render_patch_yml_for_assets(assets, thread_id, prepared=prepared)
        for prepared in prepared_runs
    ))

    assert len({prepared.execution_id for prepared in prepared_runs}) == 3
    for prepared, patch_path, expected_skill in zip(
        prepared_runs, patches, ("live-skill", "baseline-skill", "candidate-skill")
    ):
        assert UUID(prepared.execution_id).version == 4
        assert prepared.execution_root == (
            runtime / thread_id / "executions" / prepared.execution_id
        )
        assert patch_path.parent == prepared.execution_root
        assert (prepared.execution_root / "agent_prompt.txt").is_file()
        assert (prepared.execution_root / "mcp-env.cjs").is_file()
        assert Path(prepared.env["TESTLAB_DSH_MCP_BINDING_DIR"]).is_relative_to(
            prepared.execution_root
        )
        assert prepared.skills_dirs[0] == (
            prepared.execution_root / "skill_mirrors" / "web_agent" / "0-live-skills"
        )
        assert (prepared.skills_dirs[0] / "planner" / "SKILL.md").read_text(
            encoding="utf-8"
        ) == expected_skill
    assert assets_module.LEARNING_LOOP_RULE not in (
        live.execution_root / "agent_prompt.txt"
    ).read_text(encoding="utf-8")
    for evaluation in (baseline, candidate):
        prompt = (evaluation.execution_root / "agent_prompt.txt").read_text(encoding="utf-8")
        assert assets_module.LEARNING_LOOP_RULE not in prompt
        assert assets_module.SELF_EVOLUTION_RULE not in prompt
        assert evaluation.control.origin == "evaluation"
        assert evaluation.control.learning_enabled is False

    candidate_marker = candidate.skills_dirs[0] / "candidate-still-in-use.txt"
    candidate_marker.write_text("keep", encoding="utf-8")
    # WorkBuddy sandbox (and some endpoint guards) deny agent-spawned python
    # processes from deleting directories inside the project tree (unlink works,
    # rmdir fails WinError 5 even on fresh empty dirs). The real console worker
    # path is unaffected; skip only when the probe proves that restriction.
    probe_dir = live.execution_root / "skill_mirrors" / ".rmtree-probe"
    probe_dir.mkdir(parents=True, exist_ok=True)
    try:
        probe_dir.rmdir()
    except PermissionError:
        pytest.skip("sandboxed session blocks project-tree directory removal; run in the user console")
    assets_module._enabled_skills_dirs(assets, live.execution_root)
    assert not live_marker.exists()
    assert candidate_marker.is_file()
    assert assets.skills_dirs == [live_root / "live-skills"]


@pytest.mark.asyncio
async def test_learning_run_attaches_private_meta_skill_and_scoped_mcp(tmp_path, monkeypatch):
    from deeptutor.testlab_backend.services import skill_evolution_service

    monkeypatch.setattr(assets_module, "RUNTIME_ROOT", tmp_path / "runtime")
    policy = AsyncMock(return_value=True)
    monkeypatch.setattr(skill_evolution_service, "learning_enabled", policy)
    root = tmp_path / "skills"
    root.mkdir()
    write_skill(root, "planner")
    assets = make_assets(
        tmp_path, biz_mcp_url=None, inherit_mcp_bindings=False, memory_ws_root=None,
    )
    original_sources = list(assets.skills_dirs)
    original_meta = (assets_module.SKILL_EVOLVER_SOURCE / "skill-evolver" / "SKILL.md").read_bytes()
    prepared = await prepare_runtime_config(assets, False, thread_id="learning-runner")
    rendered = await render_patch_yml_for_assets(
        assets, "learning-runner", prepared=prepared,
    )

    assert prepared.learning_active is True
    policy.assert_awaited_once_with("web_agent")
    assert assets.skills_dirs == original_sources
    assert (assets_module.SKILL_EVOLVER_SOURCE / "skill-evolver" / "SKILL.md").read_bytes() == original_meta
    assert len(prepared.skills_dirs) == 2
    meta_dir = prepared.skills_dirs[-1]
    assert meta_dir == prepared.execution_root / "skill_mirrors" / "web_agent" / "1-skills"
    assert (meta_dir / "skill-evolver" / "SKILL.md").is_file()
    assert (meta_dir / "skill-evolver" / "SKILL.md").read_bytes() == original_meta
    server = next(server for server in prepared.servers if server["name"] == "skill_evolver")
    assert (server["command"], server["args"]) == assets_module._tool_bridge_command([
        str(assets_module.SKILL_EVOLVER_TOOL_BRIDGE),
    ])
    assert server["transport"] == "stdio"
    assert {
        key: server["_runtime_env"][key]
        for key in (
            "TESTLAB_EVOLUTION_AGENT", "TESTLAB_EVOLUTION_GROUP",
            "TESTLAB_EVOLUTION_EXECUTION_ID",
        )
    } == {
        "TESTLAB_EVOLUTION_AGENT": "web_agent",
        "TESTLAB_EVOLUTION_GROUP": "web_mcp",
        "TESTLAB_EVOLUTION_EXECUTION_ID": prepared.execution_id,
    }
    patch_text = rendered.read_text(encoding="utf-8")
    assert "mcp-skill_evolver" in patch_text
    assert meta_dir.as_posix() in patch_text
    assert assets_module.SKILL_EVOLVER_SOURCE.as_posix() not in patch_text
    prompt = (prepared.execution_root / "agent_prompt.txt").read_text(encoding="utf-8")
    assert "mcp__skill_evolver__stage_skill_proposal" in prompt
    assert "禁止直接修改 live" in prompt
    assert "用 `edit_file` 更新对应 `/skills/*/SKILL.md`" not in prompt
    assert assets_module.SELF_EVOLUTION_RULE in prompt
    assert patch_text.count("customSkillDirs:") == 1
    with pytest.raises(ValueError, match="未知 Agent"):
        assets_module._skill_evolver_server("unknown_agent", prepared.execution_id)
    # 同一 execution 的源内容变更只影响后续镜像，不影响当前私有副本。
    private_copy = meta_dir / "skill-evolver" / "SKILL.md"
    assert private_copy != assets_module.SKILL_EVOLVER_SOURCE / "skill-evolver" / "SKILL.md"


@pytest.mark.asyncio
async def test_eval_variant_has_no_meta_skill_or_scoped_mcp(tmp_path, monkeypatch):
    from deeptutor.testlab_backend.services import skill_evolution_service

    monkeypatch.setattr(assets_module, "RUNTIME_ROOT", tmp_path / "runtime")
    policy = AsyncMock(side_effect=AssertionError("evaluation 不应读取学习策略"))
    monkeypatch.setattr(skill_evolution_service, "learning_enabled", policy)
    snapshot = tmp_path / "candidate" / "skills"
    snapshot.mkdir(parents=True)
    write_skill(snapshot, "planner")
    capability_lookup = AsyncMock(side_effect=AssertionError("无业务工具回放不得解析 CLI 能力"))
    monkeypatch.setattr(assets_module, "resolve_capability_view", capability_lookup)
    assets = make_assets(
        tmp_path, biz_mcp_url="http://127.0.0.1:8007/mcp", inherit_mcp_bindings=False,
        enable_playwright_mcp=True, shared_cli_apps=True,
        memory_ws_root=None, skills_dirs=[snapshot],
        extra_mcp_servers=[{
            "name": "external_fixture", "url": "http://127.0.0.1:65535/mcp",
        }],
    )
    control = DshRunControl(
        origin="evaluation", skill_variant="candidate", learning_enabled=True,
        use_business_tools=False, skills_snapshot_root=tmp_path / "candidate",
    )
    prepared = await prepare_runtime_config(
        assets, False, thread_id="eval", run_control=control,
    )
    rendered = await render_patch_yml_for_assets(assets, "eval", prepared=prepared)
    assert prepared.learning_active is False
    assert len(prepared.skills_dirs) == 1
    assert assets_module._list_skill_names(prepared.skills_dirs) == ["planner"]
    assert prepared.servers == []
    assert {server["name"] for server in prepared.servers}.isdisjoint({
        "testlab_biz", "playwright", "external_fixture", "skill_evolver", "testlab_platform",
    })
    assert not any(server["name"].startswith("cli_") for server in prepared.servers)
    assert "mcp-skill_evolver" not in rendered.read_text(encoding="utf-8")
    assert "mcp-testlab_biz" not in rendered.read_text(encoding="utf-8")
    assert "mcp-external_fixture" not in rendered.read_text(encoding="utf-8")
    policy.assert_not_awaited()
    capability_lookup.assert_not_awaited()


@pytest.mark.asyncio
async def test_learning_policy_failure_degrades_without_meta_or_capture(tmp_path, monkeypatch, caplog):
    from deeptutor.testlab_backend.services import skill_evolution_service

    monkeypatch.setattr(assets_module, "RUNTIME_ROOT", tmp_path / "runtime")
    monkeypatch.setattr(
        skill_evolution_service, "learning_enabled",
        AsyncMock(side_effect=RuntimeError("synthetic policy database failure")),
    )
    assets = make_assets(
        tmp_path, biz_mcp_url=None, inherit_mcp_bindings=False, memory_ws_root=None,
    )
    with caplog.at_level("WARNING", logger=assets_module.__name__):
        prepared = await prepare_runtime_config(assets, False, thread_id="policy-down")
    assert prepared.learning_active is False
    assert len(prepared.skills_dirs) == 0
    assert not any(server["name"] == "skill_evolver" for server in prepared.servers)
    assert "学习策略读取失败" in caplog.text
    assert "synthetic policy database failure" in caplog.text


@pytest.mark.asyncio
async def test_generic_runtime_restores_business_and_playwright_once(tmp_path):
    assets = make_assets(
        tmp_path, inherit_mcp_bindings=False, enable_playwright_mcp=True,
    )
    prepared = await prepare_runtime_config(assets, False)
    assert [s["name"] for s in prepared.servers] == ["testlab_platform", "testlab_biz", "playwright"]
    assert prepared.servers[1].get("transport") != "stdio"
    assert prepared.servers[1]["url"].endswith(":8007/mcp")


@pytest.mark.asyncio
async def test_stdio_env_is_isolated_per_server_without_parent_secrets(tmp_path, monkeypatch):
    import json
    import os
    import shutil
    import subprocess
    import sys

    runtime = tmp_path / "runtime"
    monkeypatch.setattr(assets_module, "RUNTIME_ROOT", runtime)
    monkeypatch.setattr(assets_module, "_bridge_environment", lambda: {"TESTLAB_FIXTURE_SECRET": "not-in-parent-env"})
    assets = make_assets(tmp_path)
    context = {"project_identifier": "PR-1", "project_id": "", "folder_id": "folder-1", "user_id": ""}
    prepared = await prepare_runtime_config(assets, False, context, "isolated-env")
    patch_path = await render_patch_yml_for_assets(
        assets, "isolated-env", runtime_context=context, prepared=prepared,
    )
    for server in prepared.servers:
        assert all(
            value == f"__testlabEnv({server['name']!r}, {name!r})"
            for name, value in server["_child_env_js"].items()
        )
        assert "TESTLAB_DSH_MCP_SERVER" not in server["_child_env_js"]
    assert not any("not-in-parent-env" in value for value in prepared.env.values())
    assert not any("TESTLAB_PROJECT_IDENTIFIER" in key for key in prepared.env)
    binding_dir = Path(prepared.env["TESTLAB_DSH_MCP_BINDING_DIR"])
    binding_paths = {
        name: binding_dir / f"{name}.json"
        for name in ("testlab_platform", "testlab_biz")
    }
    assert all(path.is_file() for path in binding_paths.values())
    assert len(set(binding_paths.values())) == 2
    binding_documents = {
        name: json.loads(path.read_text(encoding="utf-8"))
        for name, path in binding_paths.items()
    }
    assert binding_documents["testlab_biz"]["TESTLAB_AGENT_SLUG"] == "web_agent"

    class JsLoader(yaml.SafeLoader):
        pass
    JsLoader.add_constructor("tag:yaml.org,2002:js", lambda loader, node: loader.construct_scalar(node))
    patch_rows = yaml.load(patch_path.read_text(encoding="utf-8"), Loader=JsLoader)
    configs = {
        row["insert"][0]["id"]: row["insert"][0]["config"]
        for row in patch_rows
        if row.get("insert", [{}])[0].get("id", "").startswith("mcp-")
    }
    node = shutil.which("node")
    assert node, "真实 Node 预加载脚本验证需要运行时已有的 Node"
    for server_name, expected_agent, expected_project in (
        ("testlab_platform", "web_agent", ""),
        ("testlab_biz", "web_agent", "PR-1"),
    ):
        env = {
            "PATH": str(Path(node).parent),
            "TEMP": str(tmp_path), "TMP": str(tmp_path), "TMPDIR": str(tmp_path),
            "TESTLAB_DSH_MCP_CONFIG": prepared.config_signature,
            # A single ambient environment serves every concurrently loaded plugin.
            "TestlabDshMcpBindingDir": str(binding_dir),
        }
        if sys.platform == "win32":
            env.update({
                key: value for key, value in os.environ.items()
                if key.upper() in ("SYSTEMROOT", "COMSPEC", "APPDATA", "LOCALAPPDATA")
            })
        expression = (
            f'globalThis.__testlabEnv("{server_name}", "TESTLAB_AGENT_SLUG") === "{expected_agent}" '
            f'&& globalThis.__testlabEnv("{server_name}", "TESTLAB_PROJECT_IDENTIFIER") === "{expected_project}"'
        )
        assert prepared.config_signature
        result = subprocess.run(
            [node, "--require", str(patch_path.parent / "mcp-env.cjs"),
             "--eval", f'if (!({expression})) process.exit(11)'],
            env=env, capture_output=True, text=True, encoding="utf-8", check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == ""
        marker = configs[f"mcp-{server_name}"]["env"][
            "TESTLAB_AGENT_SLUG" if server_name == "testlab_biz" else "TESTLAB_MEMORY_FILE"
        ]
        assert isinstance(marker, str) and marker.startswith("__testlabEnv('" + server_name + "'")
    both_services = (
        'const platform = globalThis.__testlabEnv("testlab_platform", "TESTLAB_FIXTURE_SECRET");'
        'const business = globalThis.__testlabEnv("testlab_biz", "TESTLAB_MEMORY_FILE");'
        'if (platform !== "" || business !== "") process.exit(12)'
    )
    result = subprocess.run(
        [node, "--require", str(patch_path.parent / "mcp-env.cjs"), "--eval", both_services],
        env=env, capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert result.returncode == 0, result.stderr
    binding_paths["testlab_biz"].write_text(json.dumps({
        "__signature": prepared.config_signature, "__server": "wrong_service",
    }), encoding="utf-8")
    result = subprocess.run(
        [node, "--require", str(patch_path.parent / "mcp-env.cjs"), "--eval",
         "globalThis.__testlabEnv('testlab_biz', 'TESTLAB_AGENT_SLUG')"],
        env=env, capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert result.returncode != 0
    assert "binding does not belong to testlab_biz" in result.stderr
    result = subprocess.run(
        [node, "--require", str(patch_path.parent / "mcp-env.cjs"), "--eval",
         "globalThis.__testlabEnv('../testlab_biz', 'TESTLAB_AGENT_SLUG')"],
        env=env, capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert result.returncode != 0
    assert "invalid service or variable name" in result.stderr


def test_stdio_preload_selects_each_server_without_ambient_marker(tmp_path, monkeypatch):
    """Real concurrent plugin imports cannot share a per-child service marker."""
    import json
    import os
    import shutil
    import subprocess
    import sys

    monkeypatch.setattr(assets_module, "RUNTIME_ROOT", tmp_path / "runtime")
    server = {
        "name": "testlab_biz", "transport": "stdio", "command": "fixture",
        "_runtime_env": {"TESTLAB_FIXTURE_SECRET": "not-in-parent-env"},
    }
    parent, signature = assets_module._isolate_server_environments([server])
    assert "TESTLAB_DSH_MCP_SERVER" not in parent
    env_config = _mcp_entry(server)["insert"][0]["config"]["env"]
    marker = env_config["TESTLAB_FIXTURE_SECRET"]
    assert isinstance(marker, assets_module._JsExpression)
    assert marker == "__testlabEnv('testlab_biz', 'TESTLAB_FIXTURE_SECRET')"
    assert "TESTLAB_DSH_MCP_SERVER" not in env_config
    node = shutil.which("node")
    assert node
    preloader = tmp_path / "mcp-env.cjs"
    preloader.write_text(assets_module._mcp_env_preload_script(), encoding="utf-8")
    env = {
        "PATH": str(Path(node).parent),
        "TESTLAB_DSH_MCP_CONFIG": signature,
        "TESTLAB_DSH_MCP_BINDING_DIR": parent["TESTLAB_DSH_MCP_BINDING_DIR"],
        "TEMP": str(tmp_path), "TMP": str(tmp_path), "TMPDIR": str(tmp_path),
    }
    if sys.platform == "win32":
        env.update({
            key: value for key, value in os.environ.items()
            if key.upper() in ("SYSTEMROOT", "COMSPEC", "APPDATA", "LOCALAPPDATA")
        })
    result = subprocess.run(
        [node, "--require", str(preloader), "--eval",
         "process.stdout.write(globalThis.__testlabEnv('testlab_biz', 'TESTLAB_FIXTURE_SECRET'))"],
        env=env, capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "not-in-parent-env"
    assert "not-in-parent-env" not in json.dumps(parent)


def test_stdio_bindings_ignore_stale_worker_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(assets_module, "RUNTIME_ROOT", tmp_path / "runtime")
    monkeypatch.setenv("TESTLAB_DSH_MCPENV_fixture", r"D:\worker\stale.json")
    monkeypatch.setenv("TESTLAB_DSH_MCP_CONFIG", "stale-signature")
    servers = [{
        "name": "fixture", "transport": "stdio", "command": "fixture",
        "_runtime_env": {"TESTLAB_FIXTURE": "fresh-value"},
    }]
    parent, signature = assets_module._isolate_server_environments(servers)
    binding = Path(parent["TESTLAB_DSH_MCP_BINDING_DIR"]) / "fixture.json"
    assert binding != Path(r"D:\worker\stale.json")
    import json
    document = json.loads(binding.read_text(encoding="utf-8"))
    assert document["__signature"] == signature != "stale-signature"
    assert document["__server"] == "fixture"
    assert document["TESTLAB_FIXTURE"] == "fresh-value"
    assert binding.parent.name not in ("", "env-files")
    assert servers[0]["_child_env_js"] == {
        "TESTLAB_FIXTURE": "__testlabEnv('fixture', 'TESTLAB_FIXTURE')"
    }


def test_dynamic_binding_does_not_accumulate_original_server(tmp_path):
    assets = make_assets(tmp_path)
    bound = SimpleNamespace(
        slug="playwright", transport="streamable_http", url="http://127.0.0.1:8931/mcp",
        command=None, args=[], env={}, headers={}, tool_timeout_seconds=120,
        enabled_tools=[], disabled_tools=[],
    )
    with patch("deeptutor.testlab_backend.agents.tools.mcp_plugins.get_bound_mcp_servers", new=AsyncMock(return_value=[bound])), patch("deeptutor.testlab_backend.agents.tools.mcp_plugins._maybe_self_heal", new=AsyncMock()):
        first, _ = __import__("asyncio").run(resolve_bound_mcp_assets(assets))
        second, _ = __import__("asyncio").run(resolve_bound_mcp_assets(first))
    assert len(assets.extra_mcp_servers) == 0
    assert [s["name"] for s in second.extra_mcp_servers] == ["playwright"]
    # 与 _base_registry_servers 的真实 SimpleNamespace 一致：没有 cwd 属性。
    assert second.extra_mcp_servers[0]["cwd"] == str(assets_module.REPO_ROOT)
    first.extra_mcp_servers[0]["headers"]["x-test"] = "changed"
    assert "x-test" not in second.extra_mcp_servers[0]["headers"]


def test_playwright_binding_is_run_owned_and_keeps_other_bindings_shared():
    server = assets_module._isolated_playwright_server({
        "transport": "streamable_http", "command": "npx",
        "args": ["-y", "@playwright/mcp@latest", "--port", "8931", "--headless"],
        "url": "http://127.0.0.1:8931/mcp", "env": {},
    })
    assert server["transport"] == "stdio"
    assert server["args"] == ["-y", "@playwright/mcp@latest", "--headless", "--isolated", "--ignore-https-errors", *( ["--no-sandbox"] if assets_module.os.name == "nt" else [] )]
    untouched = {"transport": "streamable_http", "url": "http://127.0.0.1:9000/mcp"}
    assert assets_module._isolated_playwright_server(untouched) is untouched
    pinned = assets_module._isolated_playwright_server({
        "transport": "streamable_http", "command": "D:/Node.js/node.exe",
        "args": ["D:/repo/data/mcp-bin/playwright/node_modules/@playwright/mcp/cli.js", "--port", "8931"],
        "url": "http://127.0.0.1:8931/mcp",
    })
    assert pinned["command"] == "D:/Node.js/node.exe"
    assert pinned["args"][0].endswith("/@playwright/mcp/cli.js")
    with pytest.raises(ValueError):
        assets_module._isolated_playwright_server({
            "transport": "streamable_http", "command": "npx", "url": "http://127.0.0.1:8931/mcp",
            "args": ["@playwright/mcp@latest", "--user-data-dir", "C:/Chrome"],
        })


@pytest.mark.asyncio
async def test_browser_secret_file_is_run_owned_and_uses_native_aliases(tmp_path, monkeypatch):
    from contextlib import asynccontextmanager
    import json
    import os

    monkeypatch.setattr(assets_module, "RUNTIME_ROOT", tmp_path / "runtime")
    project_id = UUID("22222222-2222-2222-2222-222222222222")
    original = "synthetic-only-\nsecond-line-\\\"'"
    dataset = SimpleNamespace(content=json.dumps([
        {"username": "ignored-row", "password": "not-selected"},
        {"username": "fixture-user", "password": original,
         "nested": {"token": "unused-in-browser-selection"}},
    ]))

    class FakeDB:
        def __init__(self):
            self.queries = 0

        async def execute(self, _query):
            self.queries += 1
            return SimpleNamespace(scalar_one_or_none=lambda: (
                SimpleNamespace(id=project_id) if self.queries == 1 else dataset
            ))

    @asynccontextmanager
    async def test_sessions():
        yield FakeDB()

    monkeypatch.setattr("deeptutor.testlab_backend.config.database.async_session_factory", test_sessions)
    assets = make_assets(
        tmp_path, biz_mcp_url=None, inherit_mcp_bindings=False,
        extra_mcp_servers=[{
            "name": "browserskill", "transport": "stdio", "command": "bsk", "args": ["mcp"],
            "_runtime_env": {"PLAYWRIGHT_BROWSER": "chromium"},
        }],
    )
    context = {"project_identifier": "PR-1", "browser_auth_dataset": "fixture-accounts",
               "browser_auth_row": "1"}
    prepared = await prepare_runtime_config(assets, False, context, "safe-thread")
    bsk = next(server for server in prepared.servers if server["name"] == "browserskill")
    assert bsk["_runtime_env"].keys() == {"PLAYWRIGHT_BROWSER", "PLAYWRIGHT_MCP_SECRETS_FILE"}
    assert original not in json.dumps(prepared.env)
    assert original not in (bsk["_runtime_env"]["PLAYWRIGHT_MCP_SECRETS_FILE"])
    path = assets_module.browser_secret_file_for_cleanup(
        assets_module.RUNTIME_ROOT / "safe-thread",
        prepared.__dict__[assets_module._BROWSER_PRIVATE_GENERATION],
        bsk["_runtime_env"]["PLAYWRIGHT_MCP_SECRETS_FILE"],
    )
    assert path.is_file()
    parsed = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        name, value = line.split("=", 1)
        parsed[name] = json.loads(value)
    assert parsed == {"TESTLAB_DATA_USERNAME": "fixture-user", "TESTLAB_DATA_PASSWORD": original}
    assert "not-selected" not in path.read_text(encoding="utf-8")
    assert "TESTLAB_DATA_PASSWORD" not in prepared.env
    assert assets_module._mcp_entry(bsk)["insert"][0]["config"]["env"] == {
        "PLAYWRIGHT_BROWSER": "__testlabEnv('browserskill', 'PLAYWRIGHT_BROWSER')",
        "PLAYWRIGHT_MCP_SECRETS_FILE": "__testlabEnv('browserskill', 'PLAYWRIGHT_MCP_SECRETS_FILE')",
    }
    if os.name == "nt":
        assert assets_module._windows_secret_acl_principals(path)
        assert _windows_user_sid_has_explicit_grant(str(path))
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    assets_module.cleanup_browser_secret_files(assets_module.RUNTIME_ROOT / "safe-thread", prepared)
    assert not path.exists()
    for unsafe in ("", "relative.env", str(tmp_path / "other.env")):
        with pytest.raises(RuntimeError):
            assets_module.browser_secret_file_for_cleanup(
                assets_module.RUNTIME_ROOT / "safe-thread",
                prepared.__dict__[assets_module._BROWSER_PRIVATE_GENERATION], unsafe,
            )


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_phase", ["prepare", "render", "execute", "cancel"])
async def test_browser_secret_is_removed_when_any_run_phase_fails(tmp_path, monkeypatch, failure_phase):
    from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_graph as driver

    runtime = tmp_path / "runtime"
    monkeypatch.setattr(assets_module, "RUNTIME_ROOT", runtime)
    monkeypatch.setattr(driver, "_REPO_ROOT", tmp_path)
    monkeypatch.setattr(driver, "runtime_dir_for", lambda _thread_id: runtime / "safe-thread")
    generation = "a" * 32
    private = runtime / "safe-thread" / ".private" / generation
    private.mkdir(parents=True)
    secret = private / "playwright-secrets.env"
    secret.write_text("synthetic-only", encoding="utf-8")
    marker = runtime / "safe-thread" / "preserve-evidence.json"
    marker.write_text("keep", encoding="utf-8")
    prepared = assets_module.PreparedRuntime([{
        "name": "browserskill", "transport": "stdio", "command": "bsk", "args": ["mcp"],
        "_runtime_env": {"PLAYWRIGHT_MCP_SECRETS_FILE": str(secret)},
    }], {})
    prepared.__dict__[assets_module._BROWSER_PRIVATE_GENERATION] = generation
    local_assets = make_assets(tmp_path)
    monkeypatch.setattr(driver, "resolve_bound_mcp_assets", AsyncMock(return_value=(local_assets, False)))
    monkeypatch.setattr(driver, "scope_memory_workspace", AsyncMock(return_value=local_assets))
    if failure_phase != "prepare":
        monkeypatch.setattr(driver, "prepare_runtime_config", AsyncMock(return_value=prepared))
    if failure_phase == "prepare":
        monkeypatch.setattr(driver, "prepare_runtime_config", AsyncMock(side_effect=RuntimeError("synthetic prepare failure")))
        # The preparation function's own regression below tests a failure after
        # a real binding has been registered but before it returns PreparedRuntime.
        secret.unlink()
    elif failure_phase == "render":
        monkeypatch.setattr(driver, "render_patch_yml_for_assets", AsyncMock(side_effect=RuntimeError("synthetic render failure")))
    else:
        monkeypatch.setattr(driver, "render_patch_yml_for_assets", AsyncMock(return_value=runtime / "safe-thread" / "cordis.patch.yml"))
        monkeypatch.setattr(driver, "runtime_dir_for", lambda _thread_id: runtime / "safe-thread")
        monkeypatch.setattr(driver, "_get_session_id", lambda _thread_id: None)
        monkeypatch.setattr(driver, "build_runtime_env_for_assets", AsyncMock(return_value={}))
        class StubExecutor:
            def __init__(self, config):
                self.sensitive_values = ()

            def protect_browser_secrets(self, values):
                self.sensitive_values = values

            async def stream_chat(self, *args, **kwargs):
                if failure_phase == "execute":
                    raise RuntimeError("synthetic execute failure")
                yield assets_module.SimpleNamespace(session_id="", type="text", text="first")
                raise asyncio.CancelledError()
        monkeypatch.setattr(driver, "DshWebAgentExecutor", StubExecutor)
    cleanup_calls = []
    if failure_phase != "prepare":
        assert driver.cleanup_browser_secret_files.__module__ == assets_module.__name__
    original_cleanup = driver.cleanup_browser_secret_files

    def record_cleanup(runtime_dir, instance):
        cleanup_calls.append((runtime_dir, instance))
        return original_cleanup(runtime_dir, instance)

    monkeypatch.setattr(driver, "cleanup_browser_secret_files", record_cleanup)
    config = {"configurable": {"thread_id": "safe-thread"}}
    if failure_phase == "execute":
        # Stream failures surface as a structured handoff AIMessage rather than
        # crashing the run; the run-private secret must still be disposed first.
        result = await driver._dsh_runner_node({"messages": [HumanMessage(content="go")]}, config)
        message = result["messages"][-1]
        assert "synthetic execute failure" in message.content
        assert message.additional_kwargs["dsh_meta"]["dsh_error"]
    else:
        with pytest.raises((RuntimeError, asyncio.CancelledError, AssertionError)):
            await driver._dsh_runner_node({"messages": [HumanMessage(content="go")]}, config)

    assert cleanup_calls, "异常阶段必须经过运行专属凭据清理"

    if failure_phase != "prepare":
        assert any(call_instance is not None and call_instance.servers[0]["_runtime_env"]["PLAYWRIGHT_MCP_SECRETS_FILE"] == str(secret)
                   for _, call_instance in cleanup_calls), "清理必须获得本次运行注册的私有文件路径"
        assert any(directory == runtime / "safe-thread" for directory, _ in cleanup_calls)
    assert not secret.exists()
    assert marker.read_text(encoding="utf-8") == "keep"


@pytest.mark.asyncio
async def test_prepare_removes_a_registered_browser_secret_after_later_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(assets_module, "RUNTIME_ROOT", tmp_path / "runtime")
    generation = "b" * 32
    path = assets_module.RUNTIME_ROOT / "safe-thread" / ".private" / generation / "playwright-secrets.env"
    path.parent.mkdir(parents=True)
    path.write_text("synthetic-only", encoding="utf-8")
    async def binding(_context, _thread, generation, prepared):
        assets_module.register_browser_secret_file(prepared, str(path))
        return {"PLAYWRIGHT_MCP_SECRETS_FILE": str(path)}, ()
    monkeypatch.setattr(assets_module, "_browser_secret_bindings", binding)
    monkeypatch.setattr("uuid.uuid4", lambda: SimpleNamespace(hex=generation))
    original = make_assets(
        tmp_path, biz_mcp_url=None, inherit_mcp_bindings=False,
        extra_mcp_servers=[{
            "name": "browserskill", "transport": "stdio", "command": "bsk", "args": ["mcp"],
        }, {"name": "browserskill", "transport": "stdio", "command": "duplicate", "args": ["mcp"]}],
    )
    with pytest.raises(ValueError, match="重复"):
        await prepare_runtime_config(original, False, {
            "project_identifier": "PR-1", "browser_auth_dataset": "fixture",
        }, "safe-thread")
    assert not path.exists()


@pytest.mark.asyncio
async def test_browser_secret_cleanup_is_scoped_to_its_preparation_generation(tmp_path, monkeypatch):
    generations = iter(("c" * 32, "d" * 32))
    import uuid as uuid_module
    original_uuid4 = uuid_module.uuid4

    def fixture_uuid():
        return SimpleNamespace(hex=next(generations, original_uuid4().hex))

    monkeypatch.setattr("uuid.uuid4", fixture_uuid)
    monkeypatch.setattr(assets_module, "RUNTIME_ROOT", tmp_path / "runtime")

    async def binding(_context, _thread, generation, _prepared):
        path = assets_module.RUNTIME_ROOT / "safe-thread" / ".private" / generation / "playwright-secrets.env"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("synthetic-only", encoding="utf-8")
        return {"PLAYWRIGHT_MCP_SECRETS_FILE": str(path)}, ("synthetic-only",)

    monkeypatch.setattr(assets_module, "_browser_secret_bindings", binding)
    local_assets = make_assets(
        tmp_path, biz_mcp_url=None, inherit_mcp_bindings=False, memory_ws_root=None,
        extra_mcp_servers=[{"name": "browserskill", "transport": "stdio", "command": "bsk", "args": ["mcp"]}],
    )
    context = {"project_identifier": "PR-1", "browser_auth_dataset": "synthetic-dataset"}
    first = await prepare_runtime_config(local_assets, False, context, "safe-thread")
    second = await prepare_runtime_config(local_assets, False, context, "safe-thread")
    runtime_dir = assets_module.RUNTIME_ROOT / "safe-thread"
    first_browser = next(server for server in first.servers if server["name"] == "browserskill")
    second_browser = next(server for server in second.servers if server["name"] == "browserskill")
    first_path = Path(first_browser["_runtime_env"]["PLAYWRIGHT_MCP_SECRETS_FILE"])
    second_path = Path(second_browser["_runtime_env"]["PLAYWRIGHT_MCP_SECRETS_FILE"])
    assert first_path != second_path
    assets_module.cleanup_browser_secret_files(runtime_dir, first)
    assert not first_path.exists()
    assert second_path.is_file()
    with pytest.raises(RuntimeError, match="不属于本次运行代次"):
        assets_module.browser_secret_file_for_cleanup(
            runtime_dir, first.__dict__[assets_module._BROWSER_PRIVATE_GENERATION], str(second_path),
        )
    assets_module.cleanup_browser_secret_files(runtime_dir, second)
    assert not second_path.exists()


@pytest.mark.skipif(os.name != "nt", reason="仅验证 Windows 原生 DACL 语义")
def test_windows_acl_rejects_general_read_and_inherited_grants(tmp_path, monkeypatch):
    sid = assets_module._current_windows_sid()
    direct_read_write = (sid, False, 0x120116)
    admin_full = ("S-1-5-32-544", False, 0x1F01FF)
    monkeypatch.setattr(assets_module, "_windows_secret_acl_principals", lambda _path: [direct_read_write, admin_full])
    assert assets_module._windows_secret_acl_is_restricted(tmp_path / "secret.env") is True
    for broad in ("S-1-1-0", "S-1-5-32-545", "S-1-5-11"):
        monkeypatch.setattr(assets_module, "_windows_secret_acl_principals", lambda _path, broad=broad: [
            direct_read_write, admin_full, (broad, False, 0x00020080),
        ])
        assert assets_module._windows_secret_acl_is_restricted(tmp_path / "secret.env") is False
    monkeypatch.setattr(assets_module, "_windows_secret_acl_principals", lambda _path: [direct_read_write, ("S-1-5-32-544", True, 0x1F01FF)])
    assert assets_module._windows_secret_acl_is_restricted(tmp_path / "secret.env") is False
    monkeypatch.setattr(assets_module, "_windows_secret_acl_principals", lambda _path: [(sid, False, 0x1F01FF)])
    assert assets_module._windows_secret_acl_is_restricted(tmp_path / "secret.env") is True
    monkeypatch.setattr(assets_module, "_windows_secret_acl_principals", lambda _path: [])
    assert assets_module._windows_secret_acl_is_restricted(tmp_path / "secret.env") is False


@pytest.mark.asyncio
async def test_browser_secret_write_failure_removes_only_new_private_file(tmp_path, monkeypatch):
    monkeypatch.setattr(assets_module, "RUNTIME_ROOT", tmp_path / "runtime")
    async def fail_during_write(*_args, **_kwargs):
        path = assets_module.RUNTIME_ROOT / "safe-thread" / ".private" / ("a" * 32) / "playwright-secrets.env"
        path.touch(exist_ok=True)
        raise OSError("synthetic write failure")
    monkeypatch.setattr(assets_module, "_browser_secret_bindings", fail_during_write)
    monkeypatch.setattr("uuid.uuid4", lambda: SimpleNamespace(hex="a" * 32))
    local_assets = make_assets(tmp_path, biz_mcp_url=None, inherit_mcp_bindings=False,
        extra_mcp_servers=[{"name": "browserskill", "transport": "stdio", "command": "bsk", "args": ["mcp"]}])
    with pytest.raises(OSError, match="write failure"):
        await prepare_runtime_config(local_assets, False, {"project_identifier": "PR-1", "browser_auth_dataset": "synthetic"}, "safe-thread")
    path = assets_module.RUNTIME_ROOT / "safe-thread" / ".private" / ("a" * 32) / "playwright-secrets.env"
    assert not path.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows 专用权限命令失败回归")
def test_native_acl_command_failure_removes_private_file(tmp_path, monkeypatch):
    path = tmp_path / "playwright-secrets.env"
    path.touch()
    class Failed:
        returncode = 1
        stdout = b""
        stderr = b""

    import subprocess
    real_run = subprocess.run

    def fake_run(command, *args, **kwargs):
        # Only fail the two native account/ACL commands. The host sandbox may
        # subprocess its own delete guard during the asserted file cleanup.
        if str(command[0]).lower() in {"whoami", "whoami.exe", "icacls", "icacls.exe"}:
            return Failed()
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr("subprocess.run", fake_run)
    with pytest.raises(RuntimeError, match="访问权限"):
        assets_module._restrict_windows_secret_file(path)
    assert not path.exists()


def test_browser_secret_cleanup_rejects_symlink(tmp_path):
    runtime_dir = tmp_path / "safe-thread"
    private = runtime_dir / ".private" / ("e" * 32)
    private.mkdir(parents=True)
    path = private / "playwright-secrets.env"
    path.write_text("synthetic-only", encoding="utf-8")
    target = tmp_path / "external.env"
    target.write_text("synthetic-only", encoding="utf-8")
    try:
        path.unlink()
        path.symlink_to(target)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"当前系统未提供文件符号链接权限: {type(exc).__name__}")
    with pytest.raises(RuntimeError, match="符号链接"):
        assets_module.browser_secret_file_for_cleanup(runtime_dir, "e" * 32, str(path))
    assert target.is_file()


def test_public_dataset_masks_nested_secrets_and_preserves_plaintext_boundary():
    from deeptutor.testlab_backend.agents.base.dataset_tools import public_dataset_content
    import json

    raw = json.dumps([{
        "username": "synthetic-user",
        "nested": {"password": "synthetic-password", "token": "synthetic-token",
                   "authorization": "synthetic-authorization", "api_key": "synthetic-key"},
        "rows": [{"passwd": "synthetic-passwd"}],
    }])
    public, masked = public_dataset_content(raw, "table")
    parsed = json.loads(public)
    assert masked is True
    assert parsed[0]["nested"] == {
        "password": "TESTLAB_DATA_PASSWORD", "token": "TESTLAB_DATA_TOKEN",
        "authorization": "TESTLAB_DATA_AUTHORIZATION", "api_key": "TESTLAB_DATA_API_KEY",
    }
    assert parsed[0]["rows"][0]["passwd"] == "TESTLAB_DATA_PASSWORD"
    assert "synthetic-password" not in public
    unchanged = '{"username":"synthetic-user","count":1}'
    assert public_dataset_content(unchanged, "table") == (unchanged, False)
    for non_json in ("", "not-json password=synthetic-password", None, '"text"'):
        assert public_dataset_content(non_json, "text") == (non_json, False)


@pytest.mark.asyncio
async def test_web_read_dataset_masks_before_truncation(monkeypatch):
    from contextlib import asynccontextmanager
    import json
    from deeptutor.testlab_backend.agents.base import dataset_tools

    padding = "x" * dataset_tools._READ_LIMIT
    dataset = SimpleNamespace(
        name="synthetic-accounts", kind="table", row_count=1, source_filename=None,
        content=json.dumps([{"username": padding, "password": "synthetic-password"}]),
    )
    project = SimpleNamespace(id=UUID("22222222-2222-2222-2222-222222222222"))

    class FakeDB:
        def __init__(self):
            self.queries = 0

        async def execute(self, _query):
            self.queries += 1
            row = project if self.queries == 1 else dataset
            return SimpleNamespace(scalar_one_or_none=lambda: row)

    async def test_db():
        yield FakeDB()

    monkeypatch.setattr(dataset_tools, "get_db", test_db)
    read_dataset = dataset_tools.make_dataset_tools("web")[1]
    result = json.loads(await read_dataset.coroutine("PR-1", "synthetic-accounts"))
    assert result["success"] is True
    assert result["credentials_masked"] is True
    assert result["truncated"] is True
    assert len(result["content"]) == dataset_tools._READ_LIMIT
    assert "synthetic-password" not in result["content"]
    # Full masking precedes the display bound, which intentionally need not be valid JSON.
    assert result["content"].count("TESTLAB_DATA_PASSWORD") == 0


@pytest.mark.asyncio
async def test_non_web_read_dataset_retains_established_content(monkeypatch):
    from contextlib import asynccontextmanager
    import json
    from deeptutor.testlab_backend.agents.base import dataset_tools

    content = '[{"password":"synthetic-only"}]'
    dataset = SimpleNamespace(name="synthetic-params", kind="table", row_count=1,
                              source_filename=None, content=content)
    project = SimpleNamespace(id=UUID("22222222-2222-2222-2222-222222222222"))

    class FakeDB:
        def __init__(self):
            self.queries = 0

        async def execute(self, _query):
            self.queries += 1
            return SimpleNamespace(scalar_one_or_none=lambda: project if self.queries == 1 else dataset)

    async def test_db():
        yield FakeDB()

    monkeypatch.setattr(dataset_tools, "get_db", test_db)
    read_dataset = dataset_tools.make_dataset_tools("api")[1]
    result = json.loads(await read_dataset.coroutine("PR-1", "synthetic-params"))
    assert result["content"] == content
    assert "credentials_masked" not in result


def test_builtin_rag_reloads_do_not_create_legacy_transport(monkeypatch):
    from deeptutor.services.mcp.config import MCPServerConfig
    from deeptutor.services.mcp.manager import MCPConnectionManager

    marker = MCPServerConfig(type="streamableHttp", url="http://127.0.0.1:8008/mcp", catalog_entry="testlab-builtin-rag")
    connect = AsyncMock()
    monkeypatch.setattr(MCPConnectionManager, "_connect", connect)
    asyncio.run(MCPConnectionManager()._sync_to_config(type("Cfg", (), {"servers": {"rag": marker}})()))
    connect.assert_not_awaited()


@pytest.mark.asyncio
async def test_worker_scope_reloads_actual_registry_and_preserves_explicit_cwd(tmp_path):
    from deeptutor.testlab_backend.agents.tools import mcp_plugins
    mcp_plugins._BINDINGS_CACHE.clear()
    mcp_plugins._BINDINGS_CACHE.clear()
    workers = await mcp_plugins.get_bound_mcp_servers("web_agent")
    assert any(server.slug == "playwright" for server in workers)
    assert not any(hasattr(server, "cwd") for server in workers)
    assets, enabled_rag = await resolve_bound_mcp_assets(make_assets(tmp_path))
    playwright = next(s for s in assets.extra_mcp_servers if s["name"] == "playwright")
    assert playwright["cwd"] == str(assets_module.REPO_ROOT)
    assert enabled_rag is any(server.slug == "rag" for server in workers)
    stdio = SimpleNamespace(
        slug="stdio-fixture", transport="stdio", url=None,
        command="fixture", args=[], env={}, cwd=str(tmp_path), headers={},
        tool_timeout_seconds=120, enabled_tools=[], disabled_tools=[],
    )
    with patch("deeptutor.testlab_backend.agents.tools.mcp_plugins.get_bound_mcp_servers", new=AsyncMock(return_value=[stdio])):
        scoped, _ = await resolve_bound_mcp_assets(make_assets(tmp_path))
    assert scoped.extra_mcp_servers[0]["cwd"] == str(tmp_path)


@pytest.mark.asyncio
async def test_non_web_stdio_registry_uses_its_own_original_tools(tmp_path, monkeypatch):
    imported = []
    # Original registry is sync; the test doubles follow that real contract.
    monkeypatch.setattr(assets_module, "load_original_tool_names", lambda slug: imported.append(slug) or {f"{slug}_tool"})
    monkeypatch.setattr(assets_module, "_original_tool_timeout_ms", lambda slug, names: 12345)
    server = assets_module._original_stdio_server(make_assets(tmp_path, agent_slug="api_agent"))
    assert server["args"][server["args"].index("--agent") + 1] == "api"
    assert server["enabled_tools"] == ["api_tool", "testlab_health"]
    assert server["timeout_ms"] == 12345
    assert imported == ["api"]


@pytest.mark.asyncio
async def test_bsk_dynamic_binding_forwards_default_env_and_disables_autostart(tmp_path, monkeypatch):
    # Environment projection is exercised without a real daemon or profile;
    # browser_execution's independent tests retain the fail-closed guards.
    monkeypatch.setattr(
        "deeptutor.testlab_backend.agents.web_mcp.browser_execution.ensure_headful_prerequisites",
        AsyncMock(),
    )
    monkeypatch.setattr(assets_module, "_bound_browserskill_server", lambda server, _context: {
        **server,
        "_runtime_env": {**server.get("_runtime_env", {}), "BSK_AUTO_START": "0"},
    })
    bound = SimpleNamespace(
        slug="browserskill", transport="stdio", command="fixture-bsk", args=["mcp"],
        env={}, url=None, headers={}, tool_timeout_seconds=120,
        enabled_tools=[], disabled_tools=[],
    )
    extra = [{
        "name": "browserskill", "transport": "stdio", "command": "fixture-bsk",
        "env": {"BSK_HOME": "C:\\private\\bsk", "BSK_AUTO_START": "1"},
    }]
    with patch("deeptutor.testlab_backend.agents.tools.mcp_plugins.get_bound_mcp_servers",
               new=AsyncMock(return_value=[bound])):
        resolved, _ = await resolve_bound_mcp_assets(make_assets(tmp_path,         extra_mcp_servers=extra), {"web_execution_mode": "headful"})
    server = resolved.extra_mcp_servers[0]
    assert set(server["_runtime_env"]) == {"BSK_HOME", "BSK_AUTO_START"}
    assert server["_runtime_env"]["BSK_HOME"] == "C:\\private\\bsk"
    assert server["_runtime_env"]["BSK_AUTO_START"] == "0"


@pytest.mark.asyncio
@pytest.mark.parametrize("slug", ["bsk", "browserskill"])
async def test_bsk_dynamic_registry_is_source_of_truth_without_static_duplicate(
    tmp_path, monkeypatch, slug
):
    from deeptutor.testlab_backend.agents.tools import mcp_plugins
    # This test verifies the environment contract, not actual Chrome allocation.
    # Other tests exercise the real daemon/profile fail-closed guards separately.
    monkeypatch.setattr(
        "deeptutor.testlab_backend.agents.web_mcp.browser_execution.ensure_headful_prerequisites",
        AsyncMock(),
    )
    monkeypatch.setattr(assets_module, "_bound_browserskill_server", lambda server, _context: {
        **server,
        "_runtime_env": {**server.get("_runtime_env", {}), "BSK_AUTO_START": "0"},
    })
    monkeypatch.setattr(mcp_plugins, "_BINDINGS_CACHE", {})
    monkeypatch.setattr(assets_module, "RUNTIME_ROOT", tmp_path / "runtime")
    config_path = tmp_path / "mcp.json"
    monkeypatch.setattr("deeptutor.services.mcp.config.mcp_config_path", lambda: config_path)
    config_path.write_text(__import__("json").dumps({"servers": {slug: {
        "type": "stdio", "command": "fixture-bsk", "args": ["mcp"],
        "agents": ["web_agent"], "enabled": True,
    }}}), encoding="utf-8")
    resolved, _ = await resolve_bound_mcp_assets(
        make_assets(tmp_path), {"web_execution_mode": "headful"}
    )
    server = resolved.extra_mcp_servers[0]
    env_name = f"TESTLAB_BOUND_{slug.upper()}_BSK_AUTO_START"
    assert server["_runtime_env"] == {"BSK_AUTO_START": "0"}
    prepared = await assets_module.prepare_runtime_config(resolved, False, thread_id="bsk-source")
    assert "_BINDING_META" not in prepared.env
    rendered = await assets_module.render_patch_yml_for_assets(
        resolved, "bsk-source", enable_rag=False, prepared=prepared,
    )
    text = rendered.read_text(encoding="utf-8")
    assert f"mcp-{slug}" in text
    assert env_name not in text
    bsk = next(server for server in prepared.servers if server["name"] == slug)
    assert bsk["_child_env_js"] == {
        "BSK_AUTO_START": f"__testlabEnv({slug!r}, 'BSK_AUTO_START')",
    }
    binding_dir = Path(prepared.env["TESTLAB_DSH_MCP_BINDING_DIR"])
    binding = __import__("json").loads((binding_dir / f"{slug}.json").read_text(encoding="utf-8"))
    assert binding["BSK_AUTO_START"] == "0"
    assert env_name not in binding

    # Run the exact generated JavaScript tag with the real Node preloader. The
    # service signature selects this binding; the child still reads BSK_AUTO_START.
    import json
    import os
    import shutil
    import subprocess
    import sys

    node = shutil.which("node")
    assert node, "BrowserSkill 环境投影验证需要已有的 Node 运行时"
    class JsLoader(yaml.SafeLoader):
        pass

    JsLoader.add_constructor(
        "tag:yaml.org,2002:js", lambda loader, node: loader.construct_scalar(node),
    )
    expression = next(
        row["insert"][0]["config"]["env"]["BSK_AUTO_START"]
        for row in yaml.load(rendered.read_text(encoding="utf-8"), Loader=JsLoader)
        if row.get("insert", [{}])[0].get("id") == f"mcp-{slug}"
    )
    env = {
        "PATH": str(Path(node).parent),
        "TEMP": str(tmp_path), "TMP": str(tmp_path), "TMPDIR": str(tmp_path),
        "TESTLAB_DSH_MCP_CONFIG": prepared.config_signature,
        "TESTLAB_DSH_MCP_BINDING_DIR": str(binding_dir),
    }
    if sys.platform == "win32":
        env.update({
            key: value for key, value in os.environ.items()
            if key.upper() in ("SYSTEMROOT", "COMSPEC", "APPDATA", "LOCALAPPDATA")
        })
    program = (
        f"const actual = ({expression});"
        "if (actual !== '0' || "
        f"globalThis.__testlabEnv({json.dumps(slug)}, 'BSK_AUTO_START') !== '0') "
        "process.exit(11); process.stdout.write(actual);"
    )
    result = subprocess.run(
        [node, "--require", str(rendered.parent / "mcp-env.cjs"), "--eval", program],
        env=env, capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "0"


def test_chat_frozen_skills_do_not_mix_live_or_duplicate_meta_skill(tmp_path, monkeypatch):
    import json

    from deeptutor.testlab_backend.agents.chat.agent import _chat_skills_section
    from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_generic as generic
    from deeptutor.testlab_backend.services import skill_registry

    live_base = tmp_path / "live-registry"
    live_chat = live_base / "chat"
    live_chat.mkdir(parents=True)
    write_skill(live_chat, "live-only")
    write_skill(live_chat, "skill-evolver")
    monkeypatch.setattr(skill_registry, "_SKILLS_BASE", live_base)

    # 无参数的 native chat 行为保持原样，包括不隐式跳过任何启用技能。
    live_section = _chat_skills_section()
    assert "live-only" in live_section
    assert "skill-evolver" in live_section
    assert "candidate-only" not in live_section

    snapshot_chat = tmp_path / "candidate-bundle" / "chat"
    snapshot_chat.mkdir(parents=True)
    write_skill(snapshot_chat, "candidate-only")
    write_skill(snapshot_chat, "skill-evolver")
    write_skill(snapshot_chat, "frozen-disabled")
    (snapshot_chat / ".skills-disabled.json").write_text(
        json.dumps({"disabled": ["frozen-disabled"]}), encoding="utf-8"
    )
    frozen_section = _chat_skills_section(
        snapshot_root=snapshot_chat, skip_names={"skill-evolver"},
    )
    assert "candidate-only" in frozen_section
    assert "live-only" not in frozen_section
    assert "skill-evolver" not in frozen_section
    assert "frozen-disabled" not in frozen_section
    assert _chat_skills_section(snapshot_root=tmp_path / "missing" / "chat") == ""

    chat_assets = make_assets(tmp_path, agent_slug="chat_agent", skills_dirs=[])
    loader = generic._scoped_prompt_loader(
        chat_assets, {}, False,
        DshRunControl(
            origin="evaluation", skill_variant="candidate", learning_enabled=False,
            skills_snapshot_root=tmp_path / "candidate-bundle",
        ),
    )
    assert loader() == "original prompt\n\n" + frozen_section
    with pytest.raises(ValueError, match="禁止回退 live"):
        generic._scoped_prompt_loader(
            chat_assets, {}, False, DshRunControl(skill_variant="candidate"),
        )


def test_current_live_prompt_is_source_for_generic_assets():
    from deeptutor.testlab_backend.agents.web_mcp import profile as original
    from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_generic as generic

    assets = generic._build_assets_for("web_agent")
    assert assets.base_prompt() == original.SYSTEM_PROMPT.strip()
    for slug, module in generic._ORIGINAL_MODULES.items():
        assets = generic._build_assets_for(slug)
        loader = generic._load_original_prompt(slug)
        assert loader() == __import__(
            f"deeptutor.testlab_backend.agents.{module}.profile", fromlist=["SYSTEM_PROMPT"]
        ).SYSTEM_PROMPT
        assert "create_web" not in str(assets.skills_dirs) or slug == "web_agent"


def test_named_scenario_workflow_is_ordered_and_requires_real_evidence():
    from deeptutor.testlab_backend.agents.web_mcp.profile import SYSTEM_PROMPT as prompt

    section = prompt.split("### 2️⃣ 按名称创建场景并生成测试", 1)[1].split("### 3️⃣", 1)[0]
    assert "这里的一个\"场景\"对应一个 **Web 子功能**" in section
    for phrase in (
        "查现状", "已有目标场景就复用", "test_data.precondition",
        "custom_config.precondition", "get_sub_function_details",
        "mcp__browserskill__bsk_*", "save_web_test_plan",
        "save_web_test_cases", "Python + Playwright（Python API）+ pytest + Allure",
        "save_web_test_script", "run_webtest_suite", "get_web_sub_function_artifacts",
    ):
        assert phrase in section
    assert "不得编造、硬编码或输出超级管理员账号密码" in section
    for phrase in (
        "不得接管其他 tab", "操作日常 Chrome",
    ):
        assert phrase in section
    assert "BrowserSkill 尚未接入本 agent 工具目录" not in section
    assert "复用已有的 **generator** skill 和平台 `backend/workspace/webtest` 框架" in section
    assert "不新建测试框架、不安装依赖" in section
    assert "不自己 shell 调 pytest" in section
    assert '所属功能使用"用户管理"' not in section


def test_generic_assets_use_live_prompts_and_original_capabilities():
    from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_generic as generic

    generic._ASSETS_REGISTRY.clear()
    for slug, module in generic._ORIGINAL_MODULES.items():
        assets = generic.get_assets(slug)
        assert assets.base_prompt() == __import__(
            f"deeptutor.testlab_backend.agents.{module}.profile", fromlist=["SYSTEM_PROMPT"]
        ).SYSTEM_PROMPT.strip()
        assert assets.prompt_base_file is None
        assert assets.inherit_mcp_bindings is True
        assert assets.enable_playwright_mcp is False
        assert assets.enable_tool_guards is (slug == "web_agent")
        assert assets.shared_cli_apps is True


def test_session_mapping_is_scoped_by_agent_and_survives_process_cache(tmp_path, monkeypatch):
    from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_generic as generic

    monkeypatch.setattr(generic, "_REPO_ROOT", tmp_path)
    generic._thread_to_session_by_slug.clear()
    generic._save_session_id("web_agent", "thread-1", "session-web")
    generic._save_session_id("api_agent", "thread-1", "session-api")
    generic._thread_to_session_by_slug.clear()
    assert generic._get_session_id("web_agent", "thread-1") == "session-web"
    assert generic._get_session_id("api_agent", "thread-1") == "session-api"
    assert generic._get_session_id("perf_agent", "thread-1") is None
    # Legacy ids are discoverable only from their existing capture event, not
    # silently rebound to a different execution directory or another agent.
    runtime = tmp_path / "data" / "dsh_runtime" / "legacy"
    execution = runtime / "executions" / "11111111-1111-4111-8111-111111111111"
    learning = execution / "learning"
    learning.mkdir(parents=True)
    (runtime / "session.json").write_text(
        '{"session_id":"legacy-web"}', encoding="utf-8"
    )
    (learning / "events.jsonl").write_text(__import__("json").dumps({
        "type": "session", "raw": {
            "type": "session", "sessionId": "legacy-web", "cwd": str(execution),
        },
    }) + "\n", encoding="utf-8")
    assert generic._get_session_id("web_agent", "legacy") == "legacy-web"
    assert generic._session_cwd("web_agent", "legacy") == execution
    # api_agent uses its own mapping filename and must not inherit Web's legacy
    # session id, even though the execution evidence is under the same thread.
    assert generic._get_session_id("api_agent", "legacy") is None
    assert generic._session_cwd("api_agent", "legacy") != execution
    for invalid in ("../outside", "a/b", "", "a..b"):
        with pytest.raises(ValueError):
            generic._runtime_dir(invalid)


@pytest.mark.parametrize("disabled", [False, 0, "false", "0", "No"])
def test_scoped_rag_keeps_explicit_tool_availability_and_selection(monkeypatch, disabled):
    from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_generic as generic
    from deeptutor.testlab_backend.agents.tools import mcp_plugins

    assert generic._scoped_rag_context("chat_agent", {}, False) == (False, {})
    monkeypatch.setattr(mcp_plugins, "_default_kb_name", lambda: "project-kb")
    for slug in ("api_agent", "chat_agent", "testcase_generator_agent"):
        enabled, context = generic._scoped_rag_context(slug, {}, True)
        assert enabled is True
        assert context["kb_name"] == "project-kb"
    for slug in ("web_agent", "perf_agent", "scheduler_agent"):
        assert generic._scoped_rag_context(slug, {}, True) == (False, {})
    assert generic._scoped_rag_context(
        "chat_agent", {"enable_rag": disabled, "kb_name": "other"}, True
    ) == (False, {"enable_rag": disabled, "kb_name": "other"})
    # An available MCP binding alone does not enable RAG for other original agents.
    assert generic._scoped_rag_context("web_agent", {}, True) == (False, {})


def test_run_context_normalizes_explicit_rag_switch_without_overriding_other_agents():
    from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_generic as generic

    context, _ = generic._run_context({"configurable": {"enable_rag": False}})
    assert context["enable_rag"] is False
    assert generic._scoped_rag_context("api_agent", context, True) == (False, context)
    context, _ = generic._run_context({"configurable": {"enable_rag": True, "kb_name": "chosen"}})
    assert generic._scoped_rag_context("api_agent", context, True) == (True, context)


def test_scoped_rag_without_an_available_kb_does_not_expose_the_tool(monkeypatch):
    from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_generic as generic
    from deeptutor.testlab_backend.agents.tools import mcp_plugins

    monkeypatch.setattr(mcp_plugins, "_default_kb_name", lambda: None)
    enabled, context = generic._scoped_rag_context("api_agent", {"kb_name": "kb_default"}, True)
    assert enabled is False
    assert context["kb_name"] == ""


@pytest.mark.asyncio
async def test_generic_runner_finishes_and_persists_same_agent_session(tmp_path, monkeypatch):
    from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_generic as generic
    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import DshEvent

    monkeypatch.setattr(generic, "_REPO_ROOT", tmp_path)
    monkeypatch.setattr(assets_module, "RUNTIME_ROOT", tmp_path / "runtime")
    monkeypatch.setattr(generic, "_ASSETS_REGISTRY", {})
    monkeypatch.setattr(generic, "_thread_to_session_by_slug", {})
    monkeypatch.setattr(generic, "resolve_bound_mcp_assets", AsyncMock(return_value=(make_assets(
        tmp_path, agent_slug="api_agent", biz_mcp_url=None,
        biz_mcp_server_name="testlab_api", memory_ws_root=None,
        inherit_mcp_bindings=True, enable_playwright_mcp=False,
    ), False)))
    captured = {}

    class StubExecutor:
        def __init__(self, config):
            captured["config"] = config
            captured.setdefault("session_cwds", []).append(config.cwd)
            captured.setdefault("execution_roots", []).append(config.dsh_patch.parent)
            self.config = config
            self.sensitive_values = ()

        def protect_browser_secrets(self, values):
            self.sensitive_values = tuple(values)

        async def stream_chat(self, text, session_id=None, extra_env=None):
            captured["session_id"] = session_id
            captured["extra_env"] = extra_env
            yield DshEvent(
                type="session", session_id="session-api-1",
                raw={"type": "session", "sessionId": "session-api-1", "cwd": str(self.config.cwd)},
            )
            yield DshEvent(type="final", text="done")

    monkeypatch.setattr(generic, "DshWebAgentExecutor", StubExecutor)
    runner = generic._make_runner_node("api_agent")
    config = {"configurable": {"thread_id": "thread-runner"}, "metadata": {}}
    first = await runner({"messages": [HumanMessage(content="go")]}, config)
    assert first["messages"][0].content == "done"
    assert first["messages"][0].additional_kwargs["dsh_meta"]["dsh_session_id"] == "session-api-1"
    assert captured["config"].dsh_home == generic.dsh_session_home("api_agent")
    assert captured["config"].dsh_home != generic.dsh_session_home("web_agent")
    session_cwd = captured["config"].cwd
    assert session_cwd == generic._runtime_dir("thread-runner") / "sessions" / "api_agent"
    execution_dir = captured["config"].dsh_patch.parent
    assert UUID(execution_dir.name).version == 4
    assert execution_dir.parent == assets_module.RUNTIME_ROOT / "thread-runner" / "executions"
    assert captured["config"].dsh_patch.parent == execution_dir
    assert captured["config"].preload_script == execution_dir / "mcp-env.cjs"
    assert captured["extra_env"]["TESTLAB_THREAD_ID"] == "thread-runner"
    assert (generic._runtime_dir("thread-runner") / "session-api_agent.json").is_file()
    generic._thread_to_session_by_slug.clear()
    await runner({"messages": [HumanMessage(content="again")]}, config)
    assert captured["session_id"] == "session-api-1"
    assert len(set(captured["execution_roots"])) == 2
    assert all(UUID(path.name).version == 4 for path in captured["execution_roots"])
    assert captured["session_cwds"] == [session_cwd, session_cwd]
    assert captured["config"].preload_script.parent == captured["config"].dsh_patch.parent
    assert generic._session_cwd("api_agent", "thread-runner") == session_cwd


@pytest.mark.asyncio
async def test_runner_control_scopes_web_and_api_session_and_workspace(tmp_path, monkeypatch):
    from deeptutor.testlab_backend.agents.web_mcp import (
        dsh_driver_generic as generic, dsh_driver_graph as graph,
    )
    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import DshEvent

    async def exercise(driver_kind):
        module = generic if driver_kind == "api_agent" else graph
        slug = driver_kind
        business_root = tmp_path / f"business-{driver_kind}"
        business_marker = business_root / "memories" / "AGENTS.md"
        business_marker.parent.mkdir(parents=True)
        business_marker.write_text("private business memory", encoding="utf-8")
        replay_workspace = tmp_path / f"fresh-workspace-{driver_kind}"
        replay_home = tmp_path / f"fresh-home-{driver_kind}"
        execution_root = (
            tmp_path / "runtime" / driver_kind / "executions" / f"execution-{driver_kind}"
        )
        assets = make_assets(
            tmp_path, agent_slug=slug, biz_mcp_url=None, inherit_mcp_bindings=False,
            memory_ws_root=business_root, skills_dirs=[],
        )
        prepared = assets_module.PreparedRuntime(
            [], {}, execution_id=f"execution-{driver_kind}", execution_root=execution_root,
            control=DshRunControl(
                origin="evaluation", learning_enabled=False,
                session_home=replay_home, workspace_root=replay_workspace,
            ),
        )
        scoped_assets = []

        async def record_scope(candidate, _context):
            scoped_assets.append(candidate)
            return candidate

        async def record_prepare(candidate, *_args, **kwargs):
            assert candidate.memory_ws_root == replay_workspace
            assert candidate.workspace_ws_root == replay_workspace
            assert kwargs["run_control"].session_home == replay_home
            return prepared

        monkeypatch.setattr(module, "resolve_bound_mcp_assets", AsyncMock(return_value=(assets, False)))
        monkeypatch.setattr(module, "scope_memory_workspace", record_scope)
        monkeypatch.setattr(module, "prepare_runtime_config", record_prepare)
        monkeypatch.setattr(
            module, "render_patch_yml_for_assets",
            AsyncMock(return_value=execution_root / "cordis.patch.yml"),
        )
        monkeypatch.setattr(module, "build_runtime_env_for_assets", AsyncMock(return_value={}))
        captured = {}

        class StubExecutor:
            def __init__(self, config):
                captured["config"] = config

            def protect_browser_secrets(self, _values):
                pass

            async def stream_chat(self, *_args, **_kwargs):
                yield DshEvent(type="final", text=f"done-{driver_kind}")

        monkeypatch.setattr(module, "DshWebAgentExecutor", StubExecutor)
        control = prepared.control
        thread_id = f"fresh-{driver_kind}"
        if driver_kind == "api_agent":
            monkeypatch.setattr(module, "_REPO_ROOT", tmp_path)
            runner = generic._make_runner_node(slug, run_control=control)
            output = await runner(
                {"messages": [HumanMessage(content="go")]},
                {"configurable": {
                    "thread_id": thread_id,
                    "session_home": str(tmp_path / "model-home"),
                    "workspace_root": str(tmp_path / "model-workspace"),
                }, "metadata": {
                    "session_home": str(tmp_path / "metadata-home"),
                    "workspace_root": str(tmp_path / "metadata-workspace"),
                }},
            )
        else:
            monkeypatch.setattr(
                module, "runtime_dir_for", lambda _thread_id: tmp_path / "runtime" / "web_agent",
            )
            graph._thread_to_session.clear()
            output = await graph._dsh_runner_node(
                {"messages": [HumanMessage(content="go")]},
                {"configurable": {"thread_id": thread_id}, "metadata": {
                    "session_home": str(tmp_path / "model-home"),
                    "workspace_root": str(tmp_path / "model-workspace"),
                }}, run_control=control,
            )
        assert captured["config"].dsh_home == replay_home
        assert captured["config"].dsh_patch.parent == execution_root
        assert captured["config"].preload_script == execution_root / "mcp-env.cjs"
        if driver_kind == "api_agent":
            assert captured["config"].cwd == generic._runtime_dir(thread_id) / "sessions" / slug
        else:
            assert captured["config"].cwd == tmp_path / "runtime" / "web_agent" / "sessions" / slug
        assert scoped_assets[0].memory_ws_root == business_root
        assert output["messages"][0].additional_kwargs["dsh_meta"]["execution_id"] == (
            f"execution-{driver_kind}"
        )
        assert business_marker.read_text(encoding="utf-8") == "private business memory"
        return output

    await exercise("api_agent")
    await exercise("web_agent")


def test_mcp_raw_name_compatibility_is_scoped_to_known_service_aliases():
    assert _raw_mcp_tool_names(
        "testlab_biz",
        [
            "run_webtest_suite",
            "web__run_webtest_suite",
            "testlab_biz__update_run_step_log",
            "mcp__testlab_biz__create_web_test",
        ],
        ("web",),
    ) == [
        "run_webtest_suite",
        "web__run_webtest_suite",
        "testlab_biz__update_run_step_log",
        "update_run_step_log",
        "mcp__testlab_biz__create_web_test",
        "testlab_biz__create_web_test",
        "create_web_test",
    ]
    # 其他服务不得套用 Web 的别名；规范化/截断的公开名也不能逆向还原。
    assert _raw_mcp_tool_names("other", ["web__run_webtest_suite"]) == ["web__run_webtest_suite"]
    assert _raw_mcp_tool_names("testlab_biz", ["mcp__testlab_biz__short_hash"]) != ["run_webtest_suite"]
    for invalid in ("", None, 7):
        with pytest.raises(ValueError, match="非空字符串"):
            _raw_mcp_tool_names("testlab_biz", [invalid])


@pytest.mark.asyncio
async def test_generated_patch_carries_raw_filters_and_web_guard_config(tmp_path, monkeypatch):
    monkeypatch.setattr(assets_module, "RUNTIME_ROOT", tmp_path / "runtime")
    source = {
        "name": "testlab_biz",
        "transport": "streamable-http",
        "url": "http://127.0.0.1:8007/mcp",
        "enabled_tools": ["mcp__testlab_biz__create_web_test"],
        "disabled_tools": ["web__create_web_test", "web__run_ssh_command"],
        "agent_slug": "web",
    }
    config = _mcp_entry(source)["insert"][0]["config"]
    assert "create_web_test" in config["enabledTools"]
    assert set(config["disabledTools"]) >= {"create_web_test", "run_ssh_command"}
    assets = make_assets(
        tmp_path, biz_mcp_url=None, enable_tool_guards=True,
        max_calls_per_turn=97,
        extra_mcp_servers=[{
            "name": "fixture", "transport": "streamable-http",
            "url": "http://127.0.0.1:65535/mcp",
        }],
    )
    prepared = await prepare_runtime_config(assets, False, thread_id="filter-patch")
    original = next(server for server in prepared.servers if server["name"] == "testlab_biz")
    # render 给每个 stdio 子进程补 _child_env_js；与生产路径一致，先渲染再取条目。
    patch_path = await render_patch_yml_for_assets(
        assets, "filter-patch", prepared=prepared,
    )
    patch_text = patch_path.read_text(encoding="utf-8")
    generated = _mcp_entry(original)["insert"][0]["config"]

    class JsLoader(yaml.SafeLoader):
        pass

    JsLoader.add_constructor("tag:yaml.org,2002:js", lambda loader, node: loader.construct_scalar(node))
    patch = yaml.load(patch_text, Loader=JsLoader)
    mcp_config = next(
        item["insert"][0]["config"]
        for item in patch if item.get("insert", [{}])[0].get("id") == "mcp-testlab_biz"
    )
    assert mcp_config["enabledTools"] == generated["enabledTools"]
    assert mcp_config["disabledTools"] == generated["disabledTools"]
    assert set(mcp_config["enabledTools"]) == assets_module.load_original_tool_names("web") | {"testlab_health"}
    assert next(
        item["insert"][0]["config"] for item in patch
        if item.get("insert", [{}])[0].get("id") == "testlab-tool-guard"
    ) == {"maxCallsPerTurn": 97}
    # tool-fs 现在是整颗 disable, 不再有 read/write/edit config (防止模型经 read_file 看 8931 配置)
    assert next(
        item for item in patch if item.get("id") == "tool-fs"
    )["disabled"] is True


def test_guard_total_call_limit_can_be_disabled_separately(tmp_path):
    assets = make_assets(tmp_path, max_calls_per_turn=-1)
    assert assets_module._guard_payload_for_assets(assets) == {"maxCallsPerTurn": -1}


def test_original_web_filters_use_raw_registry_names_and_disable_wins(tmp_path, monkeypatch):
    monkeypatch.setattr(
        assets_module, "load_original_tool_names",
        lambda slug: {"run_webtest_suite", "run_ssh_command"},
    )
    assets = make_assets(
        tmp_path,
        biz_mcp_enabled_tools=["web__run_webtest_suite", "testlab_biz__run_ssh_command"],
        biz_mcp_disabled_tools=["mcp__testlab_biz__run_ssh_command"],
    )
    allowed, filters = assets_module._original_tool_filters("web", assets)
    assert allowed == ["run_webtest_suite"]
    assert filters["enabled"] == ["run_webtest_suite", "testlab_health"]
    assert "mcp__testlab_biz__run_ssh_command" in filters["disabled"]


@pytest.mark.asyncio
async def test_memory_scope_resolves_ui_identifier_without_sharing_memory(tmp_path, monkeypatch):
    from contextlib import asynccontextmanager

    assets = make_assets(tmp_path)
    user_id = UUID("11111111-1111-1111-1111-111111111111")
    project_id = UUID("22222222-2222-2222-2222-222222222222")

    class FakeDB:
        def __init__(self):
            self.criteria = []

        async def execute(self, query):
            column = query.whereclause.left.name
            value = query.whereclause.right.value
            self.criteria.append((column, value))
            row = (
                SimpleNamespace(id=project_id, identifier="PR-1")
                if (column, value) in {
                    ("id", project_id), ("identifier", "PR-1"),
                }
                else None
            )
            return SimpleNamespace(scalar_one_or_none=lambda: row)

    db = FakeDB()

    @asynccontextmanager
    async def test_sessions():
        yield db

    monkeypatch.setattr(
        "deeptutor.testlab_backend.config.database.async_session_factory",
        test_sessions,
    )
    scoped = await scope_memory_workspace(
        assets, {"user_id": str(user_id), "project_id": str(project_id)},
    )
    assert scoped.memory_ws_root == tmp_path / "workspace" / str(user_id) / str(project_id)
    canonical = await scope_memory_workspace(assets, {
        "user_id": str(user_id), "project_identifier": "PR-1",
    })
    legacy = await scope_memory_workspace(assets, {
        "user_id": str(user_id), "project_id": "PR-1",
    })
    assert canonical.memory_ws_root == scoped.memory_ws_root
    assert legacy.memory_ws_root == scoped.memory_ws_root
    assert ("identifier", "PR-1") in db.criteria
    assert (await scope_memory_workspace(assets, {})).memory_ws_root == assets.memory_ws_root
    with pytest.raises(ValueError, match="有效 UUID"):
        await scope_memory_workspace(assets, {"user_id": "not-a-uuid"})
    with pytest.raises(ValueError, match="项目不存在"):
        await scope_memory_workspace(
            assets, {"user_id": str(user_id), "project_id": "PR-no-such-project"},
        )
    with pytest.raises(ValueError, match="项目标识格式无效"):
        await scope_memory_workspace(assets, {
            "user_id": str(user_id), "project_id": "../shared",
        })
