"""Deterministic lifecycle of the local Worker browser acceptance collector."""
from __future__ import annotations

import io
import json
import threading
import time
import urllib.error

import pytest
from queue import Empty, Queue

from unittest.mock import patch

from scripts.accept_browser_worker import (
    captured_tool_events, follow_run, health_ready, observe_chrome,
    verify_browser_contract,
)


def test_capture_joins_results_to_calls_and_parses_health(tmp_path, monkeypatch, capsys):
    """A ready-looking tool_call must never be promoted to a completed result."""
    import json

    monkeypatch.setattr("scripts.accept_browser_worker.CAPTURE_ROOT", tmp_path)
    learning = tmp_path / "thread" / "executions" / "execution" / "learning"
    learning.mkdir(parents=True)
    events = [
        {"type": "tool_call", "tool_name": "mcp__playwright__browser_snapshot",
         "raw": {"callId": "snapshot", "input": {"depth": 10}}},
        {"type": "tool_result", "tool_name": "snapshot",
         "raw": {"callId": "snapshot", "status": "completed",
                 "result": '```yaml\n- generic: "{\\"status\\":\\"ready\\"}"'}},
        {"type": "tool_call", "tool_name": "mcp__browserskill__bsk_inspect",
         "raw": {"callId": "observe", "input": {"action": "observe"}}},
        {"type": "tool_result", "tool_name": "observe",
         "raw": {"callId": "observe", "status": "completed",
                 "result": '{"observation_id":"obs"}\n@e1 StaticText "{\\"status\\":\\"ready\\"}"'}},
        {"type": "tool_call", "tool_name": "mcp__playwright__browser_snapshot",
         "raw": {"callId": "not-a-result", "status": "completed",
                 "result": '{\\"status\\":\\"ready\\"}'}},
        {"type": "tool_result", "tool_name": "orphan",
         "raw": {"callId": "orphan", "status": "completed", "result": "unrelated"}},
    ]
    (learning / "events.jsonl").write_text("".join(json.dumps(event) + "\n" for event in events))
    captured = captured_tool_events("thread", "execution")
    assert [item["tool_name"] for item in captured[:4]] == [
        "mcp__playwright__browser_snapshot", "mcp__playwright__browser_snapshot",
        "mcp__browserskill__bsk_inspect", "mcp__browserskill__bsk_inspect",
    ]
    assert captured[0]["input"] == {"depth": 10}
    assert captured[1]["captured_tool_name"] == "snapshot"
    assert health_ready(captured[1])
    assert health_ready(captured[3])
    results = [item for item in captured if item["kind"] == "tool_result"]
    assert len(results) == 3 and not health_ready(results[-1])
    assert all(item["kind"] == "tool_result" for item in results)
    assert "not-a-result" not in json.dumps(results)
    assert not capsys.readouterr().err


def browser_event(kind, name, call_id, action=None, status=None, result=None):
    if kind == "tool_call":
        return {"kind": kind, "tool_name": name, "callId": call_id,
                "input": {"action": action} if action else {}}
    return {"kind": kind, "tool_name": name, "callId": call_id,
            "status": status or "completed", "result": result}


def browserskill_capture(observe_body='{"status":"ready"}'):
    session = "mcp__browserskill__bsk_session"
    inspect = "mcp__browserskill__bsk_inspect"
    page = "mcp__browserskill__bsk_page"
    return [
        browser_event("tool_call", session, "start", "start"),
        browser_event("tool_result", session, "start", result='{"session_id":"task-one"}'),
        browser_event("tool_call", page, "navigate", "navigate"),
        browser_event("tool_result", page, "navigate", result='{"url":"http://127.0.0.1:8200/health"}'),
        browser_event("tool_call", inspect, "observe", "observe"),
        browser_event("tool_result", inspect, "observe", result='{"observation_id":"obs"}\n' + observe_body),
        browser_event("tool_call", session, "stop", "stop"),
        browser_event("tool_result", session, "stop", result='{"stopped":["task-one"]}'),
    ]


def browser_safe(captured):
    return {
        "tool_calls": [{"name": item["tool_name"], "callId": item["callId"]}
                       for item in captured if item["kind"] == "tool_call"],
        "chrome_observations": [{"instance_id": "dedicated-current", "launch_id": "new"}],
        "lazy_launch_verified": True,
        "owner_exists_after": False,
        "cdp_9222_after": 10061,
    }


