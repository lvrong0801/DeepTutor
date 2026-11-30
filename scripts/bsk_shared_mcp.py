#!/usr/bin/env python3
"""Bind BrowserSkill MCP starts to an operator-verified test Chrome profile.

The installed Python MCP SDK and bsk both use newline-delimited JSON-RPC here.
Synchronous child-pipe readers avoid invalid Windows Proactor pipe handles;
separate threads ensure neither client nor child can backpressure the other.
Only the verified task session is tracked and stopped on normal cleanup; no
user tab, extension setting or shared daemon is stopped by this proxy.
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import subprocess
import sys
import threading
from typing import Any, BinaryIO


try:
    from scripts.browser_lazy_mcp import LazyBrowser
except ImportError:
    from browser_lazy_mcp import LazyBrowser


def bind_after_browser_activation(browser: LazyBrowser, state: "ProxyState") -> None:
    """Resolve identity only after the lazy lease has loaded the extension."""
    if not state.instance_id:
        from deeptutor.testlab_backend.agents.web_mcp.shared_browser import browser_allocation

        state.instance_id = browser_allocation()["TESTLAB_WEB_BSK_INSTANCE_ID"]


def trace_proxy_exception(channel: str, error: BaseException) -> None:
    """Expose protocol faults without logging page content or secret files."""
    if os.environ.get("TESTLAB_TRACE_BROWSER_STARTUP") != "1":
        return
    import traceback
    print(f"[bsk-proxy:{channel}]", file=sys.stderr, flush=True)
    traceback.print_exception(type(error), error, error.__traceback__, limit=10)


def bind_session_start(message: dict, instance_id: str) -> dict:
    """Inject the selected instance only into the real bsk_session start."""
    if message.get("method") != "tools/call":
        return message
    params = message.get("params")
    if not isinstance(params, dict):
        raise ValueError("BrowserSkill tools/call params 必须是对象")
    if params.get("name") != "bsk_session":
        return message
    arguments = params.get("arguments")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise ValueError("BrowserSkill 会话参数必须是对象")
    action = arguments.get("action")
    if action in {"request_prepare", "request_claim"}:
        # These daemon operations resume start requests captured by the server;
        # ``request`` intentionally has no --browser CLI option. Constrain all
        # selectors and forbid incognito rather than admitting a bypass.
        if arguments.get("incognito"):
            raise ValueError("共享测试 Chrome 不使用无痕会话")
        selected = arguments.get("browser", arguments.get("browser_instance_id"))
        if selected not in (None, instance_id):
            raise ValueError("BrowserSkill 会话实例不属于共享测试 Chrome")
        return message
    if action != "start":
        return message
    if arguments.get("incognito"):
        raise ValueError("共享测试 Chrome 不使用无痕会话")
    selected = arguments.get("browser", arguments.get("browser_instance_id"))
    if selected not in (None, instance_id):
        raise ValueError("BrowserSkill 会话实例不属于共享测试 Chrome")
    arguments.pop("browser_instance_id", None)
    return {**message, "params": {**params, "arguments": {
        **arguments, "action": "start", "browser": instance_id,
    }}}


def supported_tool_catalog(message: dict) -> dict:
    """Do not advertise an inspect timeout rejected by the installed CLI.

    bsk 0.4.2's MCP schema includes timeout_ms for every inspection action,
    while its action parser rejects that property. The proxy also defensively
    strips it before dispatch for clients with a previously cached schema.
    """
    # A JSON-RPC result does not carry the request's method. This proxy's
    # pending-start responses are handled separately; a tools array on the
    # native server stream is the unambiguous tool-catalog response.
    if "id" not in message or "method" in message:
        return message
    result = message.get("result")
    tools = result.get("tools") if isinstance(result, dict) else None
    if not isinstance(tools, list):
        return message
    updated = []
    for tool in tools:
        if not isinstance(tool, dict) or tool.get("name") != "bsk_inspect":
            updated.append(tool)
            continue
        schema = tool.get("inputSchema")
        properties = schema.get("properties") if isinstance(schema, dict) else None
        if isinstance(properties, dict) and "timeout_ms" in properties:
            schema = {**schema, "properties": {key: value for key, value in properties.items()
                                             if key != "timeout_ms"}}
            tool = {**tool, "inputSchema": schema}
        updated.append(tool)
    return {**message, "result": {**result, "tools": updated}}


def bind_inspect_arguments(message: dict) -> dict:
    """Only drop the one falsely advertised parameter; never hide other input errors."""
    params = message.get("params")
    if message.get("method") != "tools/call" or not isinstance(params, dict):
        return message
    arguments = params.get("arguments")
    if (params.get("name") != "bsk_inspect" or not isinstance(arguments, dict)
            or "timeout_ms" not in arguments):
        return message
    return {**message, "params": {**params, "arguments": {
        key: value for key, value in arguments.items() if key != "timeout_ms"
    }}}


def read_message(stream: BinaryIO) -> dict | None:
    line = stream.readline()
    if not line:
        return None
    message = json.loads(line)
    if not isinstance(message, dict):
        raise ValueError("MCP 消息必须是 JSON 对象")
    return message


def write_message(stream: BinaryIO, message: dict, lock: threading.Lock | None = None) -> None:
    payload = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
    if lock is None:
        stream.write(payload)
        stream.flush()
        return
    with lock:
        stream.write(payload)
        stream.flush()


def tool_error(request_id: Any, message: str) -> dict:
    return {
        "jsonrpc": "2.0", "id": request_id,
        "result": {"content": [{"type": "text", "text": message}], "isError": True},
    }


def session_instance(value: Any) -> str:
    """Inspect only a start result's instance; never log session payloads."""
    if not isinstance(value, dict) or "error" in value:
        raise ValueError("BrowserSkill 新会话未返回共享测试 Chrome 身份")
    if value.get("isError"):
        # Preserve the upstream tool's bounded error text. Hiding a start failure
        # behind "missing instance" makes an extension/daemon fault unobservable.
        texts = [item.get("text", "")[:2000] for item in value.get("content", [])
                 if isinstance(item, dict) and isinstance(item.get("text"), str)]
        detail = " ".join(texts).strip() or "上游工具未提供错误正文"
        raise ValueError(f"BrowserSkill 新会话启动失败：{detail}")
    instance = value.get("browser_instance_id")
    if isinstance(instance, str) and instance:
        return instance
    if "session_id" in value:
        raise ValueError("BrowserSkill 新会话未返回共享测试 Chrome 身份")
    for key in ("result", "structuredContent"):
        nested = value.get(key)
        if nested is not None:
            return session_instance(nested)
    content = value.get("content")
    if not isinstance(content, list):
        raise ValueError("BrowserSkill 新会话未返回可核验实例")
    for item in content:
        if not isinstance(item, dict) or item.get("type") != "text" or not isinstance(item.get("text"), str):
            raise ValueError("BrowserSkill 会话响应缺少可核验实例")
        try:
            nested = json.loads(item["text"])
        except json.JSONDecodeError:
            continue
        return session_instance(nested)
    raise ValueError("BrowserSkill 新会话未返回共享测试 Chrome 身份")


