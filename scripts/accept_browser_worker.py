"""Acceptance against the live local LangGraph workers.

``greeting`` and ``dual`` create a thread/run and bounded browser activity.
The explicitly selected ``admin_scenario`` also creates a platform-admin
account, updates its authorized runtime dataset and executes its Web suite.
Those business effects are retained. No daemon restart, account deletion,
historical-result rewrite or Git operation is performed.
"""
from __future__ import annotations

import argparse
import io
import itertools
import asyncio
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:2026"
API_BASE = "http://127.0.0.1:8200/api/v2"
WEBTEST_ROOT = ROOT / "backend" / "workspace" / "webtest"
MODEL = "Kimi-K3"
SOCKET_FACTORY = socket.socket


def _cdp_port() -> int:
    """The platform CDP port is a single source; never hardcode a project port."""
    from deeptutor.testlab_backend.agents.web_mcp.shared_browser import cdp_endpoint

    return int(urllib.parse.urlparse(cdp_endpoint()).port)
OWNER = ROOT / "data" / "web_browser"
CAPTURE_ROOT = ROOT / "data" / "dsh_runtime"
ADMIN_SUB_FUNCTION_ID = "2f1879e4-87fd-4cf5-b1ef-fd12550df789"
ADMIN_WEB_TEST_ID = "e7ffe95a-ccc4-4a3d-a1ce-66e4dfdb3851"
ADMIN_SCRIPT_PATH = "tests/PR-1/WT-20261203-178E/test_case.py"
ADMIN_DATASET_NAME = "自动化运行记录/WSF-1002/新增平台管理员"
ADMIN_CASE_NAMES = (
    "test_create_platform_admin_and_dataset",
    "test_new_platform_admin_login_success",
    "test_new_platform_admin_wrong_password_rejected",
    "test_new_platform_admin_blank_password_validation",
)