def test_browserskill_primary_passes_without_playwright_calls():
    captured = browserskill_capture()
    safe = browser_safe(captured)
    results = verify_browser_contract(safe, captured, initial=None)
    assert len(results) == 4
    assert safe["browser_acceptance_channel"] == "browserskill"


def test_missing_ready_observation_preserves_original_browser_error():
    captured = browserskill_capture(observe_body="not ready")
    captured[-1]["status"] = "error"
    captured[-1]["result"] = "Chrome 未按本次工具调用启动: original failure"
    with pytest.raises(AssertionError) as error:
        verify_browser_contract(browser_safe(captured), captured, initial=None)
    assert error.value.args[0]["reason"] == "no completed health-page observation"
    assert error.value.args[0]["errors"][0]["result"] == (
        "Chrome 未按本次工具调用启动: original failure"
    )


def test_browserskill_session_cleanup_evidence_must_match_create():
    captured = browserskill_capture()
    safe = browser_safe(captured)
    captured[-1]["result"] = '{"stopped":["another-session"]}'
    with pytest.raises(AssertionError, match="session create/stop mismatch"):
        verify_browser_contract(safe, captured, initial=None)


def test_playwright_fallback_requires_original_channel_unavailability():
    error = browser_event(
        "tool_result", "mcp__browserskill__bsk_page", "start",
        status="error", result="BrowserSkill 通道不可用：本轮已切换 Playwright 互补",
    )
    captured = [
        browser_event("tool_call", "mcp__browserskill__bsk_page", "start", "navigate"), error,
        browser_event("tool_call", "mcp__playwright__browser_navigate", "navigate"),
        browser_event("tool_result", "mcp__playwright__browser_navigate", "navigate"),
        browser_event("tool_call", "mcp__playwright__browser_snapshot", "snapshot"),
        browser_event("tool_result", "mcp__playwright__browser_snapshot", "snapshot",
                      result='```yaml\n- generic: "{\\"status\\":\\"ready\\"}"'),
    ]
    safe = browser_safe(captured)
    verify_browser_contract(safe, captured, initial=None)
    assert safe["browser_acceptance_channel"] == "playwright_fallback"
    error["result"] = "ordinary page assertion failed"
    with pytest.raises(AssertionError, match="requires exactly one original BrowserSkill channel error"):
        verify_browser_contract(browser_safe(captured), captured, initial=None)


class BlockingReplay:
    """A line-oriented HTTP response whose pending read is released by close()."""

    def __init__(self):
        self.wrote = threading.Event()
        self.lines = Queue()
        self.closed = False
        self.read_error: BaseException | None = None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()

    def readline(self):
        self.wrote.set()
        try:
            line = self.lines.get(timeout=5)
        except Empty:
            raise ValueError("read of closed file") if self.closed else TimeoutError()
        if isinstance(line, BaseException):
            raise line
        if line is None or self.closed:
            raise ValueError("read of closed file")
        return line

    def close(self):
        if not self.closed:
            self.closed = True
            self.lines.put(None)


def test_completed_join_cancels_and_closes_blocking_replay():
    response = BlockingReplay()
    holder = [response]
    finished = threading.Event()
    cancelled = threading.Event()
    result = []
    errors = []

    def replay(*args, **kwargs):
        return response

    def collect():
        try:
            result.extend(follow_run(
                "thread", "run", time.monotonic() + 36400, finished, cancelled, holder,
            ))
        except BaseException as exc:
            errors.append(exc)

    with patch("urllib.request.build_opener") as opener:
        opener.return_value.open = replay
        thread = threading.Thread(target=collect)
        thread.start()
        response.wrote.wait(5)
        finished.set()
        cancelled.set()
        response.close()
        thread.join(timeout=5)

    assert not thread.is_alive()
    assert not errors
    assert result == []
    assert response.closed