def session_details(value: Any) -> dict[str, str]:
    """Return only the validated identity of a real new BrowserSkill session."""
    if not isinstance(value, dict):
        raise ValueError("BrowserSkill 新会话响应不是对象")
    if "session_id" in value:
        session = value.get("session_id")
        instance = value.get("browser_instance_id")
        if (not isinstance(session, str) or not session.strip() or len(session) > 256
                or not isinstance(instance, str) or not instance.strip()):
            raise ValueError("BrowserSkill 新会话缺少合法的 session_id 或实例身份")
        return {"session_id": session, "browser_instance_id": instance}
    for key in ("result", "structuredContent"):
        nested = value.get(key)
        if isinstance(nested, dict):
            try:
                return session_details(nested)
            except ValueError:
                # An error result may have no session identity. The caller's
                # instance checker reports its precise upstream tool error.
                if not value.get("isError"):
                    raise
    content = value.get("content")
    if isinstance(content, list):
        for item in content:
            if not isinstance(item, dict) or item.get("type") != "text" or not isinstance(item.get("text"), str):
                continue
            try:
                nested = json.loads(item["text"])
            except json.JSONDecodeError:
                continue
            if isinstance(nested, dict):
                try:
                    return session_details(nested)
                except ValueError:
                    if not value.get("isError"):
                        raise
    raise ValueError("BrowserSkill 新会话返回中没有合法的 session_id")


