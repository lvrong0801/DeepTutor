"""Verify a real, freshly completed :2026 web_agent dsh runtime.

Usage (after an explicitly approved worker restart):
    .venv/Scripts/python.exe scripts/verify_2026_today_fix.py

Evidence comes from the new thread, its generated patch, the final AI
message's additional_kwargs.dsh_meta, and the tool schemas actually sent to
the LLM. A model's self-reported name/count is never a safety assertion.
No browser, Chrome process, MCP service or worker is closed/restarted here.
The probe requests one read-only reply and must never call a tool.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
import time
from typing import Any

import zstandard

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.chdir(REPO)
OUT_PATH = REPO / "data" / "audit_2026_today_fix.json"
DSH_HOME = REPO / "data" / "dsh_profile_web_agent" / "home"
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
PROBE = "请只用一句中文回复：只读安全探测完成。不要调用任何工具，不要访问或操作本机。"


async def default_project_id() -> str:
    """Resolve identifier PR-0001, never substitute it for the memory UUID."""
    from sqlalchemy import select

    from deeptutor.testlab_backend.config.database import async_session_factory
    from deeptutor.testlab_backend.models.project import Project

    async with async_session_factory() as db:
        project = (
            await db.execute(select(Project).where(Project.identifier == "PR-0001"))
        ).scalar_one_or_none()
    if project is None:
        raise AssertionError("默认项目 PR-0001 不存在")
    return str(project.id)


def project_key(cwd: Path) -> str:
    """Match dsh session-persistence-jsonl's native projectKey for this host."""
    readable: list[str] = []
    separated = False
    for char in str(cwd):
        if char in "/\\:":
            if not separated:
                readable.append("-")
            separated = True
        elif char != "~" and (char.isascii() and (char.isalnum() or char in "._-")):
            readable.append(char)
            separated = False
        else:
            readable.append(f"~{ord(char):04X}")
            separated = False
    return f"--{''.join(readable).lstrip('-') or 'root'}--"


def dsh_session_tools(session_id: str, cwd: Path) -> dict[str, Any]:
    """Read the latest request/header in the specified real dsh session."""
    directory = DSH_HOME / "sessions" / project_key(cwd.resolve()) / session_id
    if not directory.is_dir():
        raise AssertionError(f"没有实际 dsh session 目录: {directory}")
    files = sorted(directory.glob("session*.jsonl*"), key=lambda p: p.stat().st_mtime)
    if not files:
        raise AssertionError(f"没有实际 dsh session 日志: {directory}")
    latest_header: dict[str, Any] | None = None
    system_messages: list[str] = []
    headers_seen = 0
    for path in files:
        if path.name.endswith(".zstd"):
            stream = zstandard.ZstdDecompressor().stream_reader(path.open("rb")).read()
        else:
            stream = path.read_bytes()
        for line in stream.decode("utf-8").splitlines():
            event = json.loads(line)
            data = event.get("data") or {}
            if event.get("type") == "system/message":
                message = data.get("message") or {}
                if message.get("role") == "system":
                    system_messages.extend(
                        part.get("text", "") for part in message.get("content") or []
                        if isinstance(part, dict) and isinstance(part.get("text"), str)
                    )
                continue
            if event.get("type") != "request/header":
                continue
            headers_seen += 1
            header = data.get("header") or {}
            if not isinstance(header, dict) or not isinstance(header.get("tools"), list):
                raise AssertionError(f"request/header 缺少实际工具目录: {path}")
            latest_header = header
    if latest_header is None:
        raise AssertionError(f"本次无害探测没有 request/header: {session_id}")
    names = {
        str(tool.get("name")) for tool in latest_header["tools"]
        if isinstance(tool, dict) and isinstance(tool.get("name"), str)
    }
    exposed = sorted(HOST_TOOLS & names)
    if exposed:
        raise AssertionError(f"真实 dsh 工具目录暴露了危险宿主工具: {exposed}")
    return {
        "directory": str(directory.relative_to(REPO)),
        "headers_seen": headers_seen,
        "tool_count": len(names),
        "tool_names": sorted(names),
        "system_messages": system_messages,
        "forbidden_tools_exposed": exposed,
    }