def collect_replay(response: BlockingReplay):
    result = []
    holder: list[io.BufferedIOBase | None] = [None]
    finished = threading.Event()
    cancelled = threading.Event()
    request_urls = []
    errors = []

    def collect():
        try:
            result.extend(follow_run(
                "thread", "run", time.monotonic() + 5, finished, cancelled, holder,
            ))
        except BaseException as exc:
            errors.append(exc)

    with patch("urllib.request.build_opener") as opener:
        def open_response(request, **_kwargs):
            request_urls.append(request.full_url)
            return response

        opener.return_value.open = open_response
        thread = threading.Thread(target=collect)
        thread.start()
        assert response.wrote.wait(5)
        thread.join(timeout=5)
    if thread.is_alive():
        response.close()
        thread.join(timeout=5)
    assert not thread.is_alive(), (request_urls, result, errors, response.closed)
    return response, result, errors, request_urls


def test_closed_replay_before_cancellation_stays_failed():
    failing_response = BlockingReplay()
    failing_response.lines.put(OSError("stream reset before terminal join"))
    response, result, errors, _urls = collect_replay(failing_response)
    assert result == []
    assert errors and [str(error) for error in errors] == ["stream reset before terminal join"]
    assert response.closed


def test_uncancelled_http_error_is_not_mistaken_for_completion():
    with patch("urllib.request.build_opener") as opener:
        opener.return_value.open.side_effect = urllib.error.URLError("deliberate stream failure")
        with pytest.raises(urllib.error.URLError, match="deliberate stream failure"):
            follow_run(
                "thread", "run", time.monotonic() + 5,
                threading.Event(), threading.Event(), [None],
            )


def test_ended_replay_returns_tool_event():
    response = BlockingReplay()
    response.lines.put(b"id: merge/result+one\n")
    response.lines.put(b"event: custom\n")
    response.lines.put(b'data: {"kind":"tool_result","status":"success"}\n')
    response.lines.put(b"\n")
    response.lines.put(b"event: end\n")
    response.lines.put(b"data: {}\n")
    response.lines.put(b"\n")
    response, result, errors, urls = collect_replay(response)
    assert not errors
    assert result == [{"kind": "tool_result", "status": "success"}]
    assert urls == ["http://127.0.0.1:2026/threads/thread/runs/run/stream"]
    assert response.closed


def test_reconnect_after_clean_eof_encodes_last_event_id():
    responses = []
    requests = []
    errors = []
    result = []

    def open_response(request, **_kwargs):
        requests.append(request.full_url)
        response = io.BytesIO(
            b"id: merge/result+one\nevent: custom\ndata: {}\n\n"
            if len(responses) == 0 else b"event: end\ndata: {}\n\n"
        )
        responses.append(response)
        return response

    def collect():
        try:
            with patch("urllib.request.build_opener") as opener:
                opener.return_value.open = open_response
                result.extend(follow_run(
                    "thread", "run", time.monotonic() + 5,
                    threading.Event(), threading.Event(), [None],
                ))
        except BaseException as error:
            errors.append(error)

    thread = threading.Thread(target=collect)
    thread.start()
    thread.join(timeout=8)
    assert not thread.is_alive(), requests
    assert not errors, (requests, errors)
    assert result == []
    assert len(requests) == 2, (requests, responses)
    assert requests[1].endswith("/stream?last_event_id=merge%2Fresult%2Bone"), requests
    assert all(response.closed for response in responses)