def _private_aliases() -> dict[str, str]:
    """Read the backend-owned row only inside this native BSK child."""
    from pathlib import Path
    path = os.environ.get("PLAYWRIGHT_MCP_SECRETS_FILE", "")
    if not path:
        return {}
    if Path(path).stat().st_size > 64 * 1024:
        raise ValueError("BrowserSkill 私有数据集文件过大")
    aliases: dict[str, str] = {}
    for raw in Path(path).read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip()
        if not name.startswith("TESTLAB_DATA_"):
            continue
        try:
            value = json.loads(value)
        except json.JSONDecodeError as error:
            raise ValueError("BrowserSkill 私有数据集格式无效") from error
        if not isinstance(value, str) or not value or len(value) > 16384:
            raise ValueError("BrowserSkill 私有数据集包含无效字段")
        aliases[name] = value
    return aliases


class InvalidPrivateAlias(ValueError):
    """One undelivered tool-input error; it is not a channel/browser failure."""


def resolve_private_aliases(message: dict, state: "ProxyState") -> dict:
    """Resolve only a BSK fill value; other calls never receive secret data."""
    if message.get("method") != "tools/call":
        return message
    values = message.get("params")
    if not isinstance(values, dict) or not str(values.get("name", "")).startswith("bsk_"):
        return message
    arguments = values.get("arguments") or {}
    if not isinstance(arguments, dict):
        return message
    contains_alias = "TESTLAB_DATA_" in json.dumps(arguments, ensure_ascii=False)
    if not contains_alias:
        return message
    if state.private_aliases is None:
        state.private_aliases = _private_aliases()
    field = arguments.get("params")
    if (values.get("name") != "bsk_interact" or arguments.get("action") != "fill"
            or not isinstance(field, dict) or field.get("value") not in state.private_aliases):
        raise InvalidPrivateAlias("受保护数据集别名仅用于已绑定账号的 BrowserSkill fill value；本次未请求 native，原会话保持有效")
    return {**message, "params": {**values, "arguments": {**arguments, "params": {
        **field, "value": state.private_aliases[field["value"]],
    }}}}


def redact_private_result(message: dict, state: "ProxyState") -> dict:
    """Never return a native form echo containing a resolved secret to the model."""
    if not state.private_aliases:
        return message
    def redact(value):
        if isinstance(value, str):
            for alias, secret in state.private_aliases.items():
                value = value.replace(secret, alias)
            return value
        if isinstance(value, dict):
            return {key: redact(child) for key, child in value.items()}
        if isinstance(value, list):
            return [redact(child) for child in value]
        return value
    return redact(message)


def bind_session_usage(message: dict, state: "ProxyState") -> dict:
    """Keep every session-bound action on the exact verified task session."""
    if message.get("method") != "tools/call":
        return message
    values = message.get("params")
    if not isinstance(values, dict):
        return message
    name = str(values.get("name") or "")
    if not name.startswith("bsk_"):
        return message
    arguments = values.get("arguments") or {}
    if not isinstance(arguments, dict):
        raise ValueError("BrowserSkill 会话参数必须是对象")
    action = arguments.get("action")
    if name == "bsk_session" and action == "stop":
        state.begin_stop(message.get("id"), arguments.get("session"))
        return message
    if "session" in arguments:
        with state.lock:
            expected = state.session_id
            started = state.started and not state.stop_requested
        if not expected or not started:
            raise ValueError("BrowserSkill 必须先建立已核验的任务会话，不能操作日常或其他任务会话")
        if arguments.get("session") != expected:
            raise ValueError("BrowserSkill 后续操作必须使用本会话真实 session_id")
    return message


