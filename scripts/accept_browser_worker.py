"""Non-destructive acceptance against the live local LangGraph workers.

Creates only a LangGraph thread/run and local Chrome browser-tab activity. No
project data, credentials, business pages, external navigation, daemon
restart, or Git operations are involved.
"""
from __future__ import annotations

import argparse
import io
import itertools
import asyncio
import json
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:2026"
OWNER = ROOT / "data" / "web_browser"
CAPTURE_ROOT = ROOT / "data" / "dsh_runtime"


def post(path: str, payload: dict, timeout: int = 300) -> dict:
    request = urllib.request.Request(
        BASE + path, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        body = error.read(12000).decode("utf-8", errors="replace")
        raise RuntimeError(f"POST {path} returned HTTP {error.code}: {body}") from error


def get(path: str, timeout: int = 30) -> dict | list:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(BASE + path, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def initial_chrome_observation() -> dict | None:
    """A stale owner record is not a running browser; record its identity."""
    from deeptutor.testlab_backend.agents.web_mcp.shared_browser import (
        managed_browser_identity, profile_dir,
    )
    try:
        return chrome_observation()
    except RuntimeError as error:
        with socket.socket() as sock:
            sock.settimeout(1)
            listening = sock.connect_ex(("127.0.0.1", 9222)) == 0
        if listening:
            # Do not launch or adopt a browser when CDP has an unknown owner.
            raise
        owner = managed_browser_identity() or {}
        print("INITIAL_CHROME_ABSENT", json.dumps({
            "reason": str(error), "stale_owner_pid": owner.get("pid"),
            "stale_launch_id": owner.get("launch_id"), "profile": profile_dir().name,
        }, ensure_ascii=False), flush=True)
        return None


def chrome_observation() -> dict:
    from deeptutor.testlab_backend.agents.web_mcp.shared_browser import (
        browser_allocation, managed_browser_identity, profile_dir, probe_managed_chrome,
    )
    from deeptutor.testlab_backend.api.v2.bsk_daemon import read_browserskill_status
    managed = probe_managed_chrome()
    identity = browser_allocation()
    owner = managed_browser_identity() or {}
    status = asyncio.run(read_browserskill_status())
    expected = identity["TESTLAB_WEB_BSK_INSTANCE_ID"]
    matches = [item.instance_id for item in status.browsers
               if not item.unresponsive and item.instance_id == expected]
    if not status.alive or len(matches) != 1:
        raise RuntimeError(f"dedicated BrowserSkill instance not verified: {len(matches)}")
    return {"pid": managed["pid"], "launch_id": owner.get("launch_id"),
            "profile": profile_dir().name, "managed": managed["managed"],
            "instance_id": expected, "daemon_alive": status.alive}


def final_ai(history: list[dict]) -> dict:
    for checkpoint in history:
        for message in reversed(checkpoint.get("values", {}).get("messages", [])):
            if message.get("type") == "ai":
                return message
    raise RuntimeError("run returned no AI result")


def follow_run(
    tid: str, rid: str, deadline: float, finished: threading.Event,
    cancelled: threading.Event, response_holder: list[io.BufferedIOBase | None],
) -> list[dict]:
    """Read live tool events until /join; allow its caller to close replay EOF."""
    events: list[dict] = []
    ended = False
    last_id = ""
    while time.monotonic() < deadline and not ended and not cancelled.is_set():
        parameters = "/stream"
        if last_id:
            parameters += "?" + urllib.parse.urlencode({"last_event_id": last_id})
        request = urllib.request.Request(
            f"{BASE}/threads/{tid}/runs/{rid}{parameters}",
            headers={"Accept": "text/event-stream"},
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(
                request, timeout=min(10, max(1, int(deadline - time.monotonic()))),
            ) as response:
                response_holder[0] = response
                name = ""
                data: list[str] = []
                while not cancelled.is_set():
                    if time.monotonic() >= deadline:
                        raise RuntimeError(f"acceptance run {rid} stream timed out")
                    raw_line = response.readline()
                    if not raw_line:
                        break
                    line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                    if line.startswith("id:"):
                        last_id = line[3:].strip()
                    elif line.startswith("event:"):
                        name = line[6:].strip()
                    elif line.startswith("data:"):
                        data.append(line[5:].lstrip())
                    elif not line and data:
                        text = "\n".join(data)
                        data.clear()
                        if name in ("custom", "error"):
                            payload = json.loads(text)
                            item = payload if name == "custom" else {"kind": name, "error": payload}
                            if item.get("kind") in ("tool_call", "tool_result", "error"):
                                events.append(item)
                                print("STREAM_EVIDENCE", json.dumps(item, ensure_ascii=False)[:6000], flush=True)
                        if name in ("end", "error"):
                            ended = True
                            break
        except (OSError, ValueError):
            # A response can be closed before this thread enters the context
            # manager, not just while blocked in readline(). Treat its resulting
            # transport error as normal only after terminal /join cancellation.
            if not cancelled.is_set():
                raise
    if cancelled.is_set():
        # /join owns completion, not an optional replay stream. close() interrupts
        # the blocked read; this is not a silently ignored transport failure.
        response.close()
    elif finished.is_set():
        # /join and final_run own terminal execution state, not an optional replay.
        print("STREAM_NOTICE terminal run closed without an end event", flush=True)
    elif not ended:
        raise RuntimeError(f"run {rid} stopped before terminal completion was observed")
    return events


def verified_browser_or_stale() -> dict | None:
    """Do not count a stale owner file as a real browser launch."""
    try:
        return chrome_observation()
    except RuntimeError as error:
        with socket.socket() as sock:
            sock.settimeout(1)
            if sock.connect_ex(("127.0.0.1", 9222)) == 0:
                raise RuntimeError("unverified browser remains on CDP") from error
        print("VERIFIED_CHROME_ABSENT", str(error), flush=True)
        return None


def observe_chrome(mode: str, deadline: float, finished: threading.Event) -> list[dict]:
    observations: list[dict] = []
    while not finished.is_set():
        finished.wait(0.05)
        if time.monotonic() >= deadline:
            raise RuntimeError("browser observation timed out")
        try:
            snapshot = chrome_observation()
        except RuntimeError:
            pass
        else:
            if snapshot not in observations:
                observations.append(snapshot)
                print("MANAGED_CHROME_OBSERVED", json.dumps(snapshot), flush=True)
        finished.wait(0.2)
    return observations


def captured_tool_events(tid: str, execution_id: str) -> list[dict]:
    path = (CAPTURE_ROOT / tid / "executions" / execution_id
            / "learning" / "events.jsonl")
    if not path.is_file():
        raise RuntimeError(f"no captured tool-event evidence at {path}")
    calls: dict[str, str] = {}
    events: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        item = json.loads(line)
        kind = item.get("type")
        if kind not in ("tool_call", "tool_result", "error"):
            continue
        raw = dict(item.get("raw") or {})
        call_id = raw.get("callId") if isinstance(raw.get("callId"), str) else ""
        name = item.get("tool_name")
        if kind == "tool_call" and call_id and isinstance(name, str):
            calls[call_id] = name
        events.append({
            "kind": kind,
            # DSH tool_result carries the callId in this field. Join it back to
            # its tool_call instead of mistaking the identifier for an MCP name.
            "tool_name": calls.get(call_id) if kind == "tool_result" else name,
            "captured_tool_name": name, "callId": call_id,
            "input": raw.get("input") if kind == "tool_call" else None,
            "status": raw.get("status"), "result": raw.get("result"),
            "error": item.get("error"),
        })
    print("CAPTURE_TOOL_EVENTS", json.dumps(events, ensure_ascii=False)[:30000], flush=True)
    return events


def result_payload(event: dict) -> object:
    """Read the leading JSON result; BrowserSkill appends its observation text."""
    raw = event.get("result")
    if not isinstance(raw, str):
        return raw
    try:
        value, _end = json.JSONDecoder().raw_decode(raw.lstrip())
    except ValueError:
        return raw
    return value


def health_ready(event: dict) -> bool:
    payload = result_payload(event)
    if isinstance(payload, dict) and payload.get("status") == "ready":
        return True
    # Playwright embeds the JSON response in a YAML code block with escaped quotes.
    # BrowserSkill's leading JSON is its observation metadata, so retain the body too.
    return any(marker in str(event.get("result", payload)) for marker in (
        '{"status":"ready"}', '{\\"status\\":\\"ready\\"}',
    ))


def persist_acceptance(safe: dict, mode: str, results: list[dict]) -> None:
    safe["captured_tool_results"] = [item for item in results if item["kind"] == "tool_result"]
    path = ROOT / "data" / "tmp" / f"testlab-browser-acceptance-{mode}-{safe['run_id']}.json"
    path.write_text(json.dumps(safe, ensure_ascii=False, indent=2), encoding="utf-8")
    safe["evidence_file"] = str(path.relative_to(ROOT))
    print("ACCEPTANCE_EVIDENCE", safe["evidence_file"], flush=True)


def run(mode: str) -> None:
    assistants = post("/assistants/search", {"graph_id": "web_agent", "limit": 10})
    assistant = next(item for item in assistants if item["graph_id"] == "web_agent")
    if mode == "greeting":
        prompt = "这是本地新 Worker 验收。只回复 LOCAL_ACCEPTANCE_OK，不调用任何工具。"
        metadata = {"purpose": "worker-browser-lazy-greeting-20261122"}
    else:
        prompt = (
            "这是独立的本机浏览器验收，不生成或修改任何项目文件、测试、数据或配置。"
            "请只访问 http://127.0.0.1:8200/health，不访问外部网站、不接管现有标签页。"
            "先使用 Playwright 的 browser_navigate 和 browser_snapshot 读取本机健康页。"
            "然后使用 BrowserSkill：bsk_session start 创建新的独立任务会话；"
            "用 bsk_page navigate 到同一路径，并用 bsk_inspect observe 读取页面；"
            "bsk_inspect 只需要 action=observe 和 session 参数，不要添加 timeout_ms。"
            "最后 bsk_session stop 停止该会话。两个工具必须都真实调用，不能用文本猜测"
            "或以另一类工具冒充。每一步严格使用工具参数 schema；若参数报错，只改错误参数，"
            "不更换工具。完成后说明两个工具读到的状态；若工具报错，如实返回错误。"
        )
        metadata = {"purpose": "worker-browser-lazy-dual-20261122"}
    thread = post("/threads", {"metadata": metadata})
    tid = thread["thread_id"]
    print("THREAD_ID", tid, flush=True)
    configuration = {
        "model_name": "Kimi-K3", "project_identifier": "PR-1",
        "web_execution_mode": "headful", "project_id": "PR-1",
        "thread_id": tid,
    }
    observations: list[dict] = []
    observer_errors: list[str] = []
    browser_observer_done = threading.Event()

    def observe() -> None:
        try:
            observed = observe_chrome(mode, deadline, finished)
            observations.extend(observed)
        except BaseException as error:  # Verification failures must remain visible.
            observer_errors.append(str(error))
        finally:
            browser_observer_done.set()
    initial = initial_chrome_observation()
    print("PREEXISTING_MANAGED_CHROME", json.dumps(initial), flush=True)
    if mode == "greeting":
        if initial is None:
            print("LAZY_LAUNCH_CHECK_ARMED no browser before ordinary chat", flush=True)
        else:
            print("LAZY_LAUNCH_CHECK_ARMED ordinary chat must preserve existing Chrome", flush=True)
    preexisting_owner_pid = initial["pid"] if initial else None
    preexisting_launch_id = initial["launch_id"] if initial else None

    created = post(f"/threads/{tid}/runs", {
        "assistant_id": assistant["assistant_id"],
        "input": {"messages": [{"role": "user", "content": prompt}]},
        "config": {"configurable": configuration, "recursion_limit": 30},
        "stream_mode": ["custom", "values"],
        "durability": "exit",
    })
    rid = created["run_id"]
    print("RUN_ID", rid, flush=True)
    finished = threading.Event()
    deadline = time.monotonic() + 300
    stream_result: list[list[dict]] = []
    stream_errors: list[BaseException] = []
    cancelled = threading.Event()
    responses: list[io.BufferedIOBase | None] = [None]
    def stream_worker() -> None:
        try:
            stream_result.append(follow_run(tid, rid, deadline, finished, cancelled, responses))
        except BaseException as error:
            if cancelled.is_set():
                print("STREAM_NOTICE replay response closed after terminal /join", flush=True)
            else:
                stream_errors.append(error)

    watcher = threading.Thread(target=observe, name="acceptance-browser-observer", daemon=True)
    watcher.start()
    stream_thread = threading.Thread(target=stream_worker, name="acceptance-run-stream")
    stream_thread.start()
    try:
        result = get(f"/threads/{tid}/runs/{rid}/join", timeout=330)
    finally:
        finished.set()
        cancelled.set()
        if responses[0] is not None:
            responses[0].close()
        stream_thread.join(timeout=12)
        watcher.join(timeout=min(30, max(1, int(deadline - time.monotonic()))))
        browser_observer_done.wait(timeout=5)
    if stream_thread.is_alive():
        raise RuntimeError("acceptance event stream did not finish with the run")
    if watcher.is_alive() or not browser_observer_done.is_set():
        raise RuntimeError("browser observer did not finish with the run")
    if stream_errors:
        raise stream_errors[0]
    tool_events = stream_result[0] if stream_result else []
    final_run = get(f"/threads/{tid}/runs/{rid}")
    ai = {}
    try:
        ai = final_ai([{"values": result}])
    except RuntimeError:
        thread_state = get(f"/threads/{tid}/state")
        if thread_state.get("values"):
            try:
                ai = final_ai([thread_state])
            except RuntimeError:
                ai = {}
    meta = ai.get("additional_kwargs", {}).get("dsh_meta", {})
    owner_after = verified_browser_or_stale()
    browser_change = (next((number for number, item in enumerate(observations)
                            if item["pid"] != preexisting_owner_pid), None))
    lazy_launch_verified = (
        mode == "dual" and initial is None and bool(observations)
        and all(item["launch_id"] and item["launch_id"] != preexisting_launch_id
                for item in observations)
    )
    safe = {
        "thread_id": tid, "run_id": rid, "execution_id": meta.get("execution_id"),
        "dsh_session_id": meta.get("dsh_session_id"),
        "run_status": final_run.get("status"),
        "run_error": final_run.get("error"), "tool_events": tool_events[:100],
        "stream_event_count": len(tool_events),
        "answer": ai.get("content"), "dsh_error": meta.get("dsh_error"),
        "tool_call_count": meta.get("dsh_tool_call_count"),
        "tool_calls": [
            {"name": call.get("name"), "callId": call.get("callId")}
            for call in meta.get("dsh_tool_calls", [])
        ],
        "chrome_observations": observations,
        "observer_errors": observer_errors,
        "owner_exists_after": owner_after is not None,
        "owner_record_remains": (OWNER / "browser-owner.json").is_file(),
        "verified_chrome_after": owner_after,
        "preexisting_chrome": initial,
        "lazy_launch_verified": lazy_launch_verified,
        "owner_changed_observed": browser_change is not None,
        "browser_change_note": (
            "Started from no verified CDP listener; observed a new managed browser."
            if initial is None else
            "A verified shared Chrome already existed; no cold-start claim."
        ),
    }
    with socket.socket() as sock:
        sock.settimeout(1)
        safe["cdp_9222_after"] = sock.connect_ex(("127.0.0.1", 9222))
    print("ACCEPTANCE_RESULT", json.dumps(safe, ensure_ascii=False), flush=True)
    assert final_run.get("status") == "success" and not final_run.get("error"), safe
    if mode == "greeting":
        assert "LOCAL_ACCEPTANCE_OK" in ai.get("content", ""), safe
    assert isinstance(result, dict) and result.get("messages"), safe
    assert meta.get("dsh_error") is None, safe
    assert not observer_errors, safe
    if mode == "greeting":
        assert meta.get("dsh_tool_call_count") == 0, safe
        assert not safe["lazy_launch_verified"], safe
        assert not safe["owner_changed_observed"], safe
        assert safe["owner_exists_after"] == (initial is not None), safe
        assert safe["cdp_9222_after"] != 0 if initial is None else safe["cdp_9222_after"] == 0, safe
    else:
        names = [call["name"] or "" for call in safe["tool_calls"]]
        playwright = [name for name in names if "playwright__browser_" in name]
        bsk = [name for name in names if "browserskill__bsk_" in name]
        assert "mcp__playwright__browser_navigate" in names, safe
        assert "mcp__playwright__browser_snapshot" in names, safe
        assert playwright and bsk, safe
        assert any("bsk_session" in name for name in names), safe
        assert any("bsk_page" in name for name in names), safe
        assert any("bsk_inspect" in name for name in names), safe
        assert observations and all(
            item["instance_id"] == observations[0]["instance_id"] for item in observations
        ), safe
        assert safe["lazy_launch_verified"] or initial is not None, safe
        # Prefer the complete redacted capture so preview truncation cannot erase
        # the actual health body the model consumed.
        captured = captured_tool_events(tid, meta.get("execution_id", ""))
        results = [item for item in captured if item.get("kind") == "tool_result"]
        assert len(captured) == len(safe["tool_calls"]) * 2, safe
        assert results and all(item.get("status") == "completed" for item in results), safe
        assert all(item.get("tool_name") in names for item in results), safe
        ready_snapshots = [item for item in results
                           if item.get("tool_name") == "mcp__playwright__browser_snapshot"
                           and health_ready(item)]
        ready_observations = [item for item in results
                              if item.get("tool_name") == "mcp__browserskill__bsk_inspect"
                              and health_ready(item)]
        assert ready_snapshots and ready_observations, safe
        session_results = [result_payload(item) for item in results
                           if item.get("tool_name") == "mcp__browserskill__bsk_session"]
        started = [item["session_id"] for item in session_results
                   if isinstance(item, dict) and isinstance(item.get("session_id"), str)]
        stopped = [item["stopped"] for item in session_results
                   if isinstance(item, dict) and isinstance(item.get("stopped"), list)]
        assert len(started) == 1 and len(stopped) == 1, safe
        assert stopped[0] == started, (started, stopped)
        # A pre-existing verified browser is not owned by this run and must stay.
        # A browser launched for this cold-start run must be closed and deregistered.
        assert safe["owner_exists_after"] == (initial is not None), safe
        assert safe["cdp_9222_after"] != 0 if initial is None else safe["cdp_9222_after"] == 0, safe
    persist_acceptance(safe, mode, results)
    assert isinstance(safe["answer"], str) and safe["answer"], safe
    assert safe["dsh_error"] is None, safe


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["greeting", "dual"])
    run(parser.parse_args().mode)