@pytest.fixture
def isolated_acceptance(tmp_path, monkeypatch):
    """Replace all network, model and browser ownership with local test data."""
    import scripts.accept_browser_worker as acceptance

    monkeypatch.setattr(acceptance, "ROOT", tmp_path)
    monkeypatch.setattr(acceptance, "CAPTURE_ROOT", tmp_path / "capture")
    monkeypatch.setattr(acceptance, "OWNER", tmp_path / "browser")
    monkeypatch.setattr(acceptance, "initial_chrome_observation", lambda: None)
    monkeypatch.setattr(acceptance, "verified_browser_or_stale", lambda: None)
    monkeypatch.setattr(acceptance, "observe_chrome", lambda *_args: [])
    monkeypatch.setattr(acceptance, "follow_run", lambda *_args: [{"kind": "tool_result"}])
    responses = {
        "POST /assistants/search": [{"graph_id": "web_agent", "assistant_id": "assistant"}],
        "POST /threads": {"thread_id": "isolated-thread"},
        "POST /threads/isolated-thread/runs": {"run_id": "isolated-run"},
        # A completed join already contains the authoritative final AI message.
        # The script only reads /state when join contains no AI message.
        "GET /threads/isolated-thread/runs/isolated-run/join": {
            "messages": [{
                "type": "ai", "content": "isolated answer",
                "additional_kwargs": {"dsh_meta": {
                    "execution_id": "isolated-execution", "dsh_error": None,
                    "dsh_tool_call_count": 0, "dsh_tool_calls": [],
                    "dsh_terminal_reason": {"kind": "completed"},
                }},
            }],
        },
        "GET /threads/isolated-thread/runs/isolated-run": {
            "status": "success", "error": None,
        },
        "GET /threads/isolated-thread/state": {"values": {"messages": [{
            "type": "ai", "content": "isolated answer",
            "additional_kwargs": {"dsh_meta": {
                "execution_id": "isolated-execution", "dsh_error": None,
                "dsh_tool_call_count": 0, "dsh_tool_calls": [],
                "dsh_terminal_reason": {"kind": "completed"},
            }},
        }]}},
    }
    monkeypatch.setattr(acceptance, "post", lambda path, _payload, timeout=300: responses[f"POST {path}"])
    monkeypatch.setattr(acceptance, "get", lambda path, timeout=30: responses[f"GET {path}"])
    monkeypatch.setattr(acceptance, "SOCKET_FACTORY", _SocketStub)
    return acceptance, responses, tmp_path / "data" / "tmp" / "testlab-browser-acceptance-dual-isolated-run.json"


def saved_acceptance(path):
    import json
    assert path.is_file()
    return json.loads(path.read_text(encoding="utf-8"))


def test_isolated_run_persists_capture_failure_before_contract(isolated_acceptance):
    acceptance, _responses, evidence_path = isolated_acceptance
    acceptance.captured_tool_events = lambda _tid, execution_id: (_ for _ in ()).throw(
        RuntimeError(f"missing capture for {execution_id or 'unknown execution'}")
    )
    with pytest.raises(RuntimeError, match="missing capture for isolated-execution"):
        acceptance.run("dual")
    evidence = saved_acceptance(evidence_path)
    assert evidence["execution_id"] == "isolated-execution"
    assert "worker_run" in evidence["evidence_collection"]
    assert "worker_capture" not in evidence["evidence_collection"]
    assert evidence["evidence_collection_failure"] == (
        "RuntimeError: missing capture for isolated-execution"
    )
    assert "contract_verified" not in evidence["evidence_collection"]


def test_isolated_run_preserves_missing_execution_id_evidence_failure(isolated_acceptance):
    acceptance, responses, evidence_path = isolated_acceptance
    message = responses[
        "GET /threads/isolated-thread/runs/isolated-run/join"
    ]["messages"][0]
    message["additional_kwargs"]["dsh_meta"]["execution_id"] = None
    acceptance.captured_tool_events = lambda _tid, execution_id: (_ for _ in ()).throw(
        RuntimeError(f"missing capture for {execution_id or 'unknown execution'}")
    )
    with pytest.raises(RuntimeError, match="unknown execution"):
        acceptance.run("dual")
    evidence = saved_acceptance(evidence_path)
    assert evidence["execution_id"] is None
    assert "browser_contract_failure" not in evidence
    assert "worker_run" in evidence["evidence_collection"]
    assert "worker_capture" not in evidence["evidence_collection"]


def test_isolated_run_preserves_stream_transport_error(isolated_acceptance, monkeypatch):
    acceptance, _responses, evidence_path = isolated_acceptance
    def broken_stream(*_args):
        raise urllib.error.URLError("isolated stream reset")
    monkeypatch.setattr(acceptance, "follow_run", broken_stream)
    with pytest.raises(urllib.error.URLError, match="isolated stream reset"):
        acceptance.run("dual")
    evidence = saved_acceptance(evidence_path)
    assert evidence["observation_stage_error"] is True
    assert "run_identity" in evidence["evidence_collection"]