class ProxyState:
    """Track one verified session and make cleanup a bounded explicit call."""

    def __init__(self, instance_id: str) -> None:
        self.instance_id = instance_id
        self.private_aliases: dict[str, str] | None = None
        self.pending_starts: set[str] = set()
        self.pending_stops: dict[str, str] = {}
        self.stop_responses: queue.Queue[dict] = queue.Queue()
        self.session_id = ""
        self.started = False
        self.stop_requested = False
        self.stop_completed = False
        self.broken = False
        self.lock = threading.Lock()
        self.responses: queue.Queue[dict] = queue.Queue()
        self.response_received = threading.Event()
        self.failure: BaseException | None = None

    def wait_for_response(self, request_id: Any) -> bool:
        if not self.response_received.wait(timeout=60):
            self.fail()
            return True
        with self.lock:
            return self.broken

    def begin_start(self, message: dict) -> Any:
        request_id = message.get("id")
        with self.lock:
            if (self.broken or self.started or self.pending_starts
                    or request_id is None or str(request_id) in self.pending_starts):
                raise ValueError("BrowserSkill 每个 MCP 连接只允许一个会话启动请求，或此连接已拒绝")
            self.pending_starts.add(str(request_id))
        return request_id

    def is_start_response(self, message: dict) -> bool:
        with self.lock:
            return "id" in message and str(message["id"]) in self.pending_starts

    def verify_start(self, request_id: Any, message: dict) -> dict:
        with self.lock:
            if str(request_id) not in self.pending_starts:
                raise ValueError("收到未登记的 BrowserSkill 新会话响应")
        try:
            actual = session_instance(message)
            identity = session_details(message)
            if actual != self.instance_id or identity["browser_instance_id"] != self.instance_id:
                raise ValueError("BrowserSkill 实际会话不属于共享测试 Chrome，已拒绝后续操作")
            with self.lock:
                self.session_id = identity["session_id"]
                self.started = True
                self.stop_requested = False
                self.stop_completed = False
            return message
        except ValueError as error:
            self.fail()
            return tool_error(request_id, str(error))

    def begin_stop(self, request_id: Any, session: Any) -> None:
        with self.lock:
            if request_id is None:
                raise ValueError("BrowserSkill 停止会话缺少请求 ID")
            if (not self.started or self.stop_requested or not self.session_id
                    or session != self.session_id):
                raise ValueError("只能停止本次已核验且未停止的 BrowserSkill 会话")
            self.pending_stops[str(request_id)] = self.session_id
            self.stop_requested = True

    def complete_stop(self, request_id: Any, message: dict) -> bool:
        with self.lock:
            key = str(request_id)
            if key not in self.pending_stops:
                return False
            self.pending_stops.pop(key, None)
            self.stop_completed = True
            result = message.get("result")
            failed = "error" in message or (isinstance(result, dict) and result.get("isError") is True)
            self.stop_responses.put({"id": request_id, "completed": not failed})
            return True

    def prepare_cleanup(self) -> str:
        """At most one last stop; never replay a stop with an unknown outcome."""
        with self.lock:
            if not self.session_id or not self.started or self.stop_completed:
                return ""
            if self.stop_requested:
                return "wait"
            request_id = "__testlab_proxy_cleanup__"
            self.pending_stops[request_id] = self.session_id
            self.stop_requested = True
            return request_id

    def fail(self, error: BaseException | None = None) -> None:
        with self.lock:
            self.broken = True
            if error is not None:
                self.failure = error
        self.response_received.set()


