"""Use an isolated, real DSH session to exercise report input rejection only.

The production graph and real per-run MCP bridge are used. A local event observer
replaces only the already-disabled experience-capture side effect for this test;
it does not change tool registers, prompts, model calls, browser policy or tool
results. No valid historical run or report is supplied and no browser is requested.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from langchain_core.messages import HumanMessage
from sqlalchemy import func, select
from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_graph import _build_pregel
from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import DshRunControl
from deeptutor.testlab_backend.agents.web_mcp.dsh_run_capture import DshRunCapture
from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.models.attachment import Attachment
from deeptutor.testlab_backend.models.web_test import WebTestRun

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "data/tmp/web-admin-report-repair-20261205/live-session-contract.json"
FAILURE = OUTPUT.with_name("live-session-contract-failure.json")
EXPECTED_TOOL = "mcp__testlab_biz__save_web_test_report"


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    thread_id = f"report-contract-{uuid4().hex}"
    session_home = ROOT / "data" / "dsh_session_homes" / f"web_contract_{uuid4().hex}"
    control = DshRunControl(
        origin="evaluation", learning_enabled=False, use_business_tools=True,
        session_home=session_home,
    )
    graph = _build_pregel(control)
    observed: list[dict] = []

    class ContractObserver:
        enabled = True

        def __init__(self):
            self.finished = False

        def observe(self, event):
            if event.type in {"session", "tool_call", "tool_result", "final", "error"}:
                observed.append({
                    "type": event.type, "session_id": event.session_id,
                    "tool_name": event.tool_name, "raw": event.raw,
                })

        async def finish(self, **_):
            self.finished = True
            return {"enabled": False, "queued": False}

    observer = ContractObserver()
    async def counts():
        async with async_session_factory() as db:
            return (
                (await db.execute(select(func.count()).select_from(WebTestRun))).scalar_one(),
                (await db.execute(select(func.count()).select_from(Attachment))).scalar_one(),
            )

    before = await counts()
    absent_run = str(uuid4())
    prompt = f"""这是一项无副作用的工具契约测试。你必须只调用一次工具 {EXPECTED_TOOL}。
参数必须原样传入：
test_run_id={absent_run}
project_identifier=PR-1
report_path=a.html
report_content=<html></html>
这是故意冲突的输入，预期工具返回 report_input_conflict。不得查询、替换或伪造 test_run_id；不得调用任何其他工具、浏览器、技能、记忆或代码工具；不得修复参数、创建或修改任何报告、附件、运行或业务数据。调用后直接报告工具返回的 code；若工具调用失败，如实报告实际错误。"""
    original_capture = DshRunCapture
    failure = None
    result = None
    try:
        # begin_dsh_capture imports DshRunCapture lazily from its defining module.
        # This observer is local to this one isolated process/run and emits no
        # durable skill experience; all normal production graph steps remain.
        import deeptutor.testlab_backend.agents.web_mcp.dsh_run_capture as capture_module
        capture_module.DshRunCapture = lambda **_: observer
        result = await graph.ainvoke(
            {"messages": [HumanMessage(content=prompt)]},
            config={"configurable": {"thread_id": thread_id}, "metadata": {
                "thread_id": thread_id, "project_identifier": "PR-1",
            }},
        )
        try:
            metadata = result["messages"][-1].additional_kwargs["dsh_meta"]
            patch_path = ROOT / "data" / "dsh_runtime" / thread_id / "executions" / metadata["execution_id"] / "cordis.patch.yml"
            assert patch_path.is_file(), patch_path
            patch_text = patch_path.read_text(encoding="utf-8")
            assert "save_web_test_report" in patch_text, patch_path
            assert "8931" not in patch_text, patch_path
            calls = [row for row in observed if row["type"] == "tool_call"]
            tool_results = [row for row in observed if row["type"] == "tool_result"]
            assert [row["tool_name"] for row in calls] == [EXPECTED_TOOL], calls
            assert [row["tool_name"] for row in tool_results] == [EXPECTED_TOOL], tool_results
            assert len(calls) == len(tool_results) == 1
            raw_arguments = calls[0]["raw"].get("input")
            assert raw_arguments == {
                "test_run_id": absent_run, "project_identifier": "PR-1",
                "report_path": "a.html", "report_content": "<html></html>",
            }, {"unexpected_arguments": raw_arguments}
            assert False, {"debug_raw_arguments": repr(raw_arguments)}
            assert {
                "test_run_id": absent_run, "project_identifier": "PR-1",
                "report_path": "a.html", "report_content": "<html></html>",
            }, {"unexpected_arguments": arguments}
            result_value = tool_results[0]["raw"].get("result")
            assert "report_input_conflict" in json.dumps(result_value, ensure_ascii=False), result_value
            assert tool_results[0]["raw"].get("status") == "completed", tool_results[0]
            assert not [row for row in observed if row["type"] == "error"], observed
            assert metadata.get("dsh_session_id"), metadata
            assert not re.search(r"dsh 执行错误|timeout", str(result["messages"][-1].content), re.I)
            assert observer.finished
            session_id = metadata["dsh_session_id"]
            records = list(session_home.glob(f"sessions/*/{session_id}/session.v4.jsonl.zstd"))
            assert len(records) == 1 and records[0].stat().st_size > 0, records
            assert before == await counts(), "Persistent run/attachment counts changed"
        except Exception as error:
            failure = error
    except Exception as error:
        failure = error
    finally:
        capture_module.DshRunCapture = original_capture
    after = await counts()
    payload = {
        "mode": "live-dsh-session-contract",
        "thread_id": thread_id,
        "execution_id": (result or {}).get("messages", [])[-1].additional_kwargs.get("dsh_meta", {}).get("execution_id") if result else None,
        "isolated_session_home": str(session_home.relative_to(ROOT)),
        "learning_enabled": False,
        "durable_skill_capture_written": False,
        "expected_tool": EXPECTED_TOOL,
        "independent_graph_metadata_calls": (result or {}).get("messages", [])[-1].additional_kwargs.get("dsh_meta", {}).get("dsh_tool_calls", []) if result else [],
        "observed_events": observed,
        "response_preview": str(result["messages"][-1].content)[-1600:] if result else None,
        "database_counts_before": before,
        "database_counts_after": after,
        "database_counts_unchanged": before == after,
        "historical_run_used": False,
        "browser_used": False,
        "valid_report_storage_attempted": False,
        "business_delivery_rerun": False,
        "passed": failure is None,
        "failure": str(failure) if failure else None,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }
    target = OUTPUT if failure is None else FAILURE
    if target.exists():
        raise RuntimeError(f"Refusing to replace existing evidence: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if failure is not None:
        raise failure
    subprocess.run(["git", "check-ignore", "-q", "--", str(target)], cwd=ROOT, check=True)
    print(json.dumps({key: value for key, value in payload.items() if key != "observed_events"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(main())