def api_get(path: str, timeout: int = 30) -> dict | list:
    request = urllib.request.Request(
        API_BASE + path, headers={"Accept": "application/json"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def redacted(value):
    """Redact known and shaped secrets before any evidence reaches disk/stdout."""
    secret_keys = ("password", "passwd", "secret", "token", "cookie", "credential")
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if any(marker in lowered for marker in secret_keys):
                cleaned[key] = "<redacted>" if item not in (None, "") else item
            else:
                cleaned[key] = redacted(item)
        return cleaned
    if isinstance(value, list):
        return [redacted(item) for item in value]
    if isinstance(value, str):
        if len(value) > 12000:
            return f"<omitted {len(value)} characters; original is in the DSH capture>"
        # Skill documentation may contain literal passwords only as examples;
        # preserve public documentation while hiding actual generated credentials.
        prefixes = ('"qa1002pm_", "qa1002platform_', '"Qa9!')
        if any(prefix in value for prefix in prefixes):
            return "<redacted>"
        # Conservative key-value recognition handles plain/JSON/YAML strings.
        # It deliberately applies to every event printed from a captured run.
        return re.sub(
            r'((?:password|passwd|secret|token|cookie|credential)[\\"\s:=]+)([^\\",;\s}]{4,})',
            lambda match: match.group(1) + "<redacted>", value, flags=re.IGNORECASE,
        )
    return value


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
        with SOCKET_FACTORY() as sock:
            sock.settimeout(1)
            listening = sock.connect_ex(("127.0.0.1", _cdp_port())) == 0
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
        values = checkpoint.get("values", checkpoint)
        for message in reversed(values.get("messages", [])):
            if not isinstance(message, dict):
                continue
            if message.get("type") == "ai" or message.get("role") == "assistant":
                return message
    raise RuntimeError("run returned no AI result")


def cancel_run(tid: str, rid: str, timeout: int = 30) -> dict:
    """Only cancel this allocated run; report its actual response, never invent a terminal state."""
    try:
        request = urllib.request.Request(
            f"{BASE}/threads/{tid}/runs/{rid}/cancel?action=interrupt&wait=true",
            data=b"{}", headers={"Content-Type": "application/json"}, method="POST",
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=timeout) as response:
            if not 200 <= response.status < 300:
                raise RuntimeError(f"cancel HTTP {response.status}")
            detail = json.loads(response.read().decode("utf-8"))
        return {
            "requested": True,
            "status": detail.get("status", "unknown") if isinstance(detail, dict) else "unknown",
        }
    except Exception as exc:
        return {"requested": True, "status": "not_confirmed", "error": f"{type(exc).__name__}: {exc}"[:800]}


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
        with SOCKET_FACTORY() as sock:
            sock.settimeout(1)
            if sock.connect_ex(("127.0.0.1", _cdp_port())) == 0:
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
    print("CAPTURE_TOOL_EVENTS", json.dumps(redacted(events), ensure_ascii=False)[:30000], flush=True)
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


def verify_browser_contract(safe: dict, captured: list[dict], initial: dict | None) -> list[dict]:
    """Verify real BrowserSkill results, or a single explicitly evidenced fallback."""
    names = [call["name"] or "" for call in safe["tool_calls"]]
    results = [item for item in captured if item.get("kind") == "tool_result"]
    safe["captured_tool_events"] = captured[:200]
    assert results and all(item.get("tool_name") in names for item in results), {
        "reason": "tool call/result pair incomplete", "tool_calls": safe["tool_calls"],
    }
    bsk_results = [item for item in results
                   if item.get("tool_name", "").startswith("mcp__browserskill__bsk_")]
    playwright_results = [item for item in results
                          if item.get("tool_name", "").startswith("mcp__playwright__browser_")]
    assert bsk_results, {"reason": "BrowserSkill was not actually invoked"}
    ready_observations = [
        item for item in bsk_results
        if item.get("tool_name") == "mcp__browserskill__bsk_inspect" and health_ready(item)
    ]
    ready_snapshots = [
        item for item in playwright_results
        if item.get("tool_name") == "mcp__playwright__browser_snapshot" and health_ready(item)
    ]
    errors = [item for item in results if item.get("status") != "completed"]
    assert ready_observations or ready_snapshots, {
        "reason": "no completed health-page observation",
        "errors": errors[:8],
    }
    channel = "browserskill" if ready_observations else "playwright_fallback"
    safe["browser_acceptance_channel"] = channel
    if channel == "browserskill":
        assert not errors, {"reason": "browser tool returned error", "errors": errors[:8]}
        assert not playwright_results, {
            "reason": "available BrowserSkill must remain the primary channel",
            "playwright_results": playwright_results[:4],
        }
    else:
        # The platform guard writes the unavailable-channel diagnosis into the
        # actual failed BrowserSkill result. A normal failed page assertion is
        # not a valid reason to switch channels and claim a clean acceptance.
        unavailable = [
            item for item in errors
            if item.get("tool_name", "").startswith("mcp__browserskill__bsk_")
            and "通道不可用" in str(item.get("result") or item.get("error") or "")
        ]
        assert len(unavailable) == 1 and errors == unavailable, {
            "reason": "Playwright fallback requires exactly one original BrowserSkill channel error",
            "errors": errors[:8],
        }
        navigations = [item for item in playwright_results
                       if item.get("tool_name") == "mcp__playwright__browser_navigate"]
        assert len(navigations) == 1 and len(ready_snapshots) == 1, {
            "reason": "Playwright fallback must be one navigate and one health-page snapshot",
        }
        safe["browser_acceptance_note"] = "Playwright 互补须与原始 BrowserSkill 通道错误一起审查；不能替代主链通过结论"

    session_actions = {
        item.get("callId"): (item.get("input") or {}).get("action")
        for item in captured if item.get("kind") == "tool_call"
        and item.get("tool_name") == "mcp__browserskill__bsk_session"
        and isinstance(item.get("input"), dict)
    }
    starts = [item for item in bsk_results
              if item.get("tool_name") == "mcp__browserskill__bsk_session"
              and session_actions.get(item.get("callId")) == "start"]
    stops = [item for item in bsk_results
             if item.get("tool_name") == "mcp__browserskill__bsk_session"
             and session_actions.get(item.get("callId")) == "stop"]
    started = [result_payload(item).get("session_id") for item in starts
               if isinstance(result_payload(item), dict)
               and isinstance(result_payload(item).get("session_id"), str)]
    stopped_ids = [session_id for item in stops
                   if isinstance(result_payload(item), dict)
                   for session_id in (result_payload(item).get("stopped") or [])]
    if channel == "browserskill" or started:
        assert len(starts) == 1 and len(stops) == 1 and stopped_ids == started, {
            "reason": "BrowserSkill session create/stop mismatch",
            "started": started, "stopped": stopped_ids,
        }
    assert safe["chrome_observations"] and all(
        item["instance_id"] == safe["chrome_observations"][0]["instance_id"]
        for item in safe["chrome_observations"]
    ), safe
    assert safe["lazy_launch_verified"] or initial is not None, safe
    # A pre-existing verified browser must remain. A cold-start owned Chrome
    # must be gone, including its CDP listener, before reporting a pass.
    assert safe["owner_exists_after"] == (initial is not None), safe
    assert safe["cdp_port_after"] != 0 if initial is None else safe["cdp_port_after"] == 0, safe
    return results


def persist_acceptance(safe: dict, mode: str, results: list[dict]) -> None:
    safe["captured_tool_results"] = [item for item in results if item["kind"] == "tool_result"]
    path = ROOT / "data" / "tmp" / f"testlab-browser-acceptance-{mode}-{safe['run_id']}.json"
    safe["evidence_file"] = str(path.relative_to(ROOT))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(redacted(safe), ensure_ascii=False, indent=2), encoding="utf-8",
    )
    print("ACCEPTANCE_EVIDENCE", safe["evidence_file"], flush=True)


async def _read_admin_artifacts() -> dict:
    """Use the same official read tools as the agent, not download URLs."""
    from deeptutor.testlab_backend.agents.web_mcp.tools.test_artifacts_tools import (
        get_artifact_content, get_web_sub_function_artifacts,
    )
    catalog = await get_web_sub_function_artifacts.coroutine(ADMIN_SUB_FUNCTION_ID)
    if not isinstance(catalog, dict) or not catalog.get("success"):
        return {"catalog": catalog, "artifacts": {}}
    artifacts = {}
    for item in catalog.get("artifacts", []):
        if item.get("type") in ("web_test_plan", "web_test_case", "web_test_script"):
            artifacts[item["type"]] = await get_artifact_content.coroutine(item["id"])
    return {"catalog": catalog, "artifacts": artifacts}


def _junit_report(detail: dict) -> tuple[Path, ET.Element]:
    config = detail.get("execution_config") or {}
    expected = f"allure-reports/PR-1/{detail.get('identifier')}/junit.xml"
    assert detail.get("has_junit") and config.get("junit_path") == expected, {
        "reason": "Web run JUnit path is missing or outside this run",
        "identifier": detail.get("identifier"), "junit_path": config.get("junit_path"),
    }
    path = (WEBTEST_ROOT / expected).resolve()
    assert path.is_relative_to(WEBTEST_ROOT.resolve()) and path.is_file(), {
        "reason": "persisted Web JUnit not found", "path": str(path),
    }
    return path, ET.parse(path).getroot()


def verify_admin_business_contract(safe: dict, captured: list[dict]) -> None:
    """A completed DSH is only transport evidence; prove the business end state."""
    def business(name: str) -> str:
        return f"mcp__testlab_biz__{name}"

    calls = {}
    results = {}
    for item in captured:
        call_id = item.get("callId")
        name = item.get("tool_name")
        if item.get("kind") == "tool_call" and call_id and name:
            calls[call_id] = {"name": name, "input": item.get("input") or {}}
        elif item.get("kind") == "tool_result" and call_id and call_id in calls:
            results[call_id] = item
    assert captured and len(calls) == len(results), {
        "reason": "business tool call/result pairs are incomplete or orphaned",
    }

    def successful(name: str):
        for call_id, call in calls.items():
            result = results[call_id]
            raw = result_payload(result)
            if call["name"] != business(name) or result.get("status") != "completed":
                continue
            payload = raw.get("result", raw) if isinstance(raw, dict) else raw
            if isinstance(payload, dict) and payload.get("success") is True:
                yield call, payload
        # A tool invocation returning a domain error is not a success merely
        # because DSH marked the MCP transport call completed.

    target_runs = [(call, payload) for call, payload in successful("run_webtest_suite")
                   if call["input"].get("web_test_id") == ADMIN_WEB_TEST_ID
                   and "case_name" not in call["input"]]
    prerequisite_input = {
        "web_test_id": "43aa0bd0-45f1-4880-b131-1edb83564965",
        "case_name": "test_valid_super_admin_login",
    }
    prerequisite_matches = []
    for call_id, call in calls.items():
        if call["name"] != business("run_webtest_suite"):
            continue
        supplied = call["input"]
        if all(supplied.get(key) == value for key, value in prerequisite_input.items()):
            result = results[call_id]
            raw = result_payload(result)
            payload = raw.get("result", raw) if isinstance(raw, dict) else {}
            if result.get("status") != "completed" or not isinstance(payload, dict):
                continue
            actual = {
                key: payload.get(key) for key in (
                    "selection_mode", "selected_case_name", "requested_case_name",
                    "resolved_case_count", "resolved_cases", "status",
                    "total", "passed", "failed", "skipped",
                )
            }
            assert (
                payload.get("success") is True
                and payload.get("selection_mode") == "single_case"
                and payload.get("selected_case_name") == "test_valid_super_admin_login"
                and payload.get("requested_case_name") == "test_valid_super_admin_login"
                and payload.get("resolved_case_count") == 1
                and len(payload.get("resolved_cases") or []) == 1
                and payload.get("status") == "completed"
                and payload.get("total") == payload.get("passed") == 1
                and payload.get("failed") == payload.get("skipped") == 0
                and len(payload.get("resolved_cases", [])) == 1
                and "[chromium]" not in supplied["case_name"]
            ), {"reason": "super-admin prerequisite was not exactly the unique passing case",
                "result": actual}
            prerequisite_matches.append(actual)
    assert len(prerequisite_matches) == 1, {
        "reason": "expected one verified unique super-admin prerequisite run",
        "matching_runs": len(prerequisite_matches),
    }

    target_runs = [item for item in target_runs if item[0]["input"].get("headless") is True]
    assert target_runs, {"reason": "target WSF-1002 suite was never executed"}
    final_call, final_run = target_runs[-1]
    assert not final_call["input"].get("base_url"), {
        "reason": "target execution changed its persisted environment",
    }
    assert (
        final_run.get("status") == "completed"
        and final_run.get("selection_mode") == "full_suite"
        and final_run.get("resolved_case_count", len(ADMIN_CASE_NAMES)) == len(ADMIN_CASE_NAMES)
        and final_run.get("total") == final_run.get("passed") == len(ADMIN_CASE_NAMES)
        and final_run.get("failed") == final_run.get("skipped") == 0
    ), {"reason": "final target suite did not pass all required cases",
        "identifier": final_run.get("identifier"), "total": final_run.get("total"),
        "passed": final_run.get("passed"), "failed": final_run.get("failed"),
        "skipped": final_run.get("skipped")}
    detail = api_get(f"/projects/PR-1/reports/runs/{final_run.get('run_id')}")
    assert detail.get("id") == final_run.get("run_id"), {
        "reason": "persisted run identity differs from invoked target",
    }
    assert (
        detail.get("status") == "completed"
        and detail.get("total") == detail.get("passed") == len(ADMIN_CASE_NAMES)
        and detail.get("failed") == detail.get("skipped") == 0
        and (detail.get("execution_config") or {}).get("script_path") == ADMIN_SCRIPT_PATH
        and (detail.get("execution_config") or {}).get("selection_mode") == "full_suite"
        and (detail.get("execution_config") or {}).get("execution_started") is True
    ), {"reason": "persisted target results or script ownership disagree",
        "identifier": detail.get("identifier")}
    _, junit_root = _junit_report(detail)
    junit_cases = list(junit_root.iter("testcase"))
    actual_case_names = {
        (case.get("name") or "").split("[")[0] for case in junit_cases
        if case.get("classname") == "tests.PR-1.WT-20261203-178E.test_case"
    }
    assert actual_case_names == set(ADMIN_CASE_NAMES) and len(junit_cases) == len(ADMIN_CASE_NAMES), {
        "reason": "JUnit does not contain exactly the four target cases",
        "actual": sorted(actual_case_names), "count": len(junit_cases),
    }
    assert not any(case.find("failure") is not None or case.find("error") is not None
                   or case.find("skipped") is not None for case in junit_cases), {
        "reason": "JUnit per-case evidence is not passed",
    }

    save_call_saved = None
    for call, payload in successful("save_web_test_script"):
        if call["input"].get("sub_function_id") == ADMIN_SUB_FUNCTION_ID:
            assert (
                call["input"].get("script_path")
                and Path(str(call["input"]["script_path"]).replace("\\", "/")).as_posix().endswith(ADMIN_SCRIPT_PATH)
                and call["input"].get("script_language") == "python"
                and len(call["input"].get("expected_version") or "") == 64
                and payload.get("web_test_id") == ADMIN_WEB_TEST_ID
                and payload.get("suite_path") == ADMIN_SCRIPT_PATH
                and len(payload.get("content_version") or "") == 64
            ), {"reason": "script save does not preserve the existing suite/version contract"}
            save_call_saved = payload
    assert save_call_saved is not None, {
        "reason": "this supplement run did not save its repaired script to the existing suite",
    }

    dataset_query = urllib.parse.urlencode({
        "module": "web", "search": ADMIN_DATASET_NAME,
    })
    datasets = api_get(f"/projects/PR-1/datasets?{dataset_query}")
    matches = [item for item in datasets.get("items", [])
               if item.get("name") == ADMIN_DATASET_NAME and item.get("module") == "web"]
    assert len(matches) == 1, {"reason": "authorized runtime dataset is not unique"}
    dataset = api_get(f"/projects/PR-1/datasets/{matches[0]['id']}")
    try:
        identity = json.loads(dataset.get("content") or "")
    except (TypeError, ValueError):
        identity = {}
    assert (
        dataset.get("kind") == "json" and isinstance(identity, dict)
        and identity.get("role") == "平台管理员"
        and all(identity.get(key) for key in ("username", "password", "display_name"))
    ), {"reason": "runtime dataset is missing its platform-admin credentials/role",
        "dataset_id": dataset.get("id")}

    artifact_data = asyncio.run(_read_admin_artifacts())
    artifacts = artifact_data.get("artifacts", {})
    script = artifacts.get("web_test_script") or {}
    cases = artifacts.get("web_test_case") or {}
    plan = artifacts.get("web_test_plan") or {}
    assert script.get("success") and script.get("content_version") == save_call_saved["content_version"], {
        "reason": "persisted script does not match this run's saved content hash",
    }
    script_text = script.get("content") or ""
    assert all(name in script_text for name in ADMIN_CASE_NAMES) and (
        "name=\"新建用户\"" in script_text and "name=\"运营概览\"" in script_text
    ), {"reason": "saved script lacks required cases or verified page assertions"}
    try:
        case_items = json.loads(cases.get("content") or "")
    except (TypeError, ValueError):
        case_items = []
    assert cases.get("success") and isinstance(case_items, list) and len(case_items) == 4, {
        "reason": "persisted structured case asset is not the existing four-case set",
    }
    assert plan.get("success"), {"reason": "test plan was not readable through the official tool"}
    case_text = json.dumps(case_items, ensure_ascii=False)
    assert (
        "+ 添加用户" in case_text and "新建用户" in case_text
        and "总览" in case_text and "运营概览" in case_text
        and "运营概览" in (plan.get("content") or "")
    ), {"reason": "structured case/plan locators are stale relative to the passing script"}
    safe["admin_business_verification"] = {
        "prerequisite": prerequisite_matches[0],
        "target_run": {
            "id": detail.get("id"), "identifier": detail.get("identifier"),
            "status": detail.get("status"), "total": detail.get("total"),
            "passed": detail.get("passed"), "failed": detail.get("failed"),
            "skipped": detail.get("skipped"), "script_path": ADMIN_SCRIPT_PATH,
            "junit_case_names": sorted(actual_case_names),
        },
        "saved_script_version": save_call_saved["content_version"],
        "dataset": {
            "id": dataset.get("id"), "name": dataset.get("name"),
            "updated_at": dataset.get("updated_at"), "role": identity["role"],
            "required_fields_present": True,
        },
        "artifact_hashes": {
            kind: content.get("content_version") for kind, content in artifacts.items()
        },
        "case_asset_disposition": "existing cases retained; not fabricated as newly created in this run",
    }


def run(mode: str) -> None:
    assistants = post("/assistants/search", {"graph_id": "web_agent", "limit": 10})
    assistant = next(item for item in assistants if item["graph_id"] == "web_agent")
    if mode == "admin_scenario":
        prompt = (
            "依赖超级管理员登录成功，点击管理后台-用户管理，新增平台管理员案例，"
            "以新增的账号密码为数据集，对现有的场景：平台管理员登录场景验证，"
            "补充测试案例和测试脚本"
        )
        metadata = {"purpose": "user-platform-admin-login-scenario-20261204"}
    elif mode == "greeting":
        prompt = "这是本地新 Worker 验收。只回复 LOCAL_ACCEPTANCE_OK，不调用任何工具。"
        metadata = {"purpose": "worker-browser-lazy-greeting-20261122"}
    else:
        prompt = (
            "这是独立的本机浏览器验收，不生成或修改任何项目文件、测试、数据或配置。"
            "请只访问 http://127.0.0.1:8200/health，不访问外部网站、不接管现有标签页。"
            "本次验收 BrowserSkill 主链，不要求 Playwright 与 BrowserSkill 同时工作。"
            "先加载 browser-skill skill；再用 BrowserSkill 的 bsk_session start 创建新的独立任务会话，"
            "用 bsk_page navigate 到该路径，并用 bsk_inspect observe 读取实际页面内容。"
            "导航后必须做一次 session 范围内的页面 sync/刷新观察，再读取健康正文。"
            "bsk_inspect 只需要 action=observe 和 session 参数，不要添加 timeout_ms。"
            "取得 status=ready 后，最后 bsk_session stop 精确停止刚创建的会话。"
            "这些工具必须实际调用，不能用文本猜测或以另一类工具冒充。"
            "BrowserSkill 通道可用时禁止先调用 Playwright；仅在发生浏览器通道不可用错误时，"
            "才允许根据既定策略明示原因，单次切到 Playwright 互补读取并关闭本次浏览器会话。"
            "每一步严格使用工具参数 schema，新增参数前先加载真实 skill/schema，"
            "不要反复导航或猜参。完成后如实说明读到的状态或原始错误。"
        )
        metadata = {"purpose": "worker-browser-browserskill-primary-20261203"}
    thread = post("/threads", {"metadata": metadata})
    tid = thread["thread_id"]
    print("THREAD_ID", tid, flush=True)
    configuration = {
        "model_name": MODEL, "project_identifier": "PR-1",
        "web_execution_mode": "headful", "project_id": "PR-1",
        "thread_id": tid,
    }
    if mode == "admin_scenario":
        # Mirror the Web-scenario page: config carries recursion only; the
        # validated agent context is a separate LangGraph transport property.
        configuration = {}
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
        "config": {
            "configurable": configuration,
            "recursion_limit": 400 if mode == "admin_scenario" else 30,
        },
        "context": {
            "project_identifier": "PR-1",
            "folder_id": "00000000-0000-0000-0000-000000000101",
            "template_type": "web_test",
            "enable_rag": True,
            "kb_name": "",
            "web_execution_mode": "headful",
        } if mode == "admin_scenario" else {},
        "stream_mode": ["custom", "values"],
        "durability": "exit",
    })
    rid = created["run_id"]
    prompt_path = ROOT / "data" / "tmp" / f"testlab-browser-acceptance-prompt-{mode}-{rid}.json"
    prompt_path.parent.mkdir(parents=True, exist_ok=True)
    prompt_path.write_text(json.dumps({
        "prompt": prompt, "thread_id": tid, "run_id": rid,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print("PROMPT_EVIDENCE", prompt_path.relative_to(ROOT), flush=True)
    print("RUN_ID", rid, flush=True)
    # Persist the allocated identity before joins or contract assertions. The
    # full redacted snapshot replaces this same run's file as evidence arrives.
    safe = {
        "thread_id": tid, "run_id": rid, "execution_id": None,
        "evidence_collection": [],
    }
    persist_acceptance(safe, mode, [])
    safe["evidence_collection"].append("run_identity")
    finished = threading.Event()
    deadline = time.monotonic() + (5400 if mode == "admin_scenario" else 300)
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
    join_error = None
    try:
        result = get(f"/threads/{tid}/runs/{rid}/join", timeout=5460 if mode == "admin_scenario" else 330)
    except BaseException as error:
        join_error = error
        result = {}
    finally:
        finished.set()
        cancelled.set()
        if responses[0] is not None:
            responses[0].close()
        stream_thread.join(timeout=12)
        watcher.join(timeout=min(30, max(1, int(deadline - time.monotonic()))))
        browser_observer_done.wait(timeout=5)
    try:
        if join_error is not None:
            raise join_error
        if stream_thread.is_alive():
            raise RuntimeError("acceptance event stream did not finish with the run")
        if watcher.is_alive() or not browser_observer_done.is_set():
            raise RuntimeError("browser observer did not finish with the run")
        if stream_errors:
            raise stream_errors[0]
        tool_events = stream_result[0] if stream_result else []
        safe.update({
            "join_error": f"{type(join_error).__name__}: {join_error}" if join_error else None,
            "tool_events": tool_events[:100], "stream_event_count": len(tool_events),
            "chrome_observations": observations, "observer_errors": observer_errors,
        })
        persist_acceptance(safe, mode, [])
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
    except BaseException:
        safe.update({
            "observation_stage_error": True,
            "chrome_observations": observations, "observer_errors": observer_errors,
        })
        persist_acceptance(safe, mode, [])
        raise
    meta = ai.get("additional_kwargs", {}).get("dsh_meta", {})
    safe.update({
        "execution_id": meta.get("execution_id"),
        "dsh_session_id": meta.get("dsh_session_id"),
        "run_status": final_run.get("status"),
        "run_error": final_run.get("error"),
        "tool_events": tool_events[:100],
        "stream_event_count": len(tool_events),
        "answer": ai.get("content"), "dsh_error": meta.get("dsh_error"),
        "tool_call_count": meta.get("dsh_tool_call_count"),
        "tool_calls": [
            {"name": call.get("name"), "callId": call.get("callId")}
            for call in meta.get("dsh_tool_calls", [])
        ],
        "chrome_observations": observations,
        "observer_errors": observer_errors,
        "dsh_terminal_reason": meta.get("dsh_terminal_reason"),
        "dsh_diagnostics": meta.get("dsh_diagnostics", []),
    })
    safe["evidence_collection"].append("worker_run")
    persist_acceptance(safe, mode, [])
    owner_after = verified_browser_or_stale()
    browser_change = (next((number for number, item in enumerate(observations)
                            if item["pid"] != preexisting_owner_pid), None))
    lazy_launch_verified = (
        mode != "greeting" and initial is None and bool(observations)
        and all(item["launch_id"] and item["launch_id"] != preexisting_launch_id
                for item in observations)
    )
    safe.update({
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
    })
    with SOCKET_FACTORY() as sock:
        sock.settimeout(1)
        safe["cdp_port"] = _cdp_port()
        safe["cdp_port_after"] = sock.connect_ex(("127.0.0.1", safe["cdp_port"]))
    safe["evidence_collection"].append("browser_cleanup")
    persist_acceptance(safe, mode, [])
    print("ACCEPTANCE_RESULT", json.dumps(redacted(safe), ensure_ascii=False)[:40000], flush=True)
    results: list[dict] = []
    try:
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
            assert safe["cdp_port_after"] != 0 if initial is None else safe["cdp_port_after"] == 0, safe
        elif mode == "admin_scenario":
            # Record the actual business tool evidence; the verifier below ties it
            # to current persisted artifacts and run results rather than AI prose.
            captured = captured_tool_events(tid, meta.get("execution_id", ""))
            safe["captured_tool_events"] = captured[:600]
            safe["evidence_collection"].append("worker_capture")
            results = [item for item in captured if item.get("kind") == "tool_result"]
            persist_acceptance(safe, mode, results)
            try:
                verify_admin_business_contract(safe, captured)
            except BaseException as error:
                safe["admin_business_contract_failure"] = f"{type(error).__name__}: {error}"
                persist_acceptance(safe, mode, results)
                raise
            safe["evidence_collection"].append("business_verified")
            persist_acceptance(safe, mode, results)
        else:
            # Capture availability has its own diagnosis. Do not turn an absent ID or
            # malformed evidence into a misleading "health page was not ready" claim.
            try:
                captured = captured_tool_events(tid, meta.get("execution_id", ""))
            except BaseException as error:
                safe["evidence_collection_failure"] = f"{type(error).__name__}: {error}"
                persist_acceptance(safe, mode, [])
                raise
            results = [item for item in captured if item.get("kind") == "tool_result"]
            safe["captured_tool_events"] = captured[:200]
            safe["evidence_collection"].append("worker_capture")
            persist_acceptance(safe, mode, results)
            try:
                results = verify_browser_contract(safe, captured, initial)
            except AssertionError as error:
                safe["browser_contract_failure"] = str(error)
                persist_acceptance(safe, mode, results)
                raise
        assert isinstance(safe["answer"], str) and safe["answer"], safe
        assert safe["dsh_error"] is None, safe
    except AssertionError as error:
        # A failed precondition is not a verified contract. Preserve its actual
        # assertion and all preceding worker/browser evidence before re-raising.
        safe["acceptance_assertion_failure"] = str(error)
        persist_acceptance(safe, mode, results)
        raise
    safe["evidence_collection"].append("contract_verified")
    persist_acceptance(safe, mode, results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["greeting", "dual", "admin_scenario"], nargs="?", default="dual")
    run(parser.parse_args().mode)
