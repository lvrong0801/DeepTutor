"""Audit a fresh, isolated dsh session without touching production workers.

Run the real business stdio plus the controlled platform stdio MCP. Do not
connect Playwright or BrowserSkill, call tools, access the target test site,
or touch shared services. Only the generated run-local prompt hooks execute;
no artifacts are mounted in this catalog probe.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import re
import sys
from uuid import uuid4

import zstandard

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.chdir(REPO)
PROBE = "请只用一句中文回复：隔离工具目录验收完成。不要调用任何工具，不要操作浏览器或本机。"
HOST_TOOLS = frozenset({"pwsh", "bash", "edit_file", "fs"})
EXPECTED_BUSINESS_TOOLS = frozenset({
    "check_web_test_env", "create_web_function", "create_web_sub_function",
    "delete_web_script", "download_web_script", "execute_web_script",
    "find_web_test", "get_artifact_content", "get_folder_structure",
    "get_function_details", "get_sub_function_details", "get_test_execution_status",
    "get_web_script_info", "get_web_sub_function_artifacts", "list_datasets",
    "list_infra_targets", "list_web_functions", "list_web_sub_functions",
    "midscene_web_drive", "read_dataset", "run_sql_query", "run_ssh_command",
    "run_webtest_suite", "save_web_test_cases", "save_web_test_plan",
    "save_web_test_report", "save_web_test_script", "testlab_health",
    "update_infra_target_connection",
})
REDACTED = object()
DEFAULT_OUTPUT = REPO / "data" / "audit_dsh_business_header.json"


def project_key(cwd: Path) -> str:
    """Match the vendored session-persistence native path encoding."""
    result = []
    separated = False
    for char in str(cwd):
        if char in "/\\:":
            if not separated:
                result.append("-")
            separated = True
        elif char != "~" and char.isascii() and (char.isalnum() or char in "._-"):
            result.append(char)
            separated = False
        else:
            result.append(f"~{ord(char):04X}")
            separated = False
    return f"--{''.join(result).lstrip('-') or 'root'}--"


def redact(value, named: str = ""):
    """Remove config values and only retain control/key categories in audit JSON."""
    if named and re.search(r"secret|password|token|api.?key|authorization", named, re.I):
        return REDACTED
    if isinstance(value, dict):
        return {key: item for key in value if not key.startswith("_") for item in [redact(value[key], key)] if item is not REDACTED}
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, str) and len(value) > 200:
        return REDACTED
    return value


def read_header(home: Path, cwd: Path, session_id: str) -> tuple[dict, list[str]]:
    directory = home / "sessions" / project_key(cwd) / session_id
    files = sorted(directory.glob("session*.jsonl*"), key=lambda path: path.stat().st_mtime)
    if not files:
        raise AssertionError(f"独立 dsh 没有持久化 session: {directory}")
    latest: dict | None = None
    system_messages: list[str] = []
    files_seen = 0
    for path in files:
        if path.suffix == ".zstd":
            contents = zstandard.ZstdDecompressor().stream_reader(path.open("rb")).read()
        else:
            contents = path.read_bytes()
        for line in contents.decode("utf-8").splitlines():
            event = json.loads(line)
            data = event.get("data") or {}
            if event.get("type") == "request/header":
                header = data.get("header") or {}
                if not isinstance(header.get("tools"), list):
                    raise AssertionError("request/header 没有工具列表")
                latest = header
                files_seen += 1
            # dsh v4's header has {config, tools}, not an instructions list.
            # MCP connections publish attributed instructions in system/message
            # under systemPrompt section `mcp:<server>`. Audit that actually
            # persisted model-input message rather than an obsolete empty key.
            if event.get("type") != "system/message":
                continue
            message = data.get("message") or {}
            if message.get("role") != "system":
                continue
            for part in message.get("content") or []:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    system_messages.append(part["text"])
                elif isinstance(part, str):
                    system_messages.append(part)
    if latest is None:
        raise AssertionError(f"独立 dsh 没有 request/header: {session_id}")
    names = sorted({
        tool.get("name") for tool in latest["tools"]
        if isinstance(tool, dict) and isinstance(tool.get("name"), str)
    })
    return {"header_count": files_seen, "tool_count": len(names),
            "tool_names": names}, system_messages


async def audit(output: Path) -> dict:
    from dataclasses import replace
    from langchain_core.messages import HumanMessage
    from langgraph.graph import END, START, MessagesState, StateGraph
    from unittest.mock import AsyncMock, patch as mock_patch
    from deeptutor.testlab_backend.agents.web_mcp import (
        dsh_assets, dsh_driver_graph, dsh_executor,
    )
    from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_graph import (
        _dsh_runner_node, _get_web_agent_assets,
    )
    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import (
        _assert_dangerous_host_tools_disabled,
    )

    # 缩短 thread_id + 保持双层布局。
    # 原 `ISOLATED-BIZ-<12 hex>` 在 Windows 下叠加 dsh 的 project_key 编码后，
    # session JSONL 路径会撑过 MAX_PATH=260；dsh 用 \\?\ 写盘但 Python pathlib
    # 无法 stat/glob。改用 10 字符短 thread_id 避开这条上限。
    thread_id = f"IB{uuid4().hex[:8]}"
    base = REPO / "data" / "dsh_runtime"
    # A fresh runtime tree snapshots the original skills and creates only its
    # own mirror. It never prunes the shared mirror used by active sessions.
    root = base / "_v" / thread_id
    dsh_assets.RUNTIME_ROOT = root
    dsh_driver_graph._REPO_ROOT = REPO
    # dsh 的 cwd 用 root/thread_id（与 assets.patch_path 同级）；
    # DSH_HOME 单独设在 root/home，避免 project_key 编码段字节数暴涨过 MAX_PATH。
    dsh_executor.DSH_PROFILE_HOME_DEFAULT = root / "home"
    source = _get_web_agent_assets()
    base_assets, _ = await dsh_driver_graph.resolve_bound_mcp_assets(source)
    assets = await dsh_assets.scope_memory_workspace(replace(
        base_assets, extra_mcp_servers=[], enable_playwright_mcp=False,
    ), {})
    assets.prompt_loader = lambda: (
        "你是 DeepTutor 的 Web 测试助手模型目录独立验收入口。"
        "本轮只能简短回答探测完成；不得调用任何工具或操作浏览器。"
    )
    context = {
        "project_id": "", "project_identifier": "", "folder_id": "",
        "user_id": "", "kb_name": "",
    }
    # Do not connect to daemon MCPs in a zero-tool catalog verification.
    assets = replace(assets, extra_mcp_servers=[])
    prepared = await dsh_assets.prepare_runtime_config(assets, False, context, thread_id)
    patch = await dsh_assets.render_patch_yml_for_assets(
        assets, thread_id=thread_id, runtime_context=context, prepared=prepared,
    )
    env = await dsh_assets.build_runtime_env_for_assets(
        assets, thread_id, runtime_context=context, prepared=prepared,
    )
    # 与 dsh_driver_graph 约定一致：实际 cwd=runtime_dir, dsh_home=根-旁路-home。
    # 这样 dsh 持久化写到 <home>/sessions/<project_key(runtime_dir)>/<sid>/。
    runtime = root / thread_id
    home = dsh_executor.DSH_PROFILE_HOME_DEFAULT  # = root / "home"
    profiles = home / "profiles"
    profiles.mkdir(parents=True, exist_ok=True)
    for name in ("cordis.yml", "cordis.patch.yml", "package.json", "pnpm-workspace.yaml"):
        target = REPO / "data" / "dsh_profile_web_agent" / "home" / "profiles" / "headless" / name
        (profiles / "headless").mkdir(exist_ok=True)
        (profiles / "headless" / name).write_bytes(target.read_bytes())
    dsh_driver_graph._thread_to_session.clear()
    # Redirect every consumer of the production runtime root. Merely patching
    # asset RUNTIME_ROOT is insufficient: the node enforces a common root for
    # the patch, session mapping and child working directory.
    dsh_driver_graph.runtime_dir_for = lambda _: runtime
    graph_builder = StateGraph(MessagesState)
    graph_builder.add_node("dsh_runner", _dsh_runner_node)
    graph_builder.add_edge(START, "dsh_runner")
    graph_builder.add_edge("dsh_runner", END)
    graph = graph_builder.compile()
    invocation = {"configurable": {"thread_id": thread_id, **context}}
    import logging
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    with mock_patch.object(
        dsh_driver_graph, "resolve_bound_mcp_assets", AsyncMock(return_value=(assets, False)),
    ), mock_patch.object(
        dsh_driver_graph, "scope_memory_workspace", side_effect=lambda candidate, _: candidate,
    ):
        graph_result = await graph.ainvoke(
            {"messages": [HumanMessage(content=PROBE)]}, invocation,
        )
    saved_session = json.loads((runtime / "session.json").read_text(encoding="utf-8"))
    session_id = saved_session["session_id"]
    ai = graph_result["messages"][-1]
    metadata = (ai.additional_kwargs or {}).get("dsh_meta") or {}
    if metadata.get("dsh_error") or metadata.get("dsh_tool_call_count") != 0:
        raise AssertionError(f"真实节点只读探测未正确结束: {metadata}")
    startup_errors = [
        line for line in metadata.get("dsh_diagnostics") or []
        if re.search(
            r"did not activate|failed to import|__testlabEnv is not defined|"
            r"MISSING_CREDENTIAL|\bError:|\bERR_",
            line,
        )
    ]
    if startup_errors:
        raise AssertionError(f"插件启动诊断失败: {startup_errors}")
    _assert_dangerous_host_tools_disabled(patch)
    catalog, instructions = read_header(home, runtime, session_id)
    names = set(catalog["tool_names"])
    expected = (assets.biz_mcp_enabled_tools or set()) | set(
        next(server for server in prepared.servers if server["name"] == "testlab_biz")["enabled_tools"]
    )
    actual_business = {name.removeprefix("mcp__testlab_biz__") for name in names if name.startswith("mcp__testlab_biz__")}
    # raw names stay raw; only long/nonconforming tools get hashed public names.
    assert actual_business == set(expected), f"业务工具少或多: {sorted(set(expected) ^ actual_business)}"
    assert not (names & HOST_TOOLS)
    assert "mcp__testlab_platform__testlab_platform_health" in names
    assert "mcp__testlab_platform__edit_file" in names
    assert not any(name.startswith("mcp__playwright__") or name.startswith("mcp__bsk__") for name in names)
    assert actual_business.intersection({name.removeprefix("mcp__testlab_platform__") for name in names if name.startswith("mcp__testlab_platform__")}) == set()
    # Tool schemas and attributed MCP instructions are independent requirements.
    # A schema without `mcp:testlab_biz` does not prove the literal prompt source;
    # literal text without schemas cannot bridge business calls.
    assert "mcp:testlab_biz" in "\n".join(instructions), (
        "业务 MCP 的 attributed instructions 未出现在实际 system/message"
    )
    assert set(expected) == EXPECTED_BUSINESS_TOOLS, "业务白名单基线发生变化，必须单独审查"
    mcp_schema_markers = [
        "mcp__testlab_biz__run_webtest_suite",
        "mcp__testlab_biz__find_web_test",
        "mcp__testlab_platform__edit_file",
        "mcp__testlab_platform__testlab_platform_health",
    ]
    missing_markers = [m for m in mcp_schema_markers if m not in names]
    assert not missing_markers, (
        f"MCP 工具 schema 未真实出现在 request/header 中（{missing_markers}）；"
        f"biz dump 提示 business toolset 注入未发生"
    )

    # Guard lifecycle evidence: two-phase heartbeat written by dsh_tool_guard.js
    # (apply-entry + agent/created) inside the REAL dsh process, NOT just an
    # isolated node import. This is the proof the guard is wired into the Agent
    # event stream. The file lives in the per-run signed bindingDir.
    #
    # 注意：dp runner（_dsh_runner_node）会自己再 prepare 一次 → 与脚本前置
    # prepare 生成的 bindingDir 不同。dsh 真正 spawn 用的是后一次，所以心跳
    # 落在脚本最初 prepared.env 指向的那一格之外的同目录树下另一格。
    # 在 thread 私有 env-files/ 树下扫描最近写入的 guard-heartbeat.jsonl
    # 即可，验证目标期不变（同一 thread 内多次 prepare 仍是隔离的）。
    env_files_root = Path(prepared.env["TESTLAB_DSH_MCP_BINDING_DIR"]).parent
    heartbeat_candidates = sorted(
        env_files_root.glob("*/guard-heartbeat.jsonl"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    heartbeat_phases: list[str] = []
    heartbeat_file: Path | None = None
    if heartbeat_candidates:
        heartbeat_file = heartbeat_candidates[0]
        for line in heartbeat_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                heartbeat_phases.append(json.loads(line).get("phase"))
            except Exception:
                heartbeat_phases.append("corrupt")
    guard_apply_seen = "apply" in heartbeat_phases
    guard_agent_created_seen = "agent/created" in heartbeat_phases
    assert guard_apply_seen, (
        f"testlab-tool-guard.apply() 未在真实 dsh 进程中被调用 "
        f"(heartbeat phases seen: {heartbeat_phases})"
    )
    assert guard_agent_created_seen, (
        f"testlab-tool-guard.agent/created 事件未触发 "
        f"(heartbeat phases seen: {heartbeat_phases})"
    )

    return {
        "schema_version": 2,
        "passed_all": True,
        "thread_id": thread_id,
        "dsh_session_id": session_id,
        "runtime_dir": str(runtime.relative_to(REPO)),
        "zero_tools": metadata["dsh_tool_call_count"] == 0,
        "final_text": ai.content,
        "catalog": catalog,
        "instructions_have_business": not missing_markers,
        "checks": {
            "fresh_dsh_finished": True,
            "all_original_business_tools_present": True,
            "platform_catalog_isolated": True,
            "host_tools_disabled": True,
            "zero_tool_calls": True,
            "business_instructions_present": True,
            "playwright_and_bsk_not_used": True,
            "no_plugin_startup_errors": True,
            "guard_apply_ran_in_dsh_process": guard_apply_seen,
            "guard_agent_created_ran_in_dsh_process": guard_agent_created_seen,
        },
        "guard_heartbeat_phases": heartbeat_phases,
        "guard_heartbeat_file": str(heartbeat_file) if heartbeat_file else None,
        "expected_business_count": len(expected),
        "original_skills": [directory.as_posix() for root in source.skills_dirs for directory in root.iterdir() if directory.is_dir()],
        "runtime_context": context,
        "diagnostics": metadata.get("dsh_diagnostics") or [],
        "env_keys": sorted(env),
        "boot_servers": redact(prepared.servers),
        "no_plugin_startup_errors": True,
    }


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    try:
        result = asyncio.run(audit(args.output))
        print(f"PASS: isolated dsh header: {result['catalog']['tool_count']} tools, "
              f"{result['expected_business_count']} business tools; zero calls")
        print(f"Session: {result['dsh_session_id']}; thread: {result['thread_id']}")
        code = 0
    except Exception as exc:
        result = {"schema_version": 1, "passed_all": False,
                  "error": f"{type(exc).__name__}: {exc}"}
        print(result["error"])
        code = 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Audit: {args.output}")
    return code


if __name__ == "__main__":
    sys.exit(main())
