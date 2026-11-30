"""Deterministic lifecycle of the local Worker browser acceptance collector."""
from __future__ import annotations

import io
import threading
import time
import urllib.error

import pytest
from queue import Empty, Queue

from unittest.mock import patch

from scripts.accept_browser_worker import (
    captured_tool_events, follow_run, health_ready, observe_chrome,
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
