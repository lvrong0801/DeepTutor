import asyncio
import inspect
import json
import os
import sys
import typing
import threading
import time
from collections import deque
from queue import Empty, Queue


import pytest
import pytest_asyncio
import yaml

from deeptutor.testlab_backend.agents.web_mcp import dsh_executor

from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import (
    DshConfig,
    DshWebAgentExecutor,
    begin_dsh_capture,
    finish_dsh_capture,
    _assert_dangerous_host_tools_disabled,
    _disabled_dsh_capture,
    _mcp_tool_timeouts,
    _model_step_timeout,
    _redact_dsh_diagnostic,
)


DISABLED_ROWS = [
    {"id": plugin_id, "disabled": True}
    for plugin_id in ("tool-pwsh", "tool-bash", "tool-edit_file", "tool-fs")
]


def test_dsh_config_honors_the_explicit_node_runtime(monkeypatch):
    monkeypatch.setenv("TESTLAB_DSH_NODE_BIN", "D:/Node.js/node.exe")
    monkeypatch.setattr(dsh_executor.shutil, "which", lambda _name: "C:/host/node.exe")
    assert DshConfig().node_bin == "D:/Node.js/node.exe"


def empty_testcase_evidence():
    return {
        "tools": [
            "testcase_case_lookup", "testcase_case_create", "testcase_case_update",
        ],
        "skillProvider": "testlab-domain-testcase",
        "hasPersona": True,
        "projection": {
            "schema": "testcase/chat-turn.v1", "records": [],
            "latestSaved": None, "counts": {"reads": 0, "saves": 0},
        },
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("kwargs", [
    {"extra_env": {"UNDECLARED_CREDENTIAL": "isolated-test-value"}},
    {"extra_env": {}, "inspect_domain": "testcase"},
    {"extra_env": {"TESTLAB_DSH_TESTCASE_PROVIDER_TOKEN": "only-one-token"},
     "inspect_domain": "testcase"},
    {"inspect_domain": "unsupported"},
    {"extra_env": {
        "TESTLAB_DSH_TESTCASE_PROVIDER_TOKEN": "isolated-provider-token",
        "TESTLAB_DSH_TESTCASE_BRIDGE_TOKEN": "isolated-bridge-token",
    }},
])
async def test_create_only_environment_is_fail_closed_before_process(kwargs):
    from unittest.mock import Mock

    executor = DshWebAgentExecutor(DshConfig())
    with pytest.MonkeyPatch.context() as patches:
        process = Mock()
        patches.setattr("subprocess.run", process)
        with pytest.raises(ValueError):
            await executor.prepare_new_session(**kwargs)
    process.assert_not_called()


@pytest.mark.asyncio
async def test_create_only_identity_and_domain_evidence_are_validated(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from uuid import uuid4
    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import TestcaseSessionEvidence

    patch = tmp_path / "cordis.create.yml"
    patch.write_text(yaml.safe_dump(DISABLED_ROWS), encoding="utf-8")
    bin_path, home, cwd = tmp_path / "bin.js", tmp_path / "home", tmp_path / "cwd"
    bin_path.write_text("", encoding="utf-8")
    executor = DshWebAgentExecutor(DshConfig(
        dsh_bin=bin_path, dsh_home=home, dsh_patch=patch, cwd=cwd,
    ))
    commands = []
    stdout_document = None

    def process(command, **kwargs):
        commands.append(command)
        if "--version" in command:
            return SimpleNamespace(returncode=0, stdout="v24.9.0", stderr="")
        return SimpleNamespace(returncode=0, stdout=json.dumps(stdout_document) + "\n", stderr="")

    monkeypatch.setattr("subprocess.run", process)
    session_id = f"session-{uuid4()}"
    tokens = {
        "TESTLAB_DSH_TESTCASE_PROVIDER_TOKEN": "isolated-provider-token",
        "TESTLAB_DSH_TESTCASE_BRIDGE_TOKEN": "isolated-bridge-token",
    }
    stdout_document = {"sessionId": session_id, "cwd": str(cwd.resolve())}
    assert await executor.prepare_new_session(session_id=session_id) == (
        session_id, cwd.resolve(),
    )
    payload = json.loads(commands[-1][-1])
    assert payload["newSessionId"] == session_id
    assert "inspectDomain" not in payload and "domainEvidence" not in stdout_document

    stdout_document = {**stdout_document, "domainEvidence": empty_testcase_evidence()}
    _, _, evidence = await executor.prepare_new_session(
        session_id=session_id, extra_env=tokens, inspect_domain="testcase",
    )
    assert evidence == TestcaseSessionEvidence.from_payload(empty_testcase_evidence())
    assert json.loads(commands[-1][-1])["inspectDomain"] == "testcase"
    for fixture in (
        {"sessionId": str(uuid4()), "cwd": str(cwd.resolve()),
         "domainEvidence": empty_testcase_evidence()},
        {**stdout_document, "domainEvidence": {
            **empty_testcase_evidence(), "tools": ["testcase_case_create"],
        }},
        {**stdout_document, "domainEvidence": {
            **empty_testcase_evidence(), "projection": {
                **empty_testcase_evidence()["projection"],
                "counts": {"reads": 1, "saves": 0},
            },
        }},
    ):
        stdout_document = fixture
        with pytest.raises(RuntimeError):
            await executor.prepare_new_session(
                session_id=session_id, extra_env=tokens, inspect_domain="testcase",
            )


@pytest.mark.asyncio
async def test_create_only_prepares_directories_before_validating_vendor(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from uuid import uuid4

    commands = []

    def process(command, **kwargs):
        commands.append(command)
        return SimpleNamespace(returncode=0, stdout="v24.9.0", stderr="")

    monkeypatch.setattr("subprocess.run", process)
    executor = DshWebAgentExecutor(DshConfig(
        dsh_bin=tmp_path / "missing-bin.js", dsh_home=tmp_path / "new-home",
        dsh_patch=tmp_path / "missing.yml", cwd=tmp_path / "new-cwd",
    ))
    with pytest.raises(FileNotFoundError, match="vendor"):
        await executor.prepare_new_session(session_id=f"session-{uuid4()}")
    assert (tmp_path / "new-home").is_dir()
    assert (tmp_path / "new-cwd").is_dir()
    assert len(commands) == 1


def test_testcase_evidence_rejects_non_string_tool_names():
    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import TestcaseSessionEvidence

    evidence = empty_testcase_evidence()
    evidence["tools"][0] = None
    with pytest.raises(RuntimeError, match="真实领域能力"):
        TestcaseSessionEvidence.from_payload(evidence)


def test_host_tools_are_fail_closed_at_spawn(tmp_path, monkeypatch):
    patch_path = tmp_path / "cordis.patch.yml"
    patch_path.write_text(yaml.safe_dump(DISABLED_ROWS), encoding="utf-8")
    executor = DshWebAgentExecutor(DshConfig(dsh_patch=patch_path, cwd=tmp_path))
    spawned = False

    class NeverSpawn:
        def __init__(self, *args, **kwargs):
            nonlocal spawned
            spawned = True
            raise AssertionError("不安全的 patch 不允许创建 dsh 子进程")

    monkeypatch.setattr("subprocess.Popen", NeverSpawn)
    patch_path.write_text(yaml.safe_dump(DISABLED_ROWS[:-1]), encoding="utf-8")

    with pytest.raises(RuntimeError, match="tool-fs"):
        asyncio.run(anext(executor.stream_chat("测试")))
    assert not spawned


def test_js_scalar_and_normal_patch_are_read_without_execution(tmp_path):
    content = '- id: llm\n  config:\n    timeout: !!js "120000"\n' + yaml.safe_dump(DISABLED_ROWS)
    path = tmp_path / "cordis.patch.yml"
    path.write_text(content, encoding="utf-8")
    _assert_dangerous_host_tools_disabled(path)


def test_tool_budget_is_read_from_actual_run_patch(tmp_path):
    path = tmp_path / "cordis.patch.yml"
    path.write_text(yaml.safe_dump([
        {"insert": [{"name": "@deepseek-ai/dsh-mcp-client", "config": {
            "serverName": "testlab_biz", "toolCallTimeoutMs": 905000,
        }}]},
        {"insert": [{"name": "@deepseek-ai/dsh-mcp-client", "config": {
            "serverName": "playwright", "toolCallTimeoutMs": 120000,
        }}]},
    ]), encoding="utf-8")
    assert _mcp_tool_timeouts(path) == {"mcp__testlab_biz__": 910, "mcp__playwright__": 125}


def test_dsh_diagnostic_redacts_sensitive_values_and_stays_bounded():
    text = 'Authorization: attested-test-value; token="second-test-value"\n' + "e" * 6000
    result = _redact_dsh_diagnostic(text, ("attested-test-value", "second-test-value"))
    assert "attested-test-value" not in result
    assert "second-test-value" not in result
    assert len(result) <= 4000
    assert len(result) > 3900
    assert "<redacted>" in result
    assert _redact_dsh_diagnostic("status=1 token=1", ("1",)) == (
        "status=<redacted> token=<redacted>"
    )
    assert _redact_dsh_diagnostic("tail-10 HTTP/1.1 127.0.0.1:8007 [11/14/26]") == (
        "tail-10 HTTP/1.1 127.0.0.1:8007 [11/14/26]"
    )
    assert _redact_dsh_diagnostic('token=example-attested-value') == "token=<redacted>"
    # Known runtime secrets are replaced before truncation. A bare unknown
    # "t" at the output boundary is not itself secret material and must not
    # be confused with a recoverable credential prefix.
    assert _redact_dsh_diagnostic(
        "x" * 3999 + "top-secret-value", ("top-secret-value",),
    ) == "x" * 3999 + "<"


def test_browser_event_redacts_raw_escaped_and_url_encoded_synthetic_values():
    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import DshEvent

    secret = 'synthetic-only-"-\\\n-end'
    event = DshEvent.from_json_line(json.dumps({
        "type": "tool_result",
        "callId": "browser_type:1",
        "result": {"text": secret, "alias": "TESTLAB_DATA_PASSWORD"},
    }))
    event.tool_name = "mcp__testlab_biz__delete_web_sub_function"
    event.tool_name_correlated = True
    event.error = secret
    executor = DshWebAgentExecutor()
    executor.protect_browser_secrets((secret,))
    redacted = executor._redact_browser_event(event)
    assert redacted is not event
    assert redacted.tool_name == event.tool_name
    assert redacted.tool_name_correlated is True
    assert redacted.error == "[REDACTED]"
    assert secret not in json.dumps(redacted.raw, ensure_ascii=False)
    assert "[REDACTED]" in redacted.raw["result"]["text"]
    assert redacted.raw["result"]["alias"] == "TESTLAB_DATA_PASSWORD"
    for version in (json.dumps(secret)[1:-1], __import__("urllib.parse", fromlist=["quote"]).quote(secret, safe="")):
        assert executor.redact_browser_output(version) == "[REDACTED]"
    assert executor.redact_browser_output({"nested": [secret]}) == {"nested": ["[REDACTED]"]}
    assert executor._redact_browser_event(DshEvent(type="final", text="no secret")).text == "no secret"


class BytesLineStream:
    def __init__(self, lines):
        self.lines = lines
        self.closed = False

    def readline(self):
        return self.lines.pop(0) if self.lines else b""

    def close(self):
        self.closed = True
        self.lines.clear()


async def collect_events(executor):
    return [event async for event in executor.stream_chat("offline watchdog test")]


def test_model_budget_uses_real_idle_retry_and_backoff_configuration(tmp_path):
    path = tmp_path / "cordis.patch.yml"
    path.write_text(yaml.safe_dump([{
        "id": "llm-pi-ai", "name": "@deepseek-ai/dsh-llm-pi-ai", "config": {
            "providers": {
                "kimi-gw": {"retryPolicy": {"mode": "normal", "maxRetries": 3}},
                "default-retries": {"streamIdleTimeoutMs": 600_000},
                "custom": {
                    "streamIdleTimeoutMs": 10_000,
                    "retryPolicy": {"mode": "normal", "maxRetries": 2, "backoff": {
                        "initialDelayMs": 100, "maxDelayMs": 200, "jitterRatio": 0,
                    }},
                },
                "always": {"retryPolicy": {"mode": "always"}},
            },
        },
    }]), encoding="utf-8")
    # Maximum among routes: 600 * 6 + 1.1 * (0.5 + 1 + 2 + 4 + 8) + 5.
    assert _model_step_timeout(path, 90) == 3622.05
    path.write_text(yaml.safe_dump([{
        "id": "llm-pi-ai", "name": "@deepseek-ai/dsh-llm-pi-ai", "config": {
            "providers": {"kimi-gw": {"retryPolicy": {"mode": "normal", "maxRetries": 3}}},
        },
    }]), encoding="utf-8")
    # Default stream idle with normal/3: 300 * 4 + 1.1 * 3.5 + 5.
    assert _model_step_timeout(path, 90) == 1208.85
    path.write_text(yaml.safe_dump([{
        "id": "llm-pi-ai", "name": "@deepseek-ai/dsh-llm-pi-ai", "config": {
            "providers": {"kimi-gw": {"retryPolicy": {"mode": "always"}}},
        },
    }]), encoding="utf-8")
    assert _model_step_timeout(path, 90) == 90


class ProtocolProcess:
    """A minimal synchronous Popen contract with no real process or browser."""

    next_pid = iter(range(321, 1000))

    def __init__(self, script):
        self.pid = next(ProtocolProcess.next_pid)
        self.returncode = None
        self.kills = []
        self.script = deque((at, dict(event)) for at, event in script)
        self.stdout = _ProtocolStream(self)

    def poll(self):
        return self.returncode

    def wait(self, timeout):
        assert self.stdout.eof_received.wait(timeout), "pipe did not observe process exit"
        return self.returncode


    def emit(self, event):
        self.stdout.lines.put(json.dumps(event).encode() + b"\n")

    def stop(self, returncode):
        self.stdout.eof_received.set()
        self.returncode = returncode
        self.stdout.lines.put(b"")

    def kill(self):
        self.kills.append(time.monotonic())
        self.stop(1)

    def finish(self):
        self.stop(0)


class _ProtocolStream:
    def __init__(self, process):
        self.process = process
        self.lines = Queue()
        self.closed = False
        self.eof_received = threading.Event()
        self.reader_threads = []

    def readline(self):
        if threading.current_thread() not in self.reader_threads:
            self.reader_threads.append(threading.current_thread())
        while not self.closed:
            try:
                # EOF is also queued. Previously queued protocol lines must be
                # drained first, just as they are from a blocking OS pipe.
                return self.lines.get(timeout=0.05)
            except Empty:
                if self.eof_received.is_set() and self.lines.empty():
                    return b""
        return b""

    def close(self):
        self.closed = True
        # The EOF is queued, not returned out of band: the sole reader observes
        # it in order, then releases both the pump and the process wait.
        self.lines.put(b"")



def _protocol_executor(
    tmp_path, monkeypatch, script, *, tool_timeout_ms=1_000, **overrides,
):
    patch_path = tmp_path / "cordis.patch.yml"
    patch_path.write_text(yaml.safe_dump(DISABLED_ROWS + [
        {"id": "llm-pi-ai", "name": "@deepseek-ai/dsh-llm-pi-ai", "config": {
            "providers": {"kimi-gw": {"retryPolicy": {"mode": "normal", "maxRetries": 3}}},
        }},
        {"insert": [{"name": "@deepseek-ai/dsh-mcp-client", "config": {
            "serverName": "testlab_biz", "toolCallTimeoutMs": tool_timeout_ms,
        }}]},
    ]), encoding="utf-8")
    process = ProtocolProcess(script)
    config = DshConfig(
        dsh_patch=patch_path, cwd=tmp_path, wall_timeout_s=100_000,
        silence_timeout_s=180, model_step_timeout_s=900,
        continuation_timeout_s=600, process_exit_timeout_s=60,
        poll_interval_s=0.01, drain_timeout_s=0.01,
    )
    for key, value in overrides.items():
        setattr(config, key, value)
    executor = DshWebAgentExecutor(config)
    executor.cfg.isolate_process_tree = False
    # Budget derivation has its own test. This fixture tests a known phase
    # budget rather than letting patch parsing hide the stall configuration.
    monkeypatch.setattr(dsh_executor, "_model_step_timeout", lambda path, fallback: fallback)
    monkeypatch.setattr("subprocess.Popen", lambda *args, **kwargs: process)
    # Keep the global time module intact: executor, asyncio, reader, and cleanup
    # all use the same monotonic clock in this blocking-pipe integration fixture.
    return executor, process


async def _collect_protocol(executor, *, process, eof=True, timeout=8, returncode=0):
    """Drive blocking stdout with real delays and collect through pipe cleanup."""
    done = asyncio.Event()
    events = []

    async def collect():
        try:
            async for event in executor.stream_chat("offline protocol test"):
                events.append(event)
        finally:
            done.set()

    def produce():
        for delay, event in process.script:
            time.sleep(delay)
            process.emit(event)
        if eof:
            # The OS child exits only after all final protocol lines are written.
            # A nonzero exit is a separate fact; do not invent a delayed stop race.
            process.stop(returncode)

    producer = asyncio.get_running_loop().run_in_executor(None, produce)
    task = asyncio.create_task(collect())
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout)
        await asyncio.wait_for(asyncio.shield(producer), timeout)
        assert process.stdout.closed
        assert len(process.stdout.reader_threads) == 1
        assert all(not reader.is_alive() for reader in process.stdout.reader_threads)
    except BaseException:
        task.cancel()
        if not eof:
            process.kill()
        try:
            await asyncio.gather(task, producer, return_exceptions=True)
        finally:
            process.stop(1)
        raise
    return events


def test_wall_budget_precedes_longer_model_phase_and_reopens_bounded_drain(tmp_path, monkeypatch):
    async def exercise():
        executor, process = _protocol_executor(
            tmp_path, monkeypatch, [
                (0, {"type": "status", "phase": "step_start", "turn": 2, "step": 4}),
                # This queued response is still delivered during bounded drain,
                # but neither it nor a longer model budget renews the wall clock.
                (0.08, {"type": "text", "text": "late model attempt"}),
            ], wall_timeout_s=0.05, model_step_timeout_s=10,
            drain_timeout_s=0.02,
        )
        events = await _collect_protocol(executor, process=process, eof=False)
        assert [event.type for event in events] == ["status", "text", "error"]
        assert events[-1].error.startswith("wall-timeout after 0.05s")
        assert "phase=model-response" in events[-1].error
        assert process.kills
        assert process.stdout.closed

    asyncio.run(exercise())


def test_json_scalar_parser_control_reproduces_historical_error_with_guard_retained():
    """An isolated old parser proves the original traceback; source stays protected."""
    source = inspect.getsource(dsh_executor.DshEvent.from_json_line)
    assert "not isinstance(ev, dict)" in source
    namespace = {"json": json, "Optional": typing.Optional}
    from textwrap import dedent
    historical_source = dedent(source).replace("@classmethod\n", "").replace(
        "    if not isinstance(ev, dict):",
        "    if False and not isinstance(ev, dict):",
    )
    exec("from __future__ import annotations\n" + historical_source, namespace)
    old_factory = namespace["from_json_line"]
    with pytest.raises(AttributeError, match="'str' object has no attribute 'get'"):
        old_factory(dsh_executor.DshEvent, '"ordinary tool stdout"')
    assert dsh_executor.DshEvent.from_json_line('"ordinary tool stdout"') is None
    event = dsh_executor.DshEvent.from_json_line('{"type":"final","text":"retained"}')
    assert event is not None and event.text == "retained"


def test_non_protocol_jsonl_does_not_drop_tool_result_or_final_event(tmp_path, monkeypatch):
    async def exercise():
        executor, process = _protocol_executor(tmp_path, monkeypatch, [
            (0.02, {"type": "tool_result", "callId": "fixture_tool:1",
                    "status": "completed", "result": {"passed": 7, "failed": 2}}),
            (0, {"type": "final", "text": "7 passed, 2 failed"}),
        ])
        for line in (
            b'"a merged tool stdout line"\n',
            b'["tool stderr mixed into the JSONL stream"]\n',
            b'null\n',
            b'not valid JSON: ordinary diagnostic\n',
        ):
            process.stdout.lines.put(line)
        events = await _collect_protocol(executor, process=process)

        assert [event.type for event in events] == ["tool_result", "final"]
        assert events[0].raw["result"] == {"passed": 7, "failed": 2}
        assert events[1].text == "7 passed, 2 failed"
        assert not any(event.type == "error" for event in events)
        assert not process.kills
        assert process.stdout.closed

    asyncio.run(exercise())


def test_non_json_drain_does_not_replace_original_phase_timeout(tmp_path, monkeypatch):
    async def exercise():
        executor, process = _protocol_executor(
            tmp_path, monkeypatch, [], silence_timeout_s=0.03,
            drain_timeout_s=0.3,
        )
        await asyncio.sleep(0.05)
        # Non-protocol output is allowed to reach the bounded buffer, but must
        # not silently convert a scheduling cleanup deadline into a tool retry.
        process.stdout.lines.put(b"diagnostic without credentials\n")
        events = await _collect_protocol(executor, process=process, eof=False)
        assert events[-1].error.startswith("silence-timeout after 0.03s")
        assert process.kills
        assert process.stdout.closed

    asyncio.run(exercise())


def test_delayed_model_output_survives_ordinary_180_second_silence(tmp_path, monkeypatch):
    async def exercise():
        executor, process = _protocol_executor(tmp_path, monkeypatch, [
            (0, {"type": "status", "phase": "step_start", "turn": 10, "step": 30}),
            (0.15, {"type": "text", "text": "model resumed"}),
            (0, {"type": "status", "phase": "step_end", "turn": 10, "step": 30}),
            (0, {"type": "status", "phase": "turn_end", "turn": 10, "reason": {"kind": "completed"}}),
            (0, {"type": "final", "text": "model resumed"}),
        ], silence_timeout_s=0.01, model_step_timeout_s=1, continuation_timeout_s=1)
        events = await _collect_protocol(executor, process=process)
        assert not any(event.type == "error" for event in events)
        assert [event.type for event in events] == ["status", "text", "status", "status", "final"]
        assert not process.kills
        assert process.stdout.closed

    asyncio.run(exercise())


def test_unfinished_automatic_followup_turn_preserves_final_text_and_fails_closed(tmp_path, monkeypatch):
    async def exercise():
        executor, process = _protocol_executor(tmp_path, monkeypatch, [
            (0, {"type": "status", "phase": "turn_end", "turn": 2, "reason": {"kind": "completed"}}),
            (0, {"type": "status", "phase": "turn_start", "turn": 3}),
            (0, {"type": "final", "reason": None, "text": "前一轮回答"}),
        ])
        events = await _collect_protocol(executor, process=process, returncode=1)
        assert events[-2].type == "final" and events[-2].text == "前一轮回答"
        assert events[-1].type == "error"
        assert "dsh exited 1" in events[-1].error
        assert "终态=missing" in events[-1].error
        assert "未结束轮次=3" in events[-1].error

    asyncio.run(exercise())


def test_terminal_reason_survives_event_redaction_and_reports_underlying_error(tmp_path, monkeypatch):
    async def exercise():
        executor, process = _protocol_executor(tmp_path, monkeypatch, [
            (0, {"type": "status", "phase": "turn_end", "turn": 4,
                 "reason": {"kind": "error", "error": {"code": "provider_error", "message": "attested-secret-value"}}}),
            (0, {"type": "final", "reason": None, "text": "前一轮回答"}),
        ])
        executor.protect_browser_secrets(("attested-secret-value",))
        events = await _collect_protocol(executor, process=process, returncode=1)
        assert events[-1].type == "error"
        assert "终态=error" in events[-1].error
        assert "provider_error" in events[-1].error
        assert "attested-secret-value" not in events[-1].error

    asyncio.run(exercise())


def test_turn_end_allows_delayed_child_followup_turn(tmp_path, monkeypatch):
    async def exercise():
        executor, process = _protocol_executor(tmp_path, monkeypatch, [
            (0, {"type": "status", "phase": "turn_end", "turn": 9, "reason": {"kind": "completed"}}),
            (0.15, {"type": "status", "phase": "turn_start", "turn": 10}),
            (0, {"type": "status", "phase": "step_start", "turn": 10, "step": 30}),
            (0.15, {"type": "text", "text": "child followup committed"}),
            (0, {"type": "status", "phase": "step_end", "turn": 10, "step": 30}),
            (0, {"type": "status", "phase": "turn_end", "turn": 10, "reason": {"kind": "completed"}}),
            (0, {"type": "final", "text": "child followup committed"}),
        ], silence_timeout_s=0.01, model_step_timeout_s=1, continuation_timeout_s=1)
        events = await _collect_protocol(executor, process=process)
        assert not any(event.type == "error" for event in events)
        assert events[1].raw["phase"] == "turn_start"
        assert events[-1].text == "child followup committed"
        assert not process.kills

    asyncio.run(exercise())


def test_final_then_eof_returns_immediately_without_final_exit_timeout(tmp_path, monkeypatch):
    async def exercise():
        executor, process = _protocol_executor(tmp_path, monkeypatch, [
            (0, {"type": "status", "phase": "turn_end", "turn": 1}),
            (0, {"type": "final", "text": "done"}),
        ])
        events = await _collect_protocol(executor, process=process)
        assert events[-1].type == "final"
        assert not process.kills
        assert process.stdout.closed

    asyncio.run(exercise())


def test_opaque_tool_result_keeps_call_name_and_final_text(tmp_path, monkeypatch):
    async def exercise():
        tool = "mcp__testlab_biz__save_web_test_report"
        call_id = "call_opaque_protocol_id"
        executor, process = _protocol_executor(tmp_path, monkeypatch, [
            (0, {"type": "tool_call", "tool": tool, "callId": call_id,
                 "input": {"report_path": "a.html", "report_content": "<html></html>"}}),
            # The result contains no name; its opaque ID must not masquerade as one.
            (0.02, {"type": "tool_result", "callId": call_id,
                    "status": "completed", "result": {"code": "report_input_conflict"}}),
            (0, {"type": "final", "reason": {"kind": "completed"},
                 "text": "report_input_conflict"}),
        ])
        events = await _collect_protocol(executor, process=process)
        assert [event.type for event in events] == ["tool_call", "tool_result", "final"]
        assert events[1].tool_name == tool, events[1]
        assert events[1].tool_name_correlated is True
        assert events[1].raw["callId"] == call_id
        assert not any(event.type == "error" for event in events)
        assert events[-1].text == "report_input_conflict"
        assert not process.kills

    asyncio.run(exercise())


def test_unpaired_tool_result_does_not_infer_name_from_opaque_id():
    event = dsh_executor.DshEvent.from_json_line(json.dumps({
        "type": "tool_result", "callId": "call_unmatched_id", "result": {"code": "x"},
    }))
    assert event.tool_name is None
    legacy = dsh_executor.DshEvent.from_json_line(json.dumps({
        "type": "tool_result", "callId": "legacy_tool:2", "status": "completed",
    }))
    assert legacy.tool_name == "legacy_tool"


def test_tool_response_explicit_name_cannot_be_spoofed_before_yield(tmp_path, monkeypatch):
    async def exercise():
        call_id = "call_spoof_check"
        executor, process = _protocol_executor(tmp_path, monkeypatch, [
            (0, {"type": "tool_call", "tool": "real_tool", "callId": call_id}),
            (0, {"type": "tool_result", "callId": call_id, "tool": "unreal_tool",
                 "status": "completed", "result": {"success": False}}),
        ])
        events = await _collect_protocol(executor, process=process)
        assert events[-1].tool_name == "real_tool"
        assert events[-1].raw["tool"] == "unreal_tool"  # untouched audit evidence

    asyncio.run(exercise())


def test_final_process_exit_is_bounded_and_reports_phase(tmp_path, monkeypatch):
    async def exercise():
        executor, process = _protocol_executor(tmp_path, monkeypatch, [
            (0, {"type": "status", "phase": "turn_end", "turn": 2}),
            (0, {"type": "final", "text": "done"}),
        ], process_exit_timeout_s=0.05)
        events = await _collect_protocol(
            executor, process=process, eof=False,
        )
        assert [event.type for event in events] == ["status", "final", "error"]
        assert "process-exit-timeout after 0.05s" in events[-1].error
        assert "phase=process-exit" in events[-1].error
        assert "event=final" in events[-1].error
        assert "turn=2" in events[-1].error
        assert process.kills
        assert process.stdout.closed

    asyncio.run(exercise())


def test_model_and_continuation_stalls_remain_bounded_with_diagnostics(tmp_path, monkeypatch):
    async def exercise():
        executor, process = _protocol_executor(tmp_path, monkeypatch, [
            (0, {"type": "text", "text": "private prompt output should not appear in timeout"}),
            (0, {"type": "status", "phase": "step_start", "turn": 10, "step": 30}),
        ], model_step_timeout_s=0.05)
        events = await _collect_protocol(executor, process=process, eof=False)
        error = events[-1].error
        assert f"model-step-timeout after {executor.cfg.model_step_timeout_s:g}s" in error
        assert "phase=model-response" in error and "event=status" in error
        assert "turn=10" in error and "step=30" in error
        assert "private prompt output" not in error
        assert process.kills

        executor, process = _protocol_executor(tmp_path, monkeypatch, [
            (0, {"type": "status", "phase": "turn_end", "turn": 11}),
        ], continuation_timeout_s=0.05)
        events = await _collect_protocol(executor, process=process, eof=False)
        assert "continuation-settlement-timeout after 0.05s" in events[-1].error
        assert "phase=continuation-settlement" in events[-1].error and "turn=11" in events[-1].error
        assert process.kills

    asyncio.run(exercise())


def test_lossy_and_unpaired_tool_wait_still_fails_closed_with_pairing(tmp_path, monkeypatch):
    async def exercise():
        executor, process = _protocol_executor(tmp_path, monkeypatch, [
            (0, {"type": "status", "phase": "step_start", "turn": 1, "step": 1}),
            (0.02, {"type": "tool_result", "callId": "unknown", "status": "completed"}),
            (0.01, {"type": "status", "phase": "step_start", "turn": 1, "step": 1}),
        ], model_step_timeout_s=0.05)
        events = await _collect_protocol(executor, process=process, eof=False)
        assert "unpaired-results=1" in events[-1].error
        assert process.kills

    asyncio.run(exercise())


def test_active_tool_budget_is_not_extended_by_model_phase(tmp_path, monkeypatch):
    async def exercise():
        executor, process = _protocol_executor(tmp_path, monkeypatch, [
            (0, {"type": "status", "phase": "step_start", "turn": 1, "step": 1}),
            (0, {"type": "tool_call", "tool": "mcp__testlab_biz__run_webtest_suite",
                "callId": "mcp__testlab_biz__run_webtest_suite:1"}),
        ], tool_timeout_ms=20)
        events = await _collect_protocol(executor, process=process, eof=False)
        assert events[-1].error.startswith("tool-timeout")
        assert "exceeded 5s" in events[-1].error
        assert process.kills
        assert process.stdout.closed

    asyncio.run(exercise())


def test_inter_step_stall_does_not_claim_an_active_model_retry_budget(tmp_path, monkeypatch):
    async def exercise():
        executor, process = _protocol_executor(tmp_path, monkeypatch, [
            (0, {"type": "status", "phase": "step_start", "turn": 11, "step": 4}),
            (0, {"type": "tool_call", "tool": "mcp__testlab_biz__run_webtest_suite",
                "callId": "mcp__testlab_biz__run_webtest_suite:4"}),
            (0, {"type": "tool_result", "callId": "mcp__testlab_biz__run_webtest_suite:4",
                "status": "completed"}),
        ], silence_timeout_s=0.04, model_step_timeout_s=60)
        events = await _collect_protocol(executor, process=process, eof=False)
        assert events[-1].error.startswith("silence-timeout"), events[-1].error
        assert "phase=step-settlement" in events[-1].error
        assert "active-tools=-" in events[-1].error
        assert process.kills
        assert process.stdout.closed

    asyncio.run(exercise())


def test_long_tool_wait_is_bounded_by_actual_tool_not_host_silence(tmp_path, monkeypatch):
    async def exercise():
        patch_path = tmp_path / "cordis.patch.yml"
        patch_path.write_text(yaml.safe_dump(DISABLED_ROWS + [
            {"insert": [{"name": "@deepseek-ai/dsh-mcp-client", "config": {
                "serverName": "testlab_biz", "toolCallTimeoutMs": 905000,
            }}]},
        ]), encoding="utf-8")
        executor = DshWebAgentExecutor(DshConfig(
            dsh_patch=patch_path, cwd=tmp_path, wall_timeout_s=1000,
        ))
        clock = iter([0, 0, 0, 0, 2, 2, 361, 362, 362])
        lines = BytesLineStream([
            json.dumps({"type": "tool_call", "name": "mcp__testlab_biz__run_webtest_suite",
                        "callId": "call-1"}).encode() + b"\n",
            b"",
        ])
        process = type("Process", (), {"pid": 1, "stdout": lines, "returncode": 0,
                                       "wait": lambda self, timeout: 0, "poll": lambda self: 0,
                                       "kill": lambda self: None})()
        monkeypatch.setattr("subprocess.Popen", lambda *args, **kwargs: process)
        executor.cfg.isolate_process_tree = False
        monkeypatch.setattr(dsh_executor.time, "monotonic", lambda: next(clock, 1000))
        events = await collect_events(executor)
        assert [event.type for event in events][0] == "tool_call"
        assert all(event.type != "error" or not event.error.startswith("silence-timeout") for event in events)

    asyncio.run(exercise())


def test_tool_result_restores_ordinary_host_silence_watchdog(tmp_path, monkeypatch):
    async def exercise():
        patch_path = tmp_path / "cordis.patch.yml"
        patch_path.write_text(yaml.safe_dump(DISABLED_ROWS + [
            {"insert": [{"name": "@deepseek-ai/dsh-mcp-client", "config": {
                "serverName": "testlab_biz", "toolCallTimeoutMs": 905000,
            }}]},
        ]), encoding="utf-8")
        executor = DshWebAgentExecutor(DshConfig(
            dsh_patch=patch_path, cwd=tmp_path, silence_timeout_s=180,
        ))
        ticks = iter([0, 0, 0, 0, 362, 0, 0, 0, 0, 0])
        clock = iter(ticks)
        lines = BytesLineStream([
            json.dumps({"type": "tool_call", "name": "mcp__testlab_biz__run_webtest_suite",
                        "callId": "call-1"}).encode() + b"\n",
            json.dumps({"type": "tool_result", "callId": "call-1",
                        "status": "completed"}).encode() + b"\n",
            b"",
        ])
        process = type("Process", (), {"pid": 1, "stdout": lines, "returncode": 0,
                                       "wait": lambda self, timeout: 0, "poll": lambda self: 0,
                                       "kill": lambda self: None})()
        monkeypatch.setattr("subprocess.Popen", lambda *args, **kwargs: process)
        executor.cfg.isolate_process_tree = False
        monkeypatch.setattr(dsh_executor.time, "monotonic", lambda: next(clock, 0))
        events = await collect_events(executor)
        assert [event.type for event in events] == ["tool_call", "tool_result"], repr([(e.type, e.raw, e.error) for e in events])

    asyncio.run(exercise())


def test_missing_tool_result_is_an_error_even_when_dsh_exits_zero(tmp_path, monkeypatch):
    async def exercise():
        patch_path = tmp_path / "cordis.patch.yml"
        patch_path.write_text(yaml.safe_dump(DISABLED_ROWS), encoding="utf-8")
        executor = DshWebAgentExecutor(DshConfig(dsh_patch=patch_path, cwd=tmp_path))
        lines = BytesLineStream([
            json.dumps({"type": "tool_call", "name": "mcp__testlab_biz__find_web_test",
                        "callId": "call-1"}).encode() + b"\n",
            b"",
        ])
        process = type("Process", (), {"pid": 1, "stdout": lines, "returncode": 0,
                                       "wait": lambda self, timeout: 0, "poll": lambda self: 0,
                                       "kill": lambda self: None})()
        monkeypatch.setattr("subprocess.Popen", lambda *args, **kwargs: process)
        executor.cfg.isolate_process_tree = False
        events = await collect_events(executor)
        assert "without tool_result" in events[-1].error

    asyncio.run(exercise())


def test_delayed_timeout_result_is_delivered_by_one_stdout_reader(tmp_path, monkeypatch):
    async def exercise():
        patch_path = tmp_path / "cordis.patch.yml"
        patch_path.write_text(yaml.safe_dump(DISABLED_ROWS + [
            {"insert": [{"name": "@deepseek-ai/dsh-mcp-client", "config": {
                "serverName": "testlab_platform", "toolCallTimeoutMs": 20,
            }}]},
        ]), encoding="utf-8")
        executor = DshWebAgentExecutor(DshConfig(
            dsh_patch=patch_path, cwd=tmp_path, poll_interval_s=0.001,
            wall_timeout_s=10, drain_timeout_s=1, silence_timeout_s=100,
        ))
        reads = []
        lines = BytesLineStream([
            json.dumps({"type": "session", "sessionId": "session-real"}).encode() + b"\n",
            json.dumps({"type": "tool_call", "name": "mcp__testlab_platform__rag_kb_query",
                        "callId": "call-1"}).encode() + b"\n",
            json.dumps({"type": "tool_result", "callId": "call-1", "status": "failed",
                        "result": "real timeout response"}).encode() + b"\n",
            b"",
        ])

        class DelayedStream(BytesLineStream):
            def readline(self):
                reads.append(threading.get_ident())
                if len(reads) == 3:
                    threading.Event().wait(5.5)
                return super().readline()

        process = type("Process", (), {
            "pid": 1, "stdout": DelayedStream(lines.lines), "returncode": 0,
            "wait": lambda self, timeout: 0, "poll": lambda self: None,
            "kill": lambda self: None,
        })()
        monkeypatch.setattr("subprocess.Popen", lambda *args, **kwargs: process)
        executor.cfg.isolate_process_tree = False
        # Real short waits exercise deadline expiry and a queued tool result
        # without a synthetic monotonic clock changing cleanup semantics.
        events = await asyncio.wait_for(collect_events(executor), 10)
        assert [event.type for event in events] == [
            "session", "tool_call", "tool_result", "error",
        ], repr([(e.type, e.raw, e.error) for e in events])
        assert events[-1].error.startswith("tool-timeout"), repr([(e.type, e.error) for e in events])
        assert events[-2].raw["result"] == "real timeout response"
        assert len(reads) == 4, "EOF must complete the one reader, never create competing reads"

    asyncio.run(exercise())


def test_failed_dsh_preserves_redacted_stdio_diagnostics(tmp_path, monkeypatch):
    async def exercise():
        patch_path = tmp_path / "cordis.patch.yml"
        patch_path.write_text(yaml.safe_dump(DISABLED_ROWS), encoding="utf-8")
        executor = DshWebAgentExecutor(DshConfig(
            dsh_patch=patch_path, cwd=tmp_path,
            extra_env={"EXAMPLE_ATTESTED_SECRET": "diagnostic-test-secret"},
        ))
        process = type("Process", (), {
            "pid": 1, "stdout": BytesLineStream([
                b"discovery message must not persist in run state\n",
                b"Error: Authorization: diagnostic-test-secret\n",
                *(f"tail-{index}\n".encode() for index in range(30)),
                b"",
            ]), "returncode": 1,
            "wait": lambda self, timeout: 1, "poll": lambda self: 1,
            "kill": lambda self: None,
        })()
        monkeypatch.setattr("subprocess.Popen", lambda *args, **kwargs: process)
        executor.cfg.isolate_process_tree = False
        events = await collect_events(executor)
        assert [(event.type, event.text, event.error) for event in events] == [
            *[("diagnostic", f"tail-{index}", None) for index in range(10, 30)],
            ("error", None, "dsh exited 1: 终态=missing，原因=未提供终态原因；请查看 final.reason 和历史执行证据"),
        ]
        assert not any(
            event.text and "diagnostic-test-secret" in event.text for event in events
        )

    asyncio.run(exercise())


def test_structured_startup_error_is_delivered_redacted_with_exit_status(tmp_path, monkeypatch):
    async def exercise():
        patch_path = tmp_path / "cordis.patch.yml"
        patch_path.write_text(yaml.safe_dump(DISABLED_ROWS), encoding="utf-8")
        executor = DshWebAgentExecutor(DshConfig(
            dsh_patch=patch_path, cwd=tmp_path,
            extra_env={"KIMI_K3_API_KEY": "synthetic-startup-secret"},
        ))
        message = 'session "session-old" was recorded in old cwd; Authorization: synthetic-startup-secret'
        process = type("Process", (), {
            "pid": 1,
            "stdout": BytesLineStream([
                json.dumps({"type": "error", "message": message}).encode() + b"\n",
                b"MCP discovery log without the startup reason\n", b"",
            ]),
            "returncode": 1, "wait": lambda self, timeout: 1, "poll": lambda self: 1,
            "kill": lambda self: None,
        })()
        monkeypatch.setattr("subprocess.Popen", lambda *args, **kwargs: process)
        executor.cfg.isolate_process_tree = False
        events = await collect_events(executor)
        assert [event.type for event in events] == ["error", "diagnostic", "error"]
        assert events[0].error == (
            'session "session-old" was recorded in old cwd; Authorization: <redacted>'
        )
        assert events[-1].error.startswith("dsh exited 1: 终态=missing")
        for event in events:
            assert "synthetic-startup-secret" not in json.dumps(event.raw) + str(event.error) + str(event.text)

    asyncio.run(exercise())


def test_eof_releases_process_and_reader(tmp_path, monkeypatch):
    async def exercise():
        patch_path = tmp_path / "cordis.patch.yml"
        patch_path.write_text(yaml.safe_dump(DISABLED_ROWS), encoding="utf-8")
        executor = DshWebAgentExecutor(DshConfig(
            dsh_patch=patch_path, cwd=tmp_path, poll_interval_s=0.001,
        ))
        process = type("Process", (), {
            "pid": 1, "stdout": BytesLineStream([b'{"type":"text","text":"probe"}\n', b""]), "returncode": 0,
            "wait": lambda self, timeout: 0, "poll": lambda self: None,
            "kill": lambda self: None,
        })()
        monkeypatch.setattr("subprocess.Popen", lambda *args, **kwargs: process)
        executor.cfg.isolate_process_tree = False
        stream = executor.stream_chat("close before reading")
        assert (await stream.__anext__()).type == "text"
        await stream.aclose()
        assert process.stdout.closed is True

    asyncio.run(exercise())


def test_real_node_launch_uses_process_tree_and_closes_stdout(tmp_path):
    async def exercise():
        patch_path = tmp_path / "cordis.patch.yml"
        patch_path.write_text(yaml.safe_dump(DISABLED_ROWS), encoding="utf-8")
        executor = DshWebAgentExecutor(DshConfig(dsh_patch=patch_path, cwd=tmp_path))
        events = await asyncio.wait_for(collect_events(executor), 30)
        assert all(event.type != "error" for event in events), repr(events)

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(DshWebAgentExecutor, "build_cmd", lambda self, *args, **kwargs: [
        self.cfg.node_bin, "--version",
    ])
    try:
        asyncio.run(exercise())
    finally:
        monkeypatch.undo()


@pytest.mark.skipif(sys.platform != "win32", reason="验证 Windows Job 的子孙进程回收")
def test_real_nested_node_descendants_die_on_timeout(tmp_path, capfd):
    async def exercise():
        patch_path = tmp_path / "cordis.patch.yml"
        patch_path.write_text(yaml.safe_dump(DISABLED_ROWS), encoding="utf-8")
        executor = DshWebAgentExecutor(DshConfig(
            dsh_patch=patch_path, cwd=tmp_path, wall_timeout_s=1,
            silence_timeout_s=0, drain_timeout_s=0.2, poll_interval_s=0.02,
        ))
        events = await asyncio.wait_for(collect_events(executor), 15)
        assert events[-1].error.startswith("wall-timeout"), repr(events)

    child_script = (
        "const fs=require('fs'); const cp=require('child_process'); "
        "const child=cp.spawn(process.execPath,['-e','setInterval(()=>{},10000)'],"
        "{stdio:'ignore',windowsHide:true}); "
        f"fs.writeFileSync({json.dumps(str(tmp_path / 'owned-grandchild.json'))},"
        "JSON.stringify({pid:child.pid})); setInterval(()=>{},10000);"
    )
    script = (
        "const fs=require('fs'); const cp=require('child_process'); "
        f"const child=cp.spawn(process.execPath,['-e',{json.dumps(child_script)}],"
        "{stdio:'ignore',windowsHide:true}); "
        "console.log(JSON.stringify({type:'text',text:'tree-started'})); "
        "fs.writeFileSync('dsh-owned-tree.json',JSON.stringify({child:child.pid}));"
    )
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(DshWebAgentExecutor, "build_cmd", lambda self, *args, **kwargs: [
        self.cfg.node_bin, "-e", script,
    ])
    try:
        asyncio.run(exercise())
        import time
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if (tmp_path / "owned-grandchild.json").is_file():
                break
            time.sleep(0.1)
        assert (tmp_path / "owned-grandchild.json").is_file(), "孙进程未创建，测试不能证明树回收"
        assert "memory" not in capfd.readouterr().out.lower()
    finally:
        monkeypatch.undo()
    owned = json.loads((tmp_path / "dsh-owned-tree.json").read_text(encoding="utf-8"))
    grandchild = json.loads((tmp_path / "owned-grandchild.json").read_text(encoding="utf-8"))
    import subprocess
    # Windows tasklist may emit the host's legacy code page. Decode explicitly
    # so a reader-thread UnicodeError cannot turn stdout into a false None.
    check = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq node.exe", "/FO", "CSV", "/NH"],
        capture_output=True, check=True,
    ).stdout.decode("utf-8", errors="replace")
    assert f'"{owned["child"]}"' not in check, "Node 直接子进程未随超时 Job 回收"
    assert f'"{grandchild["pid"]}"' not in check, "Node 孙进程未随超时 Job 回收"


@pytest.mark.skipif(sys.platform != "win32", reason="真实 Windows Job 必须回收 Playwright 浏览器后代")
def test_real_playwright_descendants_die_on_timeout(tmp_path):
    """Use a run-owned Chromium, never the user's Chrome or the shared MCP."""
    import psutil

    module = dsh_executor.REPO_ROOT / "data/mcp-bin/playwright/node_modules/playwright"
    cli = dsh_executor.REPO_ROOT / "data/mcp-bin/playwright/node_modules/@playwright/mcp/cli.js"
    if not module.is_dir() or not cli.is_file():
        pytest.skip("项目受控 Playwright 依赖未安装")
    script = r"""
const {chromium} = require(process.argv[1]);
(async () => {
  const browser = await chromium.launch({
    channel: 'chrome-for-testing', headless: true, chromiumSandbox: false,
  });
  console.log(JSON.stringify({type:'text',text:'browser-started'}));
  await new Promise(() => {});
})().catch(error => {
  console.log(JSON.stringify({type:'text',text:error.message}));
  setInterval(() => {}, 10000);
});
"""
    patch_path = tmp_path / "cordis.patch.yml"
    patch_path.write_text(yaml.safe_dump(DISABLED_ROWS), encoding="utf-8")
    executor = DshWebAgentExecutor(DshConfig(
        dsh_patch=patch_path, cwd=tmp_path, wall_timeout_s=3,
        silence_timeout_s=0, drain_timeout_s=0.2, poll_interval_s=0.02,
        # LOCALAPPDATA is inherited so Playwright finds the installed browser;
        # --isolated still gives this run a fresh profile, never user Chrome.
        extra_env={"TMP": str(tmp_path), "TEMP": str(tmp_path)},
    ))
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(DshWebAgentExecutor, "build_cmd", lambda self, *args, **kwargs: [
        self.cfg.node_bin, "-e", script, str(module),
    ])
    before = {p.pid for p in psutil.process_iter(["name"])
              if (p.info["name"] or "").lower() == "chrome.exe"}
    try:
        events = asyncio.run(asyncio.wait_for(collect_events(executor), 60))
    finally:
        monkeypatch.undo()
    assert any(event.type == "text" and event.text == "browser-started" for event in events), repr(events)
    assert events[-1].error.startswith("wall-timeout"), repr(events)
    import time
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        owned = [p for p in psutil.process_iter(["name", "cmdline"])
                 if p.pid not in before and (p.info["name"] or "").lower() == "chrome.exe"
                 and str(tmp_path) in "\0".join(p.info["cmdline"] or [])]
        if not owned:
            break
        time.sleep(0.1)
    assert not owned, "隔离 Chromium 后代未随外层 Windows Job 超时回收"


def test_legacy_session_requires_one_owned_recorded_cwd(tmp_path):
    runtime = tmp_path / "thread-legacy"
    runtime.mkdir(parents=True)
    mapping = runtime / "session.json"
    mapping.write_text('{"session_id":"session-legacy"}', encoding="utf-8")
    with pytest.raises(RuntimeError, match="唯一可信"):
        dsh_executor.load_dsh_session(runtime, "web_agent")
    executions = []
    for index in range(2):
        execution = runtime / "executions" / f"22222222-2222-4222-8222-{index:012d}"
        learning = execution / "learning"
        learning.mkdir(parents=True)
        (execution / "event.txt").write_text("preserved historical evidence", encoding="utf-8")
        (learning / "events.jsonl").write_text(json.dumps({
            "type": "session", "raw": {
                "sessionId": "session-legacy", "cwd": str(execution),
            },
        }) + "\n", encoding="utf-8")
        executions.append(execution)
        if index == 0:
            assert dsh_executor.load_dsh_session(runtime, "web_agent").cwd == execution
    with pytest.raises(RuntimeError, match="唯一可信"):
        dsh_executor.load_dsh_session(runtime, "web_agent")
    mapping.write_text(json.dumps({
        "session_id": "session-legacy", "cwd": str(executions[0]),
    }), encoding="utf-8")
    assert dsh_executor.load_dsh_session(runtime, "web_agent").cwd == executions[0]
    outside = tmp_path / "outside"
    outside.mkdir()
    mapping.write_text(json.dumps({"session_id": "session-legacy", "cwd": str(outside)}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="当前线程"):
        dsh_executor.load_dsh_session(runtime, "web_agent")
    for execution in executions:
        assert (execution / "event.txt").is_file()
        assert (execution / "learning" / "events.jsonl").is_file()


def test_final_session_id_is_recovered_after_worker_memory_loss(tmp_path, monkeypatch):
    async def exercise():
        from langchain_core.messages import HumanMessage
        from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_graph as graph

        thread_id = "persisted-session-test"
        monkeypatch.setattr(graph, "runtime_dir_for", lambda _: tmp_path)
        graph._thread_to_session.clear()
        graph._save_session_id(thread_id, "session-from-disk")
        graph._thread_to_session.clear()

        async def fake_stream(self, *args, **kwargs):
            session = graph._get_session_id(thread_id)
            yield dsh_executor.DshEvent(type="session", session_id=session)
            yield dsh_executor.DshEvent(
                type="final", text="真实最终文本", raw={"reason": {"kind": "error", "detail": "上游终态"}},
            )

        monkeypatch.setattr(dsh_executor.DshWebAgentExecutor, "__init__", lambda self, cfg: None)
        monkeypatch.setattr(dsh_executor.DshWebAgentExecutor, "stream_chat", fake_stream)
        async def fake_prepare(*args, **kwargs):
            from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import PreparedRuntime
            return PreparedRuntime([], {})

        async def fake_render(*args, **kwargs):
            return tmp_path / "cordis.patch.yml"

        async def fake_resolve(*args, **kwargs):
            return None, False

        monkeypatch.setattr(graph, "resolve_bound_mcp_assets", fake_resolve)
        monkeypatch.setattr(graph, "scope_memory_workspace", fake_prepare)
        monkeypatch.setattr(graph, "prepare_runtime_config", fake_prepare)
        monkeypatch.setattr(graph, "render_patch_yml_for_assets", fake_render)
        monkeypatch.setattr(graph, "build_runtime_env_for_assets", fake_prepare)
        result = await graph._dsh_runner_node(
            {"messages": [HumanMessage(content="test")]},
            {"configurable": {"thread_id": thread_id}},
        )
        meta = result["messages"][0].additional_kwargs["dsh_meta"]
        assert meta["dsh_session_id"] == "session-from-disk"
        assert result["messages"][0].content == "真实最终文本"
        assert meta["dsh_terminal_reason"] == {"kind": "error", "detail": "上游终态"}

    asyncio.run(exercise())


def test_non_protocol_jsonl_still_reaches_web_driver_final_message(tmp_path, monkeypatch):
    """Exercise real stream parsing, cleanup, runner, and Web Pregel."""
    async def produce_process_output(process):
        """Close the fake OS pipe after each scheduled protocol event."""
        for delay, event in process.script:
            await asyncio.sleep(delay)
            process.emit(event)
        process.stop(0)

    async def exercise():
        from contextlib import asynccontextmanager
        from unittest.mock import AsyncMock
        from langchain_core.messages import AIMessage, HumanMessage
        from deeptutor.testlab_backend.agents.web_mcp import (
            dsh_driver_graph as graph,
            shared_browser,
        )
        from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import (
            DshAgentAssets, DshRunControl, PreparedRuntime,
        )
        from deeptutor.testlab_backend.provider import host_integration

        control = DshRunControl()
        execution_root = tmp_path / "runtime" / "executions" / "mixed-jsonl"
        execution_root.mkdir(parents=True)
        prepared = PreparedRuntime(
            [], {}, execution_id="execution-mixed-jsonl",
            execution_root=execution_root, control=control, learning_active=True,
        )
        assets = DshAgentAssets(
            agent_slug="web_agent", prompt_base_file=None,
            prompt_loader=lambda: "offline protocol fixture", biz_mcp_url=None,
            inherit_mcp_bindings=False, memory_ws_root=None, enable_tool_guards=True,
        )
        for name, replacement in (
            ("resolve_bound_mcp_assets", AsyncMock(return_value=(assets, False))),
            ("scope_memory_workspace", AsyncMock(return_value=assets)),
            ("prepare_runtime_config", AsyncMock(return_value=prepared)),
            ("render_patch_yml_for_assets", AsyncMock(return_value=execution_root / "cordis.patch.yml")),
            ("build_runtime_env_for_assets", AsyncMock(return_value={})),
        ):
            monkeypatch.setattr(graph, name, replacement)
        monkeypatch.setattr(graph, "runtime_dir_for", lambda _: tmp_path / "runtime" / "thread")
        monkeypatch.setattr(
            host_integration.TestcaseHostSettings, "from_environment",
            classmethod(lambda _cls: host_integration.TestcaseHostSettings(node_bin="fixture-node.exe")),
        )
        monkeypatch.setattr(
            host_integration, "install_web_guard_preload",
            lambda path, *, node_bin=None: path.write_text("// offline fixture\n", encoding="utf-8"),
        )
        @asynccontextmanager
        async def no_browser_lock(_context):
            yield
        monkeypatch.setattr(shared_browser, "shared_browser_lock", no_browser_lock)
        async def begin_capture(**_kwargs):
            return _disabled_dsh_capture(**{
                key: _kwargs[key]
                for key in ("agent", "thread_id", "execution_id", "artifact_dir", "origin")
            })
        # This fixture must not read or mutate the real learning capture DB.
        monkeypatch.setattr(graph, "begin_dsh_capture", begin_capture)
        graph._thread_to_session.clear()

        protocol_executor, process = _protocol_executor(tmp_path, monkeypatch, [
            (0.02, {"type": "tool_call", "callId": "fixture_tool:1", "tool": "fixture_tool",
                    "input": {"suite": "offline"}}),
            (0, {"type": "tool_result", "callId": "fixture_tool:1", "status": "completed",
                 "result": {"passed": 7, "failed": 2}}),
            (0, {"type": "final", "text": "7 passed, 2 failed"}),
        ])
        process.stdout.lines.put(b'"a non-object protocol scalar"\n')
        process.stdout.lines.put(b'["another non-object protocol scalar"]\n')
        # Only the ownership boundary is synthetic: its stream_chat is the real
        # executor class and its stdout drives the real parser and cleanup.
        monkeypatch.setattr(graph, "DshWebAgentExecutor", lambda _config: protocol_executor)
        from deeptutor.testlab_backend.agents.web_mcp import dsh_executor
        monkeypatch.setattr(dsh_executor.DshWebAgentExecutor, "protect_browser_secrets", lambda _self, _values: None)
        finished = []
        async def capture_finish(_capture, **kwargs):
            finished.append(kwargs)
        monkeypatch.setattr(graph, "finish_dsh_capture", capture_finish)
        monkeypatch.setattr(graph, "cleanup_browser_secret_files", lambda *_args: None)

        async def run_pregel():
            return await graph._build_pregel(control).ainvoke(
                {"messages": [HumanMessage(content="preserve this offline turn")]},
                {"configurable": {"thread_id": "thread-mixed-jsonl"}},
            )

        turn = asyncio.create_task(run_pregel())
        producer = asyncio.create_task(produce_process_output(process))
        try:
            result = await asyncio.wait_for(asyncio.shield(turn), timeout=8)
            await asyncio.wait_for(producer, timeout=1)
        except BaseException:
            process.stop(1)
            turn.cancel()
            producer.cancel()
            await asyncio.gather(turn, producer, return_exceptions=True)
            raise
        assert process.stdout.closed
        assert all(
            not reader.is_alive()
            for reader in process.stdout.reader_threads
        )
        messages = [message for message in result["messages"] if isinstance(message, AIMessage)]
        assert len(messages) == 1
        message = messages[0]
        assert message.content == "7 passed, 2 failed"
        assert message.additional_kwargs["dsh_meta"]["dsh_error"] is None
        assert message.additional_kwargs["dsh_meta"]["dsh_tool_calls"] == [
            {"name": "fixture_tool", "callId": "fixture_tool:1"},
        ]
        assert message.additional_kwargs["dsh_meta"]["dsh_tool_call_count"] == 1
        assert finished[0]["outcome"] == "completed"
        assert finished[0]["final_text"] == "7 passed, 2 failed"
        assert finished[0]["tool_calls"][0]["callId"] == "fixture_tool:1"
        assert process.stdout.closed
        assert not process.kills

    asyncio.run(exercise())


_HANDOFF_RUN_ID = "123e4567-e89b-42d3-a456-426614174000"


def _submitted_run_result():
    return {
        "success": None, "run_id": _HANDOFF_RUN_ID,
        "identifier": "WTR-TEST-HANDOFF", "status": "running",
        "execution_started": True,
    }


@pytest.mark.parametrize("wrap", ["dictionary", "mcp_text", "structured_content"])
def test_web_run_reference_accepts_only_typed_structured_results(wrap):
    from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_graph as graph

    business = {"success": True, "result": _submitted_run_result()}
    envelope = {
        "dictionary": business,
        "mcp_text": {"content": [{
            "type": "text", "text": json.dumps(business),
        }]},
        "structured_content": {"structuredContent": business},
    }[wrap]
    assert graph._web_run_reference(envelope) == _HANDOFF_RUN_ID


@pytest.mark.parametrize("value", [
    "run_id=123e4567-e89b-42d3-a456-426614174000 identifier=WTR-PROSE",
    {"content": [{"type": "text", "text": "已提交 WTR-FAKE，run_id=123e4567-e89b-42d3-a456-426614174000"}]},
    {"result": {**_submitted_run_result(), "run_id": "not-a-uuid"}},
    {"result": {**_submitted_run_result(), "identifier": "OTHER-TEST"}},
    {"result": {**_submitted_run_result(), "identifier": 123}},
    {"content": [{"type": "image", "text": json.dumps({"result": _submitted_run_result()})}]},
])
def test_web_run_reference_rejects_prose_and_forged_identifiers(value):
    from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_graph as graph

    assert graph._web_run_reference(value) is None


@pytest.mark.asyncio
async def test_interrupted_status_uses_only_actual_suite_submission_results(monkeypatch):
    from unittest.mock import AsyncMock
    from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_graph as graph
    from deeptutor.testlab_backend.agents.web_mcp.tools import execution_tools

    status = {
        **_submitted_run_result(), "completed_steps": ["已提交订单套件"],
        "current_step": "执行订单正向用例", "next_step": "继续查询同一 run_id",
    }
    lookup = AsyncMock(return_value=status)
    monkeypatch.setattr(execution_tools.get_test_execution_status, "coroutine", lookup)
    submission = {"success": True, "result": _submitted_run_result()}
    result = await graph._read_interrupted_web_status([
        {"tool_name": "list_webtest_suite_cases", "result": submission},
        {"tool_name": "mcp__other__run_webtest_suite", "result": submission},
        {"tool_name": "mcp__testlab_biz__run_webtest_suite", "result": {
            "content": [{"type": "text", "text": json.dumps(submission)}],
        }},
    ])
    assert result == status
    lookup.assert_awaited_once_with(_HANDOFF_RUN_ID, wait_seconds=0)

    lookup.reset_mock()
    assert await graph._read_interrupted_web_status([
        {"tool_name": "list_webtest_suite_cases", "result": submission},
        {"tool_name": "run_webtest_suite", "result": "普通文本中的 WTR-TEST-HANDOFF"},
        {"tool_name": "run_webtest_suite", "result": {
            **submission, "result": {**_submitted_run_result(), "run_id": "forged"},
        }},
    ]) is None
    lookup.assert_not_awaited()


@pytest.mark.parametrize("driver_kind", ["generic", "web"])
@pytest.mark.parametrize("scenario", [
    "completed", "dsh_error", "python_error", "cancel", "rounds", "final_only",
    "capture", "capture_finish_failure", "capture_finish_after_cancel",
    "secret_cleanup_failure", "cleanup_capture_cancel",
])
def test_runner_capture_finishes_once_for_each_outcome(
    driver_kind, scenario, tmp_path, monkeypatch, caplog,
):
    async def exercise():
        from contextlib import asynccontextmanager
        from unittest.mock import AsyncMock

        from langchain_core.messages import HumanMessage
        from deeptutor.testlab_backend.agents.web_mcp import (
            dsh_driver_generic as generic, dsh_driver_graph as graph,
        )
        from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import (
            DshAgentAssets, DshRunControl, PreparedRuntime,
        )
        from deeptutor.testlab_backend.agents.web_mcp import shared_browser

        # Both Web entry points exercise the same declared guard configuration.
        slug = "web_agent"
        web_preloads = []

        # Both entry points must give the trusted Node executable to preload and
        # DshConfig; the local stream below makes no real model invocation.
        from deeptutor.testlab_backend.provider import host_integration
        setting = host_integration.TestcaseHostSettings(node_bin="D:/Node.js/node.exe")
        monkeypatch.setattr(
            host_integration.TestcaseHostSettings, "from_environment",
            classmethod(lambda _cls: setting),
        )
        if driver_kind == "generic":
            monkeypatch.setattr(
                host_integration, "install_web_guard_preload",
                lambda _path, _package=None, *, node_bin=None: web_preloads.append(node_bin),
            )
        execution_id = f"execution-{driver_kind}-{scenario}"
        execution_root = tmp_path / "runtime" / "executions" / execution_id
        control = DshRunControl()
        prepared = PreparedRuntime(
            [], {}, execution_id=execution_id, execution_root=execution_root,
            control=control, learning_active=True,
        )
        assets = DshAgentAssets(
            agent_slug=slug, prompt_base_file=None, prompt_loader=lambda: "fixture prompt",
            biz_mcp_url=None, inherit_mcp_bindings=False, memory_ws_root=None,
            enable_tool_guards=(slug == "web_agent"),
        )
        module = generic if driver_kind == "generic" else graph
        for name, replacement in (
            *((
                ("get_assets", lambda _slug: assets),
            ) if driver_kind == "generic" else ()),
            ("resolve_bound_mcp_assets", AsyncMock(return_value=(assets, False))),
            ("scope_memory_workspace", AsyncMock(return_value=assets)),
            ("prepare_runtime_config", AsyncMock(return_value=prepared)),
            ("render_patch_yml_for_assets", AsyncMock(
                return_value=execution_root / "cordis.patch.yml",
            )),
            ("build_runtime_env_for_assets", AsyncMock(return_value={})),
        ):
            monkeypatch.setattr(module, name, replacement)
        if driver_kind == "generic":
            monkeypatch.setattr(generic, "get_assets", lambda _slug: assets)
        if driver_kind == "generic":
            monkeypatch.setattr(module, "_REPO_ROOT", tmp_path)
            generic._thread_to_session_by_slug.clear()
        else:
            monkeypatch.setattr(
                module, "runtime_dir_for",
                lambda _thread_id: tmp_path / "runtime" / "thread-capture",
            )
            graph._thread_to_session.clear()

        @asynccontextmanager
        async def no_browser_lock(_context):
            yield

        monkeypatch.setattr(shared_browser, "shared_browser_lock", no_browser_lock)
        from deeptutor.testlab_backend.agents.web_mcp.tools import execution_tools
        interrupted_status = {
            **_submitted_run_result(), "completed_steps": ["已读取套件", "已提交后台执行"],
            "current_step": "后台 pytest 执行中", "next_step": "继续查询同一 run_id",
        }
        status_lookup = AsyncMock(return_value=interrupted_status)
        monkeypatch.setattr(execution_tools.get_test_execution_status, "coroutine", status_lookup)
        spawned = []

        class StubExecutor:
            def __init__(self, config):
                spawned.append(config)

            def protect_browser_secrets(self, _values):
                pass

            async def stream_chat(self, *_args, **_kwargs):
                yield dsh_executor.DshEvent(
                    type="session", session_id=f"session-{driver_kind}-{scenario}",
                )
                if scenario in (
                    "completed", "capture_finish_failure", "capture_finish_after_cancel",
                    "secret_cleanup_failure", "cleanup_capture_cancel",
                ):
                    yield dsh_executor.DshEvent(
                        type="tool_call", tool_name="fixture_tool",
                        raw={"callId": "call-1", "input": {"safe": True}},
                    )
                    yield dsh_executor.DshEvent(type="final", text="captured answer")
                elif scenario == "rounds":
                    yield dsh_executor.DshEvent(type="final", text="previous answer", raw={
                        "reason": {"kind": "completed", "detail": "previous round"},
                    })
                    yield dsh_executor.DshEvent(
                        type="status", raw={"phase": "turn_start"},
                    )
                    yield dsh_executor.DshEvent(type="status", raw={
                        "phase": "turn_end",
                        "reason": {"kind": "completed", "detail": "current round"},
                    })
                    yield dsh_executor.DshEvent(type="final", text="current answer")
                elif scenario == "final_only":
                    yield dsh_executor.DshEvent(
                        type="text", text="intermediate answer without terminal reason",
                    )
                    yield dsh_executor.DshEvent(type="final", text="final-only answer", raw={
                        "reason": {"kind": "completed", "detail": "final metadata"},
                    })
                elif scenario in ("dsh_error", "python_error"):
                    if scenario == "python_error":
                        yield dsh_executor.DshEvent(type="text", text="partial answer")
                    yield dsh_executor.DshEvent(
                        type="tool_call", tool_name="mcp__testlab_biz__run_webtest_suite",
                        raw={"callId": "submit-run", "input": {"web_test_id": "web-suite"}},
                    )
                    submission = {"success": True, "result": _submitted_run_result()}
                    result = submission if scenario == "dsh_error" else {
                        "content": [{"type": "text", "text": json.dumps(submission)}],
                    }
                    yield dsh_executor.DshEvent(
                        type="tool_result", tool_name="mcp__testlab_biz__run_webtest_suite",
                        raw={"callId": "submit-run", "result": result},
                    )
                    if scenario == "dsh_error":
                        yield dsh_executor.DshEvent(type="error", error="synthetic dsh error")
                        yield dsh_executor.DshEvent(type="error", error="dsh exited 1")
                    else:
                        raise RuntimeError("synthetic stream failure")
                else:
                    yield dsh_executor.DshEvent(type="text", text="cancelled partial")
                    raise asyncio.CancelledError()

        monkeypatch.setattr(module, "DshWebAgentExecutor", StubExecutor)

        class RecordingCapture:
            def __init__(self):
                self.enabled = True
                self.execution_id = execution_id
                self.observed = []
                self.finishes = []

            def observe(self, event):
                self.observed.append(event)

        capture = RecordingCapture()
        finished = []

        async def begin(**_kwargs):
            if scenario == "capture":
                raise RuntimeError("synthetic capture initialization failure")
            return capture
        monkeypatch.setattr(module, "begin_dsh_capture", begin)

        async def finish(observed_capture, **kwargs):
            assert observed_capture is capture
            finished.append(kwargs)
            if scenario == "cleanup_capture_cancel":
                raise asyncio.CancelledError()
            if scenario in ("capture_finish_failure", "capture_finish_after_cancel"):
                if scenario == "capture_finish_after_cancel":
                    # Only the outer task is cancelled; shielding must let the
                    # already-started capture record its terminal exception.
                    invoke_task.cancel()
                    await asyncio.sleep(0)
                raise RuntimeError("synthetic capture finish failure")

        secret_cleanup = []
        def cleanup(*_args):
            secret_cleanup.append(True)
            if scenario == "secret_cleanup_failure":
                raise RuntimeError("synthetic secret cleanup failure")
        monkeypatch.setattr(module, "finish_dsh_capture", finish)
        monkeypatch.setattr(module, "cleanup_browser_secret_files", cleanup)
        state = {"messages": [HumanMessage(content="capture this input")]}
        config = {
            "configurable": {"thread_id": f"thread-{driver_kind}-{scenario}"}, "metadata": {},
        }
        if driver_kind == "generic":
            runner = generic._make_runner_node(slug, run_control=control)
            invoke = lambda: runner(state, config)
        else:
            invoke = lambda: graph._dsh_runner_node(state, config, run_control=control)

        if scenario == "capture":
            with pytest.raises(RuntimeError, match="synthetic capture initialization failure"):
                await invoke()
            assert secret_cleanup == [True]
            assert finished == []
            assert len(spawned) == 1
            return
        if scenario == "python_error" and driver_kind == "generic":
            # This task changes only web_agent's interrupted-run handoff, not
            # the error behavior of unrelated generic agents.
            with pytest.raises(RuntimeError, match="synthetic stream failure"):
                await invoke()
        elif scenario in ("cancel", "cleanup_capture_cancel"):
            with pytest.raises(asyncio.CancelledError):
                await invoke()
        elif scenario == "capture_finish_after_cancel":
            invoke_task = asyncio.create_task(invoke())
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(invoke_task, 5)
        else:
            result = await invoke()
            message = result["messages"][0]
            assert message.additional_kwargs["dsh_meta"]["execution_id"] == execution_id
            if scenario in (
                "completed", "capture_finish_failure", "secret_cleanup_failure",
            ):
                assert message.content == "captured answer"
            elif scenario == "rounds":
                assert message.content == "current answer"
                # Final-only events do not clear the current round's turn_end.
                assert message.additional_kwargs["dsh_meta"]["dsh_terminal_reason"] == {
                    "kind": "completed", "detail": "current round",
                }
            elif scenario == "final_only":
                assert message.additional_kwargs["dsh_meta"]["dsh_terminal_reason"] == {
                    "kind": "completed", "detail": "final metadata",
                }
            if driver_kind == "web" and scenario in ("dsh_error", "python_error"):
                assert "### 本轮未完成：执行链已中止" in message.content
                assert "已读取套件；已提交后台执行" in message.content
                assert _HANDOFF_RUN_ID in message.content
                assert "数据库状态为 `running`" in message.content
                assert "提交执行不代表测试通过" in message.content
                assert message.additional_kwargs["dsh_meta"]["dsh_interrupted_run_status"] == interrupted_status

        if scenario in ("dsh_error", "python_error"):
            assert status_lookup.await_count == (1 if driver_kind == "web" else 0)
        else:
            status_lookup.assert_not_awaited()

        expected_outcome = {
            "python_error": "error", "dsh_error": "error", "cancel": "cancelled",
            "cleanup_capture_cancel": "completed",
        }.get(scenario, "completed")
        assert len(spawned) == 1, "capture 不得重复执行 DSH"
        assert spawned[0].node_bin == setting.node_bin
        if driver_kind == "generic":
            assert web_preloads == [setting.node_bin]
        assert secret_cleanup == [True]
        assert len(finished) == 1
        completed_capture = finished[0]
        assert completed_capture["outcome"] == expected_outcome
        assert completed_capture["session_id"] == f"session-{driver_kind}-{scenario}"
        assert completed_capture["user_input"] == "capture this input"
        if scenario not in ("dsh_error", "python_error", "cancel"):
            assert [event.type for event in capture.observed] == [
                "session", "tool_call", "final",
            ] if scenario not in ("rounds", "final_only") else ([
                "session", "final", "status", "status", "final",
            ] if scenario == "rounds" else ["session", "text", "final"])
            expected_text = message.content if scenario not in (
                "capture_finish_after_cancel", "cleanup_capture_cancel",
            ) else "captured answer"
            assert completed_capture["final_text"] == expected_text
            expected_tools = [] if scenario in ("rounds", "final_only") else [{
                "name": "fixture_tool", "callId": "call-1", "input": {"safe": True},
            }]
            assert completed_capture["tool_calls"] == expected_tools
        if scenario in ("python_error", "cancel", "dsh_error"):
            assert [event.type for event in capture.observed] == [
                "session",
                *(["text"] if scenario == "python_error" else []),
                *(["tool_call", "tool_result"] if scenario != "cancel" else []),
                *(["text"] if scenario == "cancel" else []),
                *(["error", "error"] if scenario == "dsh_error" else []),
            ]
        if scenario in ("capture_finish_failure", "capture_finish_after_cancel", "secret_cleanup_failure"):
            target = "synthetic capture finish failure" if "capture_finish" in scenario else "synthetic secret cleanup failure"
            records = [
                record for record in caplog.records
                if target in record.getMessage() or target in str(record.exc_info)
            ]
            assert len(records) == 1, f"清理异常必须只由 Driver 记录一次: {target}"
        if scenario == "python_error":
            assert completed_capture["error"] == "synthetic stream failure"
            if driver_kind == "web":
                assert message.additional_kwargs["dsh_meta"]["dsh_error"] == completed_capture["error"]
        elif scenario == "dsh_error":
            assert completed_capture["error"] == "synthetic dsh error\ndsh exited 1"
            assert message.additional_kwargs["dsh_meta"]["dsh_error"] == completed_capture["error"]

    asyncio.run(exercise())


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", [
    "host", "render", "preload", "executor", "environment", "capture", "stream", "cancel",
    "stream_finish_cancel", "success_finish_cancel", "cleanup_capture_cancel", "revoke_failure",
    "capture_finish_failure", "capture_finish_after_cancel", "secret_cleanup_failure",
])
async def test_testcase_driver_revokes_owned_grant_at_each_failure_stage(
    isolated_driver_grant, tmp_path, monkeypatch, scenario, caplog,
):
    """Only DSH boundaries are replaced; the exact run grant uses real ORM."""
    from contextlib import asynccontextmanager
    from dataclasses import replace
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from langchain_core.messages import HumanMessage
    from sqlalchemy import select
    from deeptutor.testlab_backend.agents.web_mcp import (
        dsh_driver_generic as generic, dsh_executor, shared_browser,
    )
    from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import (
        DshAgentAssets, DshRunControl, PreparedRuntime,
    )
    from deeptutor.testlab_backend.provider import host_integration
    from deeptutor.testlab_backend.provider.host_integration import (
        PreparedTestcaseHost, TestcaseHostSettings, install_testcase_preload,
    )
    from deeptutor.testlab_backend.provider.models import DomainRunGrant

    async_session_factory, owned_run_id, unrelated_run_id = isolated_driver_grant
    slug = "testcase_generator_agent"
    execution_root = tmp_path / "runtime" / "executions" / "owned-execution"
    execution_root.mkdir(parents=True)
    control = DshRunControl(session_home=tmp_path / "dsh-home")
    prepared = PreparedRuntime(
        [], {}, execution_id="owned-execution", execution_root=execution_root,
        control=control,
    )
    assets = DshAgentAssets(
        agent_slug=slug, prompt_base_file=None,
        prompt_loader=lambda: "fixture prompt", biz_mcp_url=None,
        inherit_mcp_bindings=False, memory_ws_root=None,
    )
    for name, replacement in (
        ("_REPO_ROOT", tmp_path),
        ("get_assets", lambda _slug: assets),
        ("resolve_bound_mcp_assets", AsyncMock(return_value=(assets, False))),
        ("scope_memory_workspace", AsyncMock(return_value=assets)),
        ("prepare_runtime_config", AsyncMock(return_value=prepared)),
        ("build_runtime_env_for_assets", AsyncMock(return_value={})),
    ):
        monkeypatch.setattr(generic, name, replacement)
    generic._thread_to_session_by_slug.clear()
    # A legacy identity may be resumed without a second create-only operation.
    # Use the production mapping invariant rather than forging an outside cwd.
    session_cwd = generic._session_cwd(slug, "owned-thread")
    restored_session_id = "session-" + str(uuid4())
    generic._save_session_id(slug, "owned-thread", restored_session_id, session_cwd)

    # The runner deliberately resolves this factory at execution time.
    from deeptutor.testlab_backend.config import database
    monkeypatch.setattr(database, "async_session_factory", async_session_factory)

    host_run = PreparedTestcaseHost(
        session_id=restored_session_id,
        assets=replace(assets, extra_patch_rows=[{"id": "testlab-domain-testcase"}]),
        environment={}, run_id=owned_run_id,
    )

    async def prepare_host(*_args, **_kwargs):
        if scenario == "host":
            raise RuntimeError("synthetic host preparation failure")
        return host_run

    render_count = 0

    async def render(*_args, **_kwargs):
        nonlocal render_count
        render_count += 1
        if scenario == "render" and render_count == 2:
            raise RuntimeError("synthetic render failure")
        return execution_root / "cordis.patch.yml"

    monkeypatch.setattr(generic, "render_patch_yml_for_assets", render)
    monkeypatch.setattr(host_integration, "prepare_testcase_host_run", prepare_host)

    observed_node_bins = []
    setting = TestcaseHostSettings(
        enabled=True,
        provider=host_integration.ProviderSettings(
            enabled=True, host_enabled=True,
            signing_key="isolated-driver-secret-0123456789abcdef",
        ),
        endpoint="http://127.0.0.1:18999",
        node_bin="D:/Node.js/node.exe",
    )
    monkeypatch.setattr(
        host_integration.TestcaseHostSettings, "from_environment",
        classmethod(lambda _cls: setting),
    )

    def preload(path, package_path=None, *, node_bin=None, enable_web_guard=False):
        observed_node_bins.append(node_bin)
        assert node_bin == setting.node_bin
        if scenario == "preload":
            raise RuntimeError("synthetic preload failure")
        return install_testcase_preload(
            path, package_path, node_bin=node_bin, enable_web_guard=enable_web_guard,
        )

    monkeypatch.setattr(host_integration, "install_testcase_preload", preload)

    observed_configs = []

    class StubExecutor:
        def __init__(self, _config):
            observed_configs.append(_config)
            if scenario == "executor":
                raise RuntimeError("synthetic executor failure")

        def protect_browser_secrets(self, _values):
            pass

        async def stream_chat(self, *_args, **_kwargs):
            if scenario in (
                "revoke_failure", "capture_finish_failure", "capture_finish_after_cancel",
                "secret_cleanup_failure",
            ):
                yield dsh_executor.DshEvent(type="final", text="completed before recoverable cleanup failure")
                return
            if scenario == "stream" or scenario == "stream_finish_cancel":
                yield dsh_executor.DshEvent(type="text", text="partial")
                raise RuntimeError("synthetic stream failure")
            if scenario in ("cancel", "success_finish_cancel"):
                yield dsh_executor.DshEvent(type="text", text="partial")
                raise asyncio.CancelledError()
            if scenario == "cleanup_capture_cancel":
                yield dsh_executor.DshEvent(type="final", text="completed before cleanup cancellation")
                return
            raise AssertionError("run reached the model stream before its injected failure")
            yield  # pragma: no cover

    monkeypatch.setattr(generic, "DshWebAgentExecutor", StubExecutor)
    if scenario == "environment":
        monkeypatch.setattr(
            generic, "build_runtime_env_for_assets",
            AsyncMock(side_effect=RuntimeError("synthetic environment failure")),
        )

    class RecordingCapture:
        execution_id = "owned-execution"

        def observe(self, _event):
            pass

    async def begin(**_kwargs):
        if scenario == "capture":
            raise RuntimeError("synthetic capture failure")
        return RecordingCapture()

    finished = []
    async def finish(_capture, **kwargs):
        finished.append(kwargs)
        if "finish_cancel" in scenario:
            raise asyncio.CancelledError()
        if scenario in ("capture_finish_failure", "capture_finish_after_cancel"):
            if scenario == "capture_finish_after_cancel":
                # External cancellation interrupts only the driver's shielded
                # wait; it never cancels this already-started capture task.
                invoke_task.cancel()
                await asyncio.sleep(0)
            raise RuntimeError("synthetic capture finish failure")

    monkeypatch.setattr(generic, "begin_dsh_capture", begin)
    monkeypatch.setattr(generic, "finish_dsh_capture", finish)
    removed_secrets = []

    def remove_browser_secrets(*_args):
        removed_secrets.append(True)
        if scenario == "cleanup_capture_cancel":
            raise asyncio.CancelledError()
        if scenario == "secret_cleanup_failure":
            raise RuntimeError("synthetic secret cleanup failure")

    monkeypatch.setattr(
        generic, "cleanup_browser_secret_files", remove_browser_secrets,
    )
    revoke_started = asyncio.Event()
    revoke_release = asyncio.Event()
    revoke_tasks = []
    actual_revoke = host_integration._revoke_registered_run

    async def observed_revoke(*args, **kwargs):
        revoke_tasks.append(asyncio.current_task())
        revoke_started.set()
        if scenario in ("cancel", "stream_finish_cancel"):
            await revoke_release.wait()
        if scenario == "revoke_failure":
            raise RuntimeError("synthetic revoke transport failure")
        return await actual_revoke(*args, **kwargs)

    monkeypatch.setattr(host_integration, "_revoke_registered_run", observed_revoke)

    @asynccontextmanager
    async def no_browser_lock(_context):
        yield

    monkeypatch.setattr(shared_browser, "shared_browser_lock", no_browser_lock)
    runner = generic._make_runner_node(slug, run_control=control)
    invoke = lambda: runner(
        {"messages": [HumanMessage(content="exercise authorization cleanup")]},
        {"configurable": {"thread_id": "owned-thread"}, "metadata": {}},
    )
    if scenario in ("cancel", "stream_finish_cancel"):
        invoke_task = asyncio.create_task(invoke())
        await asyncio.wait_for(revoke_started.wait(), 5)
        assert len(revoke_tasks) == 1
        invoke_task.cancel()
        await asyncio.sleep(0)
        invoke_task.cancel()
        await asyncio.sleep(0)
        assert len(revoke_tasks) == 1 and not revoke_tasks[0].cancelled()
        revoke_release.set()
        expected = asyncio.CancelledError if scenario == "cancel" else RuntimeError
        with pytest.raises(expected, match=None if expected is asyncio.CancelledError else "synthetic stream failure"):
            await invoke_task
    elif scenario in (
        "success_finish_cancel", "cleanup_capture_cancel", "capture_finish_after_cancel",
    ):
        if scenario == "capture_finish_after_cancel":
            with caplog.at_level("WARNING", logger=generic.__name__):
                invoke_task = asyncio.create_task(invoke())
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(invoke_task, 5)
        else:
            with pytest.raises(asyncio.CancelledError):
                await invoke()
    elif scenario in (
                "revoke_failure", "capture_finish_failure", "capture_finish_after_cancel",
                "secret_cleanup_failure",
            ):
        # Ordinary cleanup failures never replace the original stream result.
        with caplog.at_level("WARNING", logger=generic.__name__):
            if scenario == "capture_finish_failure":
                invoke_task = asyncio.create_task(invoke())
                result = await asyncio.wait_for(invoke_task, 5)
            else:
                result = await invoke()
        assert result["messages"][0].content == "completed before recoverable cleanup failure"
    else:
        expected_error = "host preparation" if scenario == "host" else scenario
        with pytest.raises(RuntimeError, match=f"synthetic {expected_error}.*failure"):
            await invoke()
    if scenario not in ("host", "render", "preload"):
        assert observed_node_bins
        assert all(node_bin == setting.node_bin for node_bin in observed_node_bins)
        assert [config.node_bin for config in observed_configs] == [setting.node_bin]

    async with async_session_factory() as session:
        grants = (await session.execute(select(DomainRunGrant))).scalars().all()
        assert {grant.run_id: grant.revoked_at is not None for grant in grants} == {
            owned_run_id: scenario not in ("host", "revoke_failure"), unrelated_run_id: False,
        }
    assert removed_secrets == [True]
    assert len(finished) == int(scenario in (
        "stream", "cancel", "stream_finish_cancel", "success_finish_cancel",
        "revoke_failure", "cleanup_capture_cancel", "capture_finish_failure",
        "capture_finish_after_cancel", "secret_cleanup_failure",
    ))
    if scenario != "host":
        assert len(revoke_tasks) == 1
    if scenario == "preload":
        assert observed_node_bins and all(node_bin == setting.node_bin for node_bin in observed_node_bins)
    if scenario in ("capture_finish_failure", "capture_finish_after_cancel", "secret_cleanup_failure"):
        expected_failure = (
            "synthetic capture finish failure"
            if scenario in ("capture_finish_failure", "capture_finish_after_cancel")
            else "synthetic secret cleanup failure"
        )
        records = [
            record for record in caplog.records
            if expected_failure in record.getMessage()
            or expected_failure in str(record.exc_info)
        ]
        assert len(records) == 1, f"目标清理异常必须由 Driver 恰好记录一次: {expected_failure}"