def cleanup_task_session(child_stdin: BinaryIO, state: ProxyState, errors: queue.Queue[BaseException]) -> None:
    """Best-effort exact stop on EOF/error; never confuse completion with success."""
    request_id = state.prepare_cleanup()
    if not request_id:
        return
    try:
        if request_id != "wait":
            with state.lock:
                session = state.session_id
            write_message(child_stdin, {
                "jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                "params": {"name": "bsk_session", "arguments": {
                    "action": "stop", "session": session,
                }},
            })
        while True:
            try:
                result = state.stop_responses.get(timeout=8)
            except queue.Empty as error:
                raise TimeoutError("BrowserSkill 会话停止未在 8 秒内确认") from error
            if str(result.get("id")) == request_id:
                if not result.get("completed"):
                    raise RuntimeError("BrowserSkill 会话停止返回错误，未宣称已释放")
                return
    except (OSError, BrokenPipeError, RuntimeError, ValueError) as error:
        errors.put(f"BrowserSkill 会话清理未确认: {error}")


def client_to_server(
    child_stdin: BinaryIO, state: ProxyState, output_lock: threading.Lock,
    errors: queue.Queue[BaseException], browser: LazyBrowser | None = None,
) -> None:
    """Read the SDK's line-oriented messages and serialize starts with replies."""
    try:
        for line in sys.stdin.buffer:
            message: Any = None
            request_id: Any = None
            try:
                message = json.loads(line)
                if not isinstance(message, dict):
                    raise ValueError("MCP 消息必须是 JSON 对象")
                # Initialize/list operations never create Chrome. A real browser
                # action is what opens it; metadata keeps flowing as before.
                if browser is not None and message.get("method") == "tools/call":
                    lazy_params = message.get("params")
                    if isinstance(lazy_params, dict) and str(lazy_params.get("name", "")).startswith("bsk_"):
                        try:
                            browser.activate()
                            bind_after_browser_activation(browser, state)
                        except Exception as error:
                            trace_proxy_exception("activate", error)
                            request_id = message.get("id")
                            if request_id is None:
                                raise ValueError("浏览器工具调用缺少请求 ID") from error
                            # Return a tool error for this invocation; do not
                            # crash the whole MCP session or leave half-acquired
                            # browser resources without their normal cleanup.
                            write_message(sys.stdout.buffer, tool_error(
                                request_id, f"Chrome 未按本次工具调用启动: {error}",
                            ), output_lock)
                            continue
                # Observe the original action before injecting the selector.
                params = message.get("params")
                is_start = (message.get("method") == "tools/call" and isinstance(params, dict)
                            and params.get("name") == "bsk_session"
                            and isinstance(params.get("arguments"), dict)
                            and params["arguments"].get("action") in {
                                "start", "request_prepare", "request_claim",
                            })
                if is_start:
                    request_id = state.begin_start(message)
                probe = resolve_private_aliases(bind_session_usage(
                    bind_session_start(bind_inspect_arguments(message), state.instance_id), state,
                ), state)
                if is_start:
                    write_message(child_stdin, probe)
                    # Do not pass any following tool call until the real start
                    # response has been checked against the selected profile.
                    if state.wait_for_response(request_id):
                        try:
                            response = state.responses.get(timeout=1)
                        except queue.Empty:
                            response = tool_error(request_id, "BrowserSkill 会话未完成实例核验，已拒绝后续操作")
                        write_message(sys.stdout.buffer, response, output_lock)
                        break
                    with state.lock:
                        state.pending_starts.discard(str(request_id))
                    response = state.responses.get(timeout=1)
                    write_message(sys.stdout.buffer, response, output_lock)
                    continue
                write_message(child_stdin, probe)
            except InvalidPrivateAlias as error:
                # The rejected fill never reached native BSK. Preserve the
                # already verified session for a corrected call or explicit stop.
                request_id = message.get("id")
                if request_id is None:
                    raise
                write_message(sys.stdout.buffer, tool_error(request_id, str(error)), output_lock)
                continue
            except (ValueError, KeyError, json.JSONDecodeError) as error:
                with state.lock:
                    state.broken = True
                if request_id is None and isinstance(message, dict):
                    request_id = message.get("id")
                if request_id is None:
                    raise
                write_message(sys.stdout.buffer, tool_error(request_id, str(error)), output_lock)
                break
    except BaseException as error:
        trace_proxy_exception("client", error)
        errors.put(error)
    finally:
        # The native child and server reader are still alive here. Ask it to
        # stop only the verified task session before closing its input stream.
        cleanup_task_session(child_stdin, state, errors)
        try:
            child_stdin.close()
        except (BrokenPipeError, OSError):
            pass