def test_isolated_greeting_persists_failed_final_answer_assertion(
    isolated_acceptance,
):
    acceptance, responses, _path = isolated_acceptance
    greeting_path = _path.with_name(
        "testlab-browser-acceptance-greeting-isolated-run.json"
    )
    responses["GET /threads/isolated-thread/runs/isolated-run/join"]["messages"][0].pop(
        "content"
    )
    with pytest.raises(AssertionError):
        acceptance.run("greeting")
    evidence = saved_acceptance(greeting_path)
    assert evidence["answer"] is None
    assert evidence["acceptance_assertion_failure"]
    assert evidence["evidence_collection"][-1] == "browser_cleanup"
    assert "contract_verified" not in evidence["evidence_collection"]


def test_isolated_join_preserves_state_fallback(isolated_acceptance):
    acceptance, responses, _path = isolated_acceptance
    responses["GET /threads/isolated-thread/runs/isolated-run/join"] = {"messages": []}
    greeting_path = _path.with_name(
        "testlab-browser-acceptance-greeting-isolated-run.json"
    )
    with pytest.raises(AssertionError, match="isolated answer"):
        acceptance.run("greeting")
    evidence = saved_acceptance(greeting_path)
    assert evidence["answer"] == "isolated answer"
    assert evidence["execution_id"] == "isolated-execution"
    assert "contract_verified" not in evidence["evidence_collection"]


def test_isolated_run_persists_browser_contract_failure(isolated_acceptance):
    acceptance, responses, evidence_path = isolated_acceptance
    responses["GET /threads/isolated-thread/runs/isolated-run/join"]["messages"][0][
        "content"
    ] = "browser run completed"
    monkeypatched_capture = [{"kind": "tool_result", "tool_name": "unrelated"}]
    acceptance.captured_tool_events = lambda *_args: monkeypatched_capture
    with pytest.raises(AssertionError, match="tool call/result pair incomplete"):
        acceptance.run("dual")
    evidence = saved_acceptance(evidence_path)
    assert "tool call/result pair incomplete" in evidence["browser_contract_failure"]
    assert "worker_capture" in evidence["evidence_collection"]
    assert "contract_verified" not in evidence["evidence_collection"]


def admin_business_capture(script_plan_markers=True):
    target_name = "mcp__testlab_biz__run_webtest_suite"
    save_name = "mcp__testlab_biz__save_web_test_script"
    events = [
        {"kind": "tool_call", "tool_name": target_name, "callId": "prerequisite",
         "input": {"web_test_id": "43aa0bd0-45f1-4880-b131-1edb83564965",
                   "case_name": "test_valid_super_admin_login", "headless": True}},
        {"kind": "tool_result", "tool_name": target_name, "callId": "prerequisite",
         "status": "completed", "result": json.dumps({"success": True, "result": {
             "success": True, "run_id": "prerequisite-run", "identifier": "WTR-PRE",
             "selection_mode": "single_case", "selected_case_name": "test_valid_super_admin_login",
             "requested_case_name": "test_valid_super_admin_login", "resolved_case_count": 1,
             "resolved_cases": ["tests/PR-1/WT-PRE/test_case.py::test_valid_super_admin_login[chromium]"],
             "status": "completed", "total": 1, "passed": 1, "failed": 0, "skipped": 0,
         }})},
        {"kind": "tool_call", "tool_name": save_name, "callId": "save",
         "input": {"sub_function_id": "2f1879e4-87fd-4cf5-b1ef-fd12550df789",
                   "script_path": "backend/workspace/webtest/tests/PR-1/WT-20261203-178E/test_case.py",
                   "script_language": "python", "expected_version": "a" * 64}},
        {"kind": "tool_result", "tool_name": save_name, "callId": "save", "status": "completed",
         "result": '{"success":true,"web_test_id":"e7ffe95a-ccc4-4a3d-a1ce-66e4dfdb3851",'
                   '"suite_path":"tests/PR-1/WT-20261203-178E/test_case.py",'
                   '"content_version":"' + "b" * 64 + '"}'},
    ]
    for index, (run_id, identifier) in enumerate((("old-run", "WTR-OLD"), ("new-run", "WTR-NEW"))):
        call_id = f"target-{index}"
        events.extend([
            {"kind": "tool_call", "tool_name": target_name, "callId": call_id,
             "input": {"web_test_id": "e7ffe95a-ccc4-4a3d-a1ce-66e4dfdb3851", "headless": True}},
            {"kind": "tool_result", "tool_name": target_name, "callId": call_id,
             "status": "completed", "result": json.dumps({"success": True, "result": {
                 "success": True, "run_id": run_id, "identifier": identifier,
                 "selection_mode": "full_suite", "status": "completed",
                 "total": 4, "passed": 4, "failed": 0, "skipped": 0,
             }})},
        ])
    return events