@pytest_asyncio.fixture
async def isolated_driver_grant():
    """A separate in-memory database: never inherits the platform database."""
    from uuid import uuid4
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlalchemy.pool import StaticPool
    from deeptutor.testlab_backend.models.base import Base
    from deeptutor.testlab_backend.models.project import Project
    from deeptutor.testlab_backend.models.project_member import ProjectMember
    from deeptutor.testlab_backend.models.user import User
    from deeptutor.testlab_backend.provider.contracts import RuntimeBinding
    from deeptutor.testlab_backend.provider.grants import provision_run_grant

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        ids = [uuid4().hex, uuid4().hex]
        async with factory() as session:
            user = User(email="driver@example.test", username="driver-isolation", password_hash="unused")
            session.add(user)
            await session.flush()
            project = Project(
                identifier="PR-DRIVER", name="Driver isolation",
                created_by=user.id, owner_id=user.id,
            )
            session.add(project)
            await session.flush()
            session.add(ProjectMember(project_id=project.id, user_id=user.id, role="owner"))
            await session.flush()
            for run_id in ids:
                await provision_run_grant(session, RuntimeBinding(
                    domain="testcase", runId=run_id,
                    sessionId=f"session-{uuid4()}", projectId=str(project.id), userId=str(user.id),
                ), secret_key="isolated-driver-secret-0123456789abcdef")
            await session.commit()
        yield factory, *ids
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_eval_capture_is_disabled_without_db_or_job(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    from deeptutor.testlab_backend.agents.web_mcp import dsh_run_capture

    begin = AsyncMock(side_effect=AssertionError("evaluation must not initialize capture"))
    enqueue = AsyncMock(side_effect=AssertionError("evaluation must not enqueue"))
    monkeypatch.setattr(dsh_run_capture.DshRunCapture, "begin", begin)
    monkeypatch.setattr(dsh_run_capture, "enqueue_job", enqueue)
    capture = await begin_dsh_capture(
        agent="api_agent", thread_id="eval-thread", execution_id="eval-execution",
        artifact_dir=tmp_path / "learning", origin="evaluation",
        learning_active=True,
    )
    result = await capture.finish(outcome="completed", user_input="eval")
    assert capture.enabled is False
    assert result == {"execution_id": "eval-execution", "enabled": False, "queued": False}
    assert not (tmp_path / "learning").exists()
    begin.assert_not_awaited()
    enqueue.assert_not_awaited()


@pytest.mark.asyncio
async def test_capture_record_failures_warn_and_do_not_block(tmp_path, monkeypatch, caplog):
    from unittest.mock import AsyncMock
    from deeptutor.testlab_backend.agents.web_mcp import dsh_run_capture

    monkeypatch.setattr(
        dsh_run_capture.DshRunCapture, "begin",
        AsyncMock(side_effect=RuntimeError("synthetic capture database failure")),
    )
    with caplog.at_level("WARNING", logger=dsh_executor.__name__):
        capture = await begin_dsh_capture(
            agent="web_agent", thread_id="thread-capture-down",
            execution_id="capture-down", artifact_dir=tmp_path,
            learning_active=True,
        )
        assert capture.enabled is False

        class BrokenCapture:
            execution_id = "finish-down"

            async def finish(self, **_kwargs):
                raise RuntimeError("synthetic finish database failure")

        await finish_dsh_capture(BrokenCapture(), outcome="completed")
    assert "无法开始经验捕获" in caplog.text
    assert "synthetic capture database failure" in caplog.text
    assert "无法完成经验捕获" in caplog.text
    assert "synthetic finish database failure" in caplog.text


def test_light_mcp_plugin_does_not_eagerly_load_testcase_excel_dependencies():
    import subprocess

    expression = (
        "import sys; import deeptutor.testlab_backend.agents.tools as tools; "
        "'testcase' not in sys.modules and 'numpy' not in sys.modules and 'openpyxl' not in sys.modules "
        "or (_ for _ in ()).throw(AssertionError('heavy imports')); "
        "assert len(tools.TESTCASE_TOOLS) == 3"
    )
    from pathlib import Path
    from deeptutor.runtime.source_python import source_python
    root = Path(__file__).resolve().parents[4]
    python, dependency_dirs = source_python(root)
    initialization = "import site\n" + "".join(
        f"site.addsitedir({str(directory)!r})\n" for directory in dependency_dirs
    )
    result = subprocess.run(
        [str(python), "-c", initialization + expression],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(
    __import__("os").environ.get("TESTLAB_DSH_LIVE_ACCEPTANCE_20261121") != "confirmed",
    reason="显式启用隔离的真实两轮文本调用；不运行原业务任务",
)
def test_isolated_live_two_turn_resume(tmp_path, monkeypatch):
    """No browser, production queue, business tool or separate script is needed."""
    async def exercise():
        import subprocess
        from unittest.mock import AsyncMock
        from pathlib import Path
        from deeptutor.testlab_backend.agents._shared.dsh_cli_assets import AgentCapabilityView
        from langchain_core.messages import HumanMessage
        from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import (
            DshAgentAssets, DshRunControl,
        )
        from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_graph as graph
        from deeptutor.testlab_backend.agents.web_mcp import dsh_assets
        from deeptutor.testlab_backend.config.settings import settings
        from uuid import uuid4

        isolated_root = tmp_path / "isolated-runtime-root"
        isolated_home = tmp_path / "dsh-home"
        monkeypatch.setattr(graph, "runtime_dir_for", lambda _thread_id: isolated_root / _thread_id)

        class TextOnlyDshExecutor(dsh_executor.DshWebAgentExecutor):
            """Only this acceptance omits the irrelevant MCP env preloader."""
            def __init__(self, cfg):
                cfg.preload_script = None
                cfg.isolate_process_tree = True
                super().__init__(cfg)
                spawned.append(cfg)

        monkeypatch.setattr(graph, "DshWebAgentExecutor", TextOnlyDshExecutor)
        monkeypatch.setattr(dsh_executor, "dsh_session_cwd", lambda runtime_dir, _slug: runtime_dir / "session")
        real_popen = subprocess.Popen

        def record_popen(command, **kwargs):
            process_spawns.append({"command": command, "cwd": kwargs.get("cwd")})
            return real_popen(command, **kwargs)

        monkeypatch.setattr(subprocess, "Popen", record_popen)
        observed_events = []
        real_begin_capture = graph.begin_dsh_capture

        async def observing_capture(**kwargs):
            capture = await real_begin_capture(**kwargs)
            real_observe = capture.observe

            def observe(event):
                observed_events.append(event)
                real_observe(event)

            capture.observe = observe
            assert capture.enabled is False
            return capture

        monkeypatch.setattr(graph, "begin_dsh_capture", observing_capture)
        async def prepare_isolated(bound_assets, *_args, **kwargs):
            execution_root = graph.runtime_dir_for(thread_id) / "executions" / str(uuid4())
            execution_root.mkdir(parents=True)
            env, signature = {}, "isolated-no-tools"
            return dsh_assets.PreparedRuntime(
                [], env, execution_id=execution_root.name, execution_root=execution_root,
                control=control, learning_active=False, config_signature=signature,
                capabilities=AgentCapabilityView(bound_assets.agent_slug),
            )

        dsh_assets.prepare_runtime_config = prepare_isolated
        monkeypatch.setattr(graph, "prepare_runtime_config", prepare_isolated)
        graph._thread_to_session.clear()
        control = DshRunControl(
            origin="evaluation", learning_enabled=False,
            use_business_tools=False, session_home=isolated_home,
        )
        assets = DshAgentAssets(
            agent_slug="web_agent", prompt_base_file=None,
            prompt_loader=lambda: (
                "This is an isolated DSH transport acceptance. Answer only the "
                "requested plain text. Never call tools or browse a website."
            ),
            biz_mcp_url=None, inherit_mcp_bindings=False, skills_dirs=[],
            memory_ws_root=None, shared_cli_apps=False,
        )
        monkeypatch.setattr(graph, "_get_web_agent_assets", lambda: assets)
        monkeypatch.setattr(graph, "resolve_bound_mcp_assets", AsyncMock(return_value=(assets, False)))
        model_override = {
            "llm_model": "kimi-k3", "llm_api_base": settings.llm_api_base,
            "llm_api_key": settings.llm_api_key,
        }
        assert all(model_override.values()), "隔离验收需要项目已配置的模型网关，不输出凭据"
        monkeypatch.setattr(graph, "_run_context", lambda _config: (
            {"project_identifier": "", "user_id": ""}, model_override,
        ))
        thread_id = f"isolated-resume-{uuid4()}"
        config = {"configurable": {"thread_id": thread_id}, "metadata": {}}
        observed = []
        spawned = []
        process_spawns = []
        for instruction in (
            "Reply with exactly DSH_RESUME_7319. Do not call any tools.",
            "Repeat the exact token from the previous message. Do not call any tools.",
        ):
            result = await graph._dsh_runner_node(
                {"messages": [HumanMessage(content=instruction)]}, config, run_control=control,
            )
            message = result["messages"][0]
            meta = message.additional_kwargs["dsh_meta"]
            assert graph._get_session_id(thread_id)
            assert not meta["dsh_error"], message.content
            assert meta["dsh_tool_call_count"] == 0, repr(meta)
            assert "DSH_RESUME_7319" in message.content, message.content
            observed.append(meta)
            # Deliberately lose the in-memory shortcut before the next turn.
            graph._thread_to_session.clear()
        assert len({item["dsh_session_id"] for item in observed}) == 1
        assert observed[0]["dsh_session_id"] == graph._get_session_id(thread_id)
        assert len({item["execution_id"] for item in observed}) == 2
        print(json.dumps({
            "two_turn_text_passed": True,
            "session_id": observed[0]["dsh_session_id"],
            "execution_ids": [item["execution_id"] for item in observed],
            "thread_id": thread_id,
        }, ensure_ascii=False), flush=True)
        executions = [graph.runtime_dir_for(thread_id) / "executions" / item["execution_id"] for item in observed]
        assert all(path.is_dir() and (path / "cordis.patch.yml").is_file() for path in executions)
        assert graph._session_cwd(thread_id) == graph.runtime_dir_for(thread_id) / "session"
        assert graph._session_cwd(thread_id) not in executions
        assert len(spawned) == 2
        assert all(cfg.isolate_process_tree for cfg in spawned)
        cwds = {str(cfg.cwd) for cfg in spawned}
        session_cwd = str(graph._session_cwd(thread_id))
        assert cwds == {session_cwd}
        for cfg in spawned:
            assert str(cfg.dsh_patch) != session_cwd
            assert any(str(execution) in str(cfg.dsh_patch) for execution in executions)
        assert len(process_spawns) == 2
        for index, spawn in enumerate(process_spawns):
            assert spawn["cwd"] == session_cwd
            assert "--require" not in spawn["command"]
            patch_path = Path(spawn["command"][spawn["command"].index("--patch") + 1])
            assert patch_path.parent == executions[index]
        assert [event.raw.get("cwd") for event in observed_events if event.type == "session"] == [
            session_cwd, session_cwd,
        ]
        mapping = json.loads((isolated_root / thread_id / "session.json").read_text(encoding="utf-8"))
        assert mapping["cwd"] == session_cwd
        assert mapping["session_id"] == observed[0]["dsh_session_id"]
        assert [event.type for event in observed_events if event.type == "session"] == [
            "session", "session",
        ]
        assert [event.session_id for event in observed_events if event.type == "session"] == [
            observed[0]["dsh_session_id"], observed[0]["dsh_session_id"],
        ]
        assert isolated_home != dsh_executor.DSH_PROFILE_HOME_DEFAULT
        print(json.dumps({
            "thread_id": thread_id, "session_id": observed[0]["dsh_session_id"],
            "execution_ids": [item["execution_id"] for item in observed],
            "session_cwd": session_cwd,
            "event_cwds": [event.raw.get("cwd") for event in observed_events if event.type == "session"],
            "tool_calls": sum(item["dsh_tool_call_count"] for item in observed),
            "process_tree_isolation": all(cfg.isolate_process_tree for cfg in spawned),
        }, ensure_ascii=False))

    # Project-scoped temp avoids external bulk-cleanup hooks and preserves evidence.
    assert any(path.name == ".workbuddy" and (path.parent / "pyproject.toml").is_file() for path in tmp_path.parents), (
        "真实验收必须使用项目内的隔离临时目录"
    )
    # A non-zero exit or structured adoption error remains a failed assertion.
    asyncio.run(asyncio.wait_for(exercise(), timeout=240))

def test_active_tool_call_is_not_cut_by_session_wall_clock(tmp_path, monkeypatch):
    """PFR/Web 回归：长套件调用在自身 MCP 预算内时，整会话墙钟不得先杀。"""
    async def exercise():
        executor, process = _protocol_executor(
            tmp_path, monkeypatch, [
                (0, {"type": "status", "phase": "step_start", "turn": 12, "step": 7}),
                (0, {"type": "tool_call", "tool": "mcp__testlab_biz__run_webtest_suite",
                     "callId": "mcp__testlab_biz__run_webtest_suite:7"}),
                # 结果在原始 0.05s 墙钟之后才返回：旧逻辑会在这里之前强杀。
                (0.15, {"type": "tool_result", "callId": "mcp__testlab_biz__run_webtest_suite:7",
                        "status": "completed", "result": {"success": True}}),
                (0, {"type": "text", "text": "suite finished"}),
                (0, {"type": "status", "phase": "step_end", "turn": 12, "step": 7}),
                (0, {"type": "status", "phase": "turn_end", "turn": 12,
                     "reason": {"kind": "completed"}}),
                (0, {"type": "final", "text": "suite finished"}),
            ], tool_timeout_ms=60_000, wall_timeout_s=0.05,
            wall_finalization_grace_s=30, drain_timeout_s=0.02,
        )
        events = await _collect_protocol(executor, process=process)
        assert not any(event.type == "error" for event in events), [
            event.error for event in events]
        assert events[-1].type == "final"
        assert not process.kills
        assert process.stdout.closed

    asyncio.run(exercise())


def test_wall_clock_still_bounds_session_after_tool_and_grace(tmp_path, monkeypatch):
    """宽限不是无限放行：结果已消费、没有任何活跃调用后墙钟照常结案。"""
    async def exercise():
        executor, process = _protocol_executor(
            tmp_path, monkeypatch, [
                (0, {"type": "status", "phase": "step_start", "turn": 12, "step": 8}),
                (0, {"type": "tool_call", "tool": "mcp__testlab_biz__run_webtest_suite",
                     "callId": "mcp__testlab_biz__run_webtest_suite:8"}),
                (0.05, {"type": "tool_result", "callId": "mcp__testlab_biz__run_webtest_suite:8",
                        "status": "completed", "result": {"success": True}}),
            ], tool_timeout_ms=20, wall_timeout_s=0.05,
            wall_finalization_grace_s=0.05, silence_timeout_s=100,
            model_step_timeout_s=100, drain_timeout_s=0.02,
        )
        events = await _collect_protocol(executor, process=process, eof=False)
        assert events[-1].error.startswith("wall-timeout after 0.05s"), repr(events[-1].error)
        assert process.kills
        assert process.stdout.closed

    asyncio.run(exercise())
