"""Bind a real tool preview to one explicit, subsequent human confirmation.

DSH has no interactive approval responder. The graph records the actual MCP
result in its checkpoint; a later HumanMessage produces a private per-run scope.
Neither the model nor a tool parameter can manufacture or forward that scope.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any
from uuid import UUID

from langchain_core.messages import AIMessage, HumanMessage

PREVIEW_KEY = "testlab_destructive_preview"
AUTHORIZATION_KEY = "_testlab_destructive_confirmation"
PREVIEW_TTL_SECONDS = 600
ACTIONS = frozenset({"delete_web_sub_function", "clear_web_sub_function_artifacts"})
_DSH_BUSINESS_TOOL_PREFIX = "mcp__testlab_biz__"


def _operation_name(tool_name: str) -> str | None:
    """Map a verified public DSH name back to its single supported operation."""
    if tool_name in ACTIONS:
        return tool_name
    if tool_name.startswith(_DSH_BUSINESS_TOOL_PREFIX):
        action = tool_name[len(_DSH_BUSINESS_TOOL_PREFIX):]
        if action in ACTIONS:
            return action
    return None


# Accept canonical UUIDs regardless of their first hexadecimal digit, without
# widening WSF syntax; authorization still validates the parsed scene identity.
_TARGET = r"(?:WSF-[A-Za-z0-9]+|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})"
_CONFIRMATION = re.compile(
    r"^\s*(?:我)?(?:现在|仍然|继续)?(?:确认|批准|同意)(?:了|已确认)?(?:，|,|\s)*"
    r"(?:继续|立即|执行|进行)?(?:永久)?(?P<action>删除|清理|清空)(?:该|这个|上述|此)?"
    r"(?:场景|测试成果|成果)?(?:，|,|\s)*(?:编号[：:是为]?)?"
    r"(?P<target>" + _TARGET + r")(?:，|,|\s)*(?:场景|成果)?"
    r"(?:即可|吧|。|！|!|\s)*$",
    re.I,
)
_ENGLISH_CONFIRMATION = re.compile(
    r"^\s*(?:i\s+)?(?:confirm|approve)(?:d)?\s+(?P<action>delete|clear|remove)"
    r"(?:\s+(?:this|the))?(?:\s+(?:scene|artifacts))?"
    r"\s+(?P<target>" + _TARGET + r")\s*[!.]*$",
    re.I,
)
_DELETE_WORDS = frozenset({"删除", "delete", "remove"})
_OPERATION_WORDS = frozenset({"删除", "delete", "remove", "清理", "清空", "clear"})


def _preview_payload(tool_name: str, event: Any) -> dict[str, str] | None:
    """Read only a matched completed result, including the real MCP wrapper."""
    raw = dict(event.raw) if hasattr(event, "raw") else dict(event)
    if raw.get("type") != "tool_result" or raw.get("status") != "completed":
        return None
    call_id = str(raw.get("callId") or "")
    if not call_id:
        return None
    # DSH call ids are opaque: the executor must correlate a result with its
    # original tool call. Neither a raw tool name nor an attribute assigned by
    # a fixture/caller is evidence of that trusted pipeline association.
    if isinstance(event, dict):
        return None
    if (getattr(event, "tool_name_correlated", False) is not True
            or getattr(event, "tool_name", None) != tool_name):
        return None
    result = raw.get("result")
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except json.JSONDecodeError:
            return None
    if not isinstance(result, dict):
        return None
    # testlab_agent_mcp._bridge wraps the LangChain dict in success/result.
    payload = result.get("result")
    if result.get("success") is not True or not isinstance(payload, dict):
        return None
    if payload.get("success") is not True or payload.get("requires_confirmation") is not True:
        return None
    try:
        scene_id = str(UUID(str(payload["sub_function_id"])))
    except (KeyError, TypeError, ValueError):
        return None
    values = {
        "action": tool_name,
        "project_identifier": str(payload.get("project_identifier") or ""),
        "sub_function_id": scene_id,
        "expected_identifier": str(payload.get("scene_identifier") or ""),
    }
    return values if all(values.values()) else None


def record_preview(
    pending: dict[str, Any] | None,
    tool_name: str,
    event: Any,
    *,
    thread_id: str,
    user_id: str,
    project_identifier: str,
    now: float | None = None,
) -> dict[str, Any] | None:
    """The first preview of a turn cannot be silently replaced by its target."""
    action = _operation_name(tool_name)
    if pending or action is None:
        return pending
    payload = _preview_payload(tool_name, event)
    if not payload or payload["project_identifier"] != project_identifier:
        return pending
    return {
        **payload, "action": action, "thread_id": thread_id, "user_id": user_id,
        "created_at": time.time() if now is None else now,
        "consumed": False, PREVIEW_KEY: True,
    }


def _message_text(message: Any) -> str:
    content = getattr(message, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content
                         if isinstance(part, dict) and part.get("type") == "text")
    return ""


def authorize_turn(
    messages: list[Any], *, project_identifier: str, thread_id: str, user_id: str,
    now: float | None = None,
) -> dict[str, Any] | None:
    """Validate the complete human message and every conversational boundary."""
    if not messages or not isinstance(messages[-1], HumanMessage):
        return None
    text = _message_text(messages[-1])
    if not text or len(text) > 160:
        return None
    match = _CONFIRMATION.fullmatch(text) or _ENGLISH_CONFIRMATION.fullmatch(text)
    if match is None:
        return None
    action_word = match.group("action").casefold()
    requested = "delete" if action_word in _DELETE_WORDS else "clear"
    timestamp = time.time() if now is None else now
    for message in reversed(messages[:-1]):
        if isinstance(message, HumanMessage):
            break
        if not isinstance(message, AIMessage):
            continue
        metadata = (message.additional_kwargs or {}).get(PREVIEW_KEY)
        if not isinstance(metadata, dict) or metadata.get(PREVIEW_KEY) is not True:
            continue
        try:
            scene_uuid = str(UUID(str(metadata["sub_function_id"])))
            created_at = metadata["created_at"]
            if isinstance(created_at, bool) or not isinstance(created_at, (int, float)):
                return None
        except (KeyError, TypeError, ValueError):
            return None
        if (metadata.get("consumed") is not False or metadata.get("action") not in ACTIONS
                or metadata.get("project_identifier") != project_identifier
                or metadata.get("thread_id") != thread_id or metadata.get("user_id") != user_id
                or not 0 <= timestamp - created_at <= PREVIEW_TTL_SECONDS):
            return None
        if action_word not in _OPERATION_WORDS or (requested == "delete") != (
                metadata["action"] == "delete_web_sub_function"):
            return None
        target = match.group("target").casefold()
        if target not in {str(metadata.get("expected_identifier", "")).casefold(), scene_uuid.casefold()}:
            return None
        return {
            **{key: metadata[key] for key in (
                "action", "project_identifier", "expected_identifier",
            )},
            "sub_function_id": scene_uuid, "thread_id": thread_id,
            # A consumed preview preserves provenance for inspection. The flag
            # itself prevents reuse; missing fields fail validation closed.
            "user_id": user_id, "created_at": created_at,
        }
    return None


def authorized_config(authorization: dict[str, Any], *, thread_id: str) -> dict[str, Any]:
    """Private child configuration, never a model-visible token or parameter."""
    if authorization["thread_id"] != thread_id:
        raise ValueError("删除授权与当前会话不一致")
    return {AUTHORIZATION_KEY: {key: authorization[key] for key in (
        "action", "project_identifier", "sub_function_id", "expected_identifier",
    )}}


def consume_preview(preview: dict[str, Any] | None) -> dict[str, Any] | None:
    return {**preview, "consumed": True} if preview else None


def operation_allowed(
    config: dict[str, Any] | None, *, action: str, project_identifier: str,
    sub_function_id: str, expected_identifier: str,
) -> tuple[bool, str]:
    """The MCP tool's final scope check, independent of model-supplied confirm."""
    configurable = (config or {}).get("configurable") or {}
    approval = configurable.get(AUTHORIZATION_KEY)
    if not isinstance(approval, dict):
        return False, "human_confirmation_required"
    try:
        scene_uuid = str(UUID(str(sub_function_id)))
    except (TypeError, ValueError):
        return False, "invalid_sub_function_id"
    expected = {
        "action": action, "project_identifier": project_identifier,
        "sub_function_id": scene_uuid, "expected_identifier": expected_identifier,
    }
    if any(approval.get(key) != value for key, value in expected.items()):
        return False, "confirmation_scope_mismatch"
    if action == "clear_web_sub_function_artifacts":
        import os
        if str(configurable.get("thread_id") or "") != str(os.environ.get("TESTLAB_THREAD_ID") or ""):
            return False, "thread_context_required"
    return True, ""


def confirmation_metadata(preview: dict[str, Any] | None) -> dict[str, Any]:
    """Persist a marker separately from the existing dsh_meta diagnostics."""
    return {PREVIEW_KEY: (preview or {PREVIEW_KEY: False})}