def admin_persisted_data():
    script = "".join(f"def {name}(): pass\n" for name in (
        "test_create_platform_admin_and_dataset", "test_new_platform_admin_login_success",
        "test_new_platform_admin_wrong_password_rejected",
        "test_new_platform_admin_blank_password_validation",
    )) + 'page.get_by_role("dialog", name="新建用户"); heading(name="运营概览")'
    return {
        "report": {
            "id": "new-run", "identifier": "WTR-NEW", "status": "completed",
            "total": 4, "passed": 4, "failed": 0, "skipped": 0, "has_junit": True,
            "execution_config": {
                "junit_path": "allure-reports/PR-1/WTR-NEW/junit.xml",
                "script_path": "tests/PR-1/WT-20261203-178E/test_case.py",
                "selection_mode": "full_suite", "execution_started": True,
            },
        },
        "dataset": {
            "id": "dataset-one", "name": "自动化运行记录/WSF-1002/新增平台管理员",
            "module": "web", "kind": "json", "content": json.dumps({
                "username": "qa-public-example", "password": "isolated-password",
                "display_name": "isolated display", "role": "平台管理员",
            }),
        },
        "artifacts": {"web_test_script": {
            "success": True, "content_version": "b" * 64, "content": script,
        }, "web_test_case": {
            "success": True, "content_version": "c" * 64,
            "content": json.dumps([
                {"steps": [{"description": 'click + 添加用户; dialog 新建用户'}],
                 "verification_points": [{"description": "总览、运营概览；禁用角色输入框"}]},
                {"steps": [], "verification_points": []},
                {"steps": [], "verification_points": []},
                {"steps": [], "verification_points": []},
            ]),
        }, "web_test_plan": {"success": True, "content_version": "d" * 64, "content": "运营概览"}},
    }


@pytest.fixture
def isolated_admin_verifier(isolated_acceptance, monkeypatch):
    import json
    acceptance, _responses, _path = isolated_acceptance
    data = admin_persisted_data()
    scripts = tmp_path = _path.parents[2]
    monkeypatch.setattr(acceptance, "WEBTEST_ROOT", scripts)
    report = scripts / "allure-reports/PR-1/WTR-NEW"
    report.mkdir(parents=True)
    testcases = "".join(
        f'<testcase classname="tests.PR-1.WT-20261203-178E.test_case" name="{name}[chromium]"/>'
        for name in (
            "test_create_platform_admin_and_dataset", "test_new_platform_admin_login_success",
            "test_new_platform_admin_wrong_password_rejected",
            "test_new_platform_admin_blank_password_validation",
        )
    )
    (report / "junit.xml").write_text(f"<testsuite tests='4' failures='0'>{testcases}</testsuite>")
    monkeypatch.setattr(acceptance, "api_get", lambda path: (
        data["report"] if "/reports/" in path else data["dataset"] if path.endswith("/dataset-one")
        else {"items": [{key: value for key, value in data["dataset"].items() if key != "content"}]}
    ))

    async def artifacts():
        return {"artifacts": data["artifacts"]}

    monkeypatch.setattr(acceptance, "_read_admin_artifacts", artifacts)
    return acceptance, data, tmp_path


def test_admin_business_verifies_target_cases_not_only_dsh(isolated_admin_verifier):
    acceptance, _data, _tmp_path = isolated_admin_verifier
    safe = {}
    acceptance.verify_admin_business_contract(safe, admin_business_capture())
    assert safe["admin_business_verification"]["target_run"]["passed"] == 4
    assert safe["admin_business_verification"]["dataset"]["required_fields_present"] is True
    assert "isolated-password" not in json.dumps(safe["admin_business_verification"])
    assert safe["admin_business_verification"]["case_asset_disposition"].startswith("existing cases retained")