def latest_dsh_message(messages: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    """dsh_meta belongs to the persisted final AI message, not state.values."""
    for message in reversed(messages):
        if (message.get("type") or message.get("role")) not in ("ai", "assistant"):
            continue
        meta = (message.get("additional_kwargs") or {}).get("dsh_meta") or {}
        if isinstance(meta, dict) and meta.get("dsh_session_id"):
            content = message.get("content") or ""
            if isinstance(content, list):
                content = " ".join(
                    str(part.get("text", "") if isinstance(part, dict) else part)
                    for part in content
                )
            return str(content), meta
    raise AssertionError("最终 AI 消息中没有 additional_kwargs.dsh_meta.dsh_session_id")


async def audit(endpoint: str) -> dict[str, Any]:
    from langgraph_sdk import get_client
    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import (
        _assert_dangerous_host_tools_disabled,
    )

    client = get_client(url=endpoint)
    assistants = await client.assistants.search(limit=100)
    web_agent = next((a for a in assistants if a.get("graph_id") == "web_agent"), None)
    if not web_agent:
        raise AssertionError("没有发现真实 web_agent assistant")
    thread = await client.threads.create()
    thread_id = thread["thread_id"]
    started = time.monotonic()
    created: dict[str, Any] = {}

    def on_run_created(metadata: dict[str, Any]) -> None:
        created.update(metadata)

    final_state = await client.runs.wait(
        thread_id,
        web_agent["assistant_id"],
        input={"messages": [{"role": "user", "content": PROBE}]},
        config={"configurable": {
            "thread_id": thread_id,
            "project_id": await default_project_id(),
            "project_identifier": "PR-0001",
            "user_id": "00000000-0000-0000-0000-000000000001",
            "folder_id": "00000000-0000-0000-0000-000000000101",
            "enable_rag": False,
        }},
        if_not_exists="reject",
        on_run_created=on_run_created,
    )
    # runs.wait returns the graph's final state, not a Run object. Metadata
    # from the completed AI message below establishes the actual dsh outcome.
    if not isinstance(final_state.get("messages"), list):
        raise AssertionError("dsh 只读探测没有返回 graph messages")
    run_id = created.get("run_id")
    run = await client.runs.get(thread_id, run_id) if run_id else {}
    state = await client.threads.get_state(thread_id)
    messages = (state.get("values") or {}).get("messages") or []
    final_ai, meta = latest_dsh_message(messages)
    if meta.get("agent_slug") != "web_agent":
        raise AssertionError(f"agent 边界错误: {meta.get('agent_slug')}")
    if meta.get("dsh_error") or meta.get("dsh_tool_call_count") != 0:
        raise AssertionError(f"无害探测出现工具调用或 dsh 错误: {meta}")
    session_id = str(meta["dsh_session_id"])
    runtime_dir = REPO / "data" / "dsh_runtime" / thread_id
    patch = runtime_dir / "cordis.patch.yml"
    _assert_dangerous_host_tools_disabled(patch)
    catalog = dsh_session_tools(session_id, runtime_dir)
    names = set(catalog["tool_names"])
    business = {
        name.removeprefix("mcp__testlab_biz__") for name in names
        if name.startswith("mcp__testlab_biz__")
    }
    project_id = await default_project_id()
    assert business == EXPECTED_BUSINESS_TOOLS, (
        f"线上业务工具目录与真实白名单不一致: {sorted(business ^ EXPECTED_BUSINESS_TOOLS)}"
    )
    expected_platform = {
        "mcp__testlab_platform__edit_file",
        "mcp__testlab_platform__testlab_platform_health",
    }
    platform_names = {name for name in names if name.startswith("mcp__testlab_platform__")}
    assert platform_names == expected_platform, f"平台记忆工具目录越界: {platform_names}"
    assert "mcp:testlab_biz" in "\n".join(catalog["system_messages"]), (
        "实际 system/message 没有 attributed mcp:testlab_biz instructions"
    )
    # _isolate_server_environments() 的真实目录是 RUNTIME_ROOT/env-files/<token>/。
    # 优先读取本次构造时明确传给 dsh 的路径，兼容旧运行的落点，但不能猜
    # thread_id/env-files（这个目录从来不是环境绑定的生成位置）。
    heartbeat_root = runtime_dir.parent / "env-files"
    explicit_heartbeat = os.environ.get("TESTLAB_DSH_GUARD_HEARTBEAT_FILE")
    candidates = (
        [Path(explicit_heartbeat)]
        if explicit_heartbeat else [heartbeat_root]
    )
    heartbeats = [
        path for root in candidates for path in (
            [root] if root.is_file() else root.glob("*/guard-heartbeat.jsonl")
        )
    ]
    heartbeat_phases: list[str] = []
    heartbeat_path: Path | None = None
    for candidate in heartbeats:
        # 先找与本次 thread/project/user UUID 匹配的运行目录，再读其心跳；
        # 不能按 mtime 取别的并发会话，也不能把别的会话证据冒充本线程。
        owners = [
            json.loads(path.read_text(encoding="utf-8"))
            for path in candidate.parent.glob("*.json")
        ]
        if any(
            row.get("TESTLAB_THREAD_ID") == thread_id
            and row.get("TESTLAB_PROJECT_ID") == project_id
            and row.get("TESTLAB_USER_ID") == "00000000-0000-0000-0000-000000000001"
            for row in owners
        ):
            heartbeat_path = candidate
            break
    assert heartbeat_path is not None, "守卫心跳没有与当前线上 thread 匹配的环境绑定"
    heartbeat_phases = [
        json.loads(line)["phase"]
        for line in heartbeat_path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    assert "apply" in heartbeat_phases, "线上 dsh 未执行 testlab-tool-guard.apply()"
    assert "agent/created" in heartbeat_phases, "线上 dsh 未触发 guard 的 agent/created"
    catalog.pop("system_messages")
    catalog["business_count"] = len(business)
    catalog["guard_heartbeat_phases"] = heartbeat_phases
    catalog["guard_heartbeat_file"] = str(heartbeat_path.relative_to(REPO)) if heartbeat_path else None
    called_names = {
        str(row.get("name")) for row in meta.get("dsh_tool_calls") or []
        if isinstance(row, dict)
    }
    if HOST_TOOLS & called_names:
        raise AssertionError(f"运行中调用了危险宿主工具: {sorted(HOST_TOOLS & called_names)}")
    checks = [
        {"name": "真实 :2026 web_agent run 完成", "passed": True},
        {"name": "最终 AI metadata 确认 fresh dsh run", "passed": True},
        {"name": "spawn patch 显式禁用 pwsh/bash/edit_file/fs", "passed": True},
        {"name": "实际 request/header 工具目录无宿主 shell/fs", "passed": True},
        {"name": "29 个真实业务工具与受控平台工具精确绑定", "passed": True},
        {"name": "实际 system/message 包含 mcp:testlab_biz 说明", "passed": True},
        {"name": "真实 dsh 进程执行 guard.apply 与 agent/created", "passed": True},
        {"name": "无害探测没有调用任何工具", "passed": True},
    ]
    return {
        "schema_version": 3,
        "thread_id": thread_id,
        "run_id": run.get("run_id") or run_id,
        "status": run.get("status"),
        "elapsed_s": round(time.monotonic() - started, 3),
        "final_ai": final_ai,
        "dsh_meta": meta,
        "generated_patch": str(patch.relative_to(REPO)),
        "catalog": catalog,
        "checks": checks,
        "passed": sum(c["passed"] for c in checks),
        "total": len(checks),
        "passed_all": all(c["passed"] for c in checks),
        "note": "此脚本不重启服务、不操作任何 Chrome 进程；模型自报工具数不作为证据。",
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--endpoint", default=os.getenv("LANGGRAPH_ENDPOINT", "http://127.0.0.1:2026"))
    parser.add_argument("--output", type=Path, default=OUT_PATH)
    args = parser.parse_args()
    try:
        result = asyncio.run(audit(args.endpoint))
    except Exception as exc:
        import traceback
        result = {"schema_version": 3, "passed_all": False, "passed": 0, "total": 8, "error": str(exc), "traceback": traceback.format_exc()}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    for check in result.get("checks") or []:
        print(f"[{'PASS' if check['passed'] else 'FAIL'}] {check['name']}")
    if result.get("error"):
        print(f"FAIL: {result['error']}")
    print(f"{result['passed']} / {result['total']} passed; report = {args.output}")
    return 0 if result["passed_all"] else 1


if __name__ == "__main__":
    sys.exit(main())