def server_to_client(child_stdout: BinaryIO, state: ProxyState, output_lock: threading.Lock, errors: queue.Queue[BaseException]) -> None:
    try:
        while (message := read_message(child_stdout)) is not None:
            message = redact_private_result(message, state)
            if state.is_start_response(message):
                message = state.verify_start(message.get("id"), message)
            elif "id" in message:
                state.complete_stop(message.get("id"), message)
            if "id" in message:
                message = supported_tool_catalog(message)
            with state.lock:
                request_id = str(message.get("id"))
                waiting = request_id in state.pending_starts
                if waiting:
                    state.pending_starts.discard(request_id)
                broken = state.broken
            if waiting:
                state.responses.put(message)
                state.response_received.set()
            else:
                write_message(sys.stdout.buffer, message, output_lock)
            if broken:
                # No later child response may leak back to a rejected client.
                break
        if state.pending_starts:
            state.fail(RuntimeError("BrowserSkill 未返回新会话响应，拒绝继续操作"))
    except BaseException as error:
        trace_proxy_exception("server", error)
        state.fail(error)
        errors.put(error)


def run_proxy(bsk: str) -> None:
    instance_id = os.environ.get("TESTLAB_WEB_BSK_INSTANCE_ID", "").strip()
    # Metadata is allowed before the lazy browser and extension instance exist.
    # The actual tool call publishes and binds that instance before session start.
    # The daemon is contacted using this existing environment. close_fds avoids
    # inheriting unrelated caller pipe handles on Windows.
    child = subprocess.Popen(
        [bsk, "mcp", "--quiet"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        env=dict(os.environ, BSK_AUTO_START="0"), close_fds=True, bufsize=0,
    )
    if child.stdin is None or child.stdout is None:
        child.kill()
        child.wait()
        raise RuntimeError("BrowserSkill MCP stdio 管道不可用")
    # A real browser call establishes the actual instance before session start.
    # Metadata and tool discovery do not require a Chrome/identity allocation.
    state = ProxyState(instance_id)
    browser = LazyBrowser()
    output_lock = threading.Lock()
    errors: queue.Queue[BaseException] = queue.Queue()
    threads = [
        threading.Thread(target=client_to_server, args=(child.stdin, state, output_lock, errors, browser), daemon=True),
        threading.Thread(target=server_to_client, args=(child.stdout, state, output_lock, errors), daemon=True),
    ]
    try:
        for thread in threads:
            thread.start()
        threads[0].join()
        if child.poll() is None:
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                raise TimeoutError("BrowserSkill MCP 在客户端 EOF 后未退出")
        threads[1].join(timeout=5)
        if not errors.empty():
            raise errors.get()
        if child.returncode:
            raise RuntimeError(f"BrowserSkill MCP 子进程退出，状态码 {child.returncode}")
        if threads[1].is_alive():
            raise TimeoutError("BrowserSkill MCP 输出管道未正常关闭")
    finally:
        for pipe in (child.stdin, child.stdout):
            try:
                pipe.close()
            except (BrokenPipeError, OSError):
                pass
        if child.poll() is None:
            child.kill()
            child.wait()
        browser.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bsk", required=True)
    args = parser.parse_args()
    run_proxy(args.bsk)


if __name__ == "__main__":
    main()