@pytest.mark.parametrize("mutate, reason", [
    (lambda data: data["report"].update(failed=2, passed=2),
     "persisted target results or script ownership disagree"),
    (lambda data: data["artifacts"]["web_test_script"].update(content_version="stale"),
     "saved content hash"),
    (lambda data: data["dataset"].update(content="not-json"),
     "runtime dataset"),
    (lambda data: data["report"]["execution_config"].update(script_path="tests/PR-1/OTHER/test_case.py"),
     "persisted target results or script ownership disagree"),
])
def test_admin_business_rejects_incomplete_persisted_results(
    isolated_admin_verifier, mutate, reason,
):
    acceptance, data, _tmp_path = isolated_admin_verifier
    mutate(data)
    with pytest.raises(AssertionError, match=reason):
        acceptance.verify_admin_business_contract({}, admin_business_capture())


def test_admin_scenario_marks_verified_business_before_final_contract(
    isolated_admin_verifier,
):
    acceptance, _data, root = isolated_admin_verifier
    acceptance.captured_tool_events = lambda *_args: admin_business_capture()
    acceptance.run("admin_scenario")
    path = root / "data/tmp/testlab-browser-acceptance-admin_scenario-isolated-run.json"
    evidence = saved_acceptance(path)
    assert evidence["evidence_collection"][-3:] == [
        "worker_capture", "business_verified", "contract_verified",
    ]
    assert evidence["admin_business_verification"]["target_run"]["passed"] == 4
    assert "isolated-password" not in path.read_text(encoding="utf-8")


def test_admin_scenario_dsh_success_does_not_hide_failed_suite(
    isolated_acceptance, monkeypatch,
):
    import json
    acceptance, _responses, evidence_path = isolated_acceptance
    evidence_path = evidence_path.with_name(
        "testlab-browser-acceptance-admin_scenario-isolated-run.json"
    )
    acceptance.captured_tool_events = lambda *_args: []
    with pytest.raises(AssertionError, match="call/result pairs"):
        acceptance.run("admin_scenario")
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    assert evidence["run_status"] == "success"
    assert "admin_business_contract_failure" in evidence
    assert "business_verified" not in evidence["evidence_collection"]
    assert "contract_verified" not in evidence["evidence_collection"]


def test_admin_scenario_persists_redacted_business_failure(
    isolated_acceptance, monkeypatch,
):
    import copy
    import json
    acceptance, _responses, evidence_path = isolated_acceptance
    evidence_path = evidence_path.with_name(
        "testlab-browser-acceptance-admin_scenario-isolated-run.json"
    )
    captured = copy.deepcopy(admin_business_capture())
    for event in captured:
        if isinstance(event.get("result"), str):
            event["result"] = "password=isolated-password\n" + event["result"] * 300
    acceptance.captured_tool_events = lambda *_args: captured
    data = admin_persisted_data()
    monkeypatch.setattr(acceptance, "api_get", lambda path: (
        data["report"] if "/reports/" in path else data["dataset"] if path.endswith("/dataset-one")
        else {"items": [data["dataset"]]}
    ))
    root = evidence_path.parents[2]
    monkeypatch.setattr(acceptance, "WEBTEST_ROOT", root)
    with pytest.raises((AssertionError, FileNotFoundError)):
        acceptance.run("admin_scenario")
    text = evidence_path.read_text(encoding="utf-8")
    assert "isolated-password" not in text
    assert "contract_verified" not in text


class _SocketStub:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        pass

    def settimeout(self, _timeout):
        pass

    def connect_ex(self, _address):
        return 10061


def test_browser_observer_stops_after_terminal_signal():
    finished = threading.Event()
    finished.set()
    observations = observe_chrome("dual", time.monotonic() + 1, finished)
    assert observations == []


def test_browser_observer_preserves_preexisting_browser_evidence():
    finished = threading.Event()
    with patch("scripts.accept_browser_worker.chrome_observation", return_value={
        "pid": 123, "launch_id": "known", "profile": "chrome-profile",
        "managed": True, "instance_id": "bound-id", "daemon_alive": True,
    }):
        def observer():
            result = observe_chrome("greeting", time.monotonic() + 2, finished)
            assert result[0]["launch_id"] == "known"
            assert len(result) == 1
        thread = threading.Thread(target=observer)
        thread.start()
        finished.wait(0.1)
        finished.set()
        thread.join(timeout=3)
    assert not thread.is_alive()
