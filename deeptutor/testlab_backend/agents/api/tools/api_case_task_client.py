"""Backend-owned API case generation transport for ephemeral agent tools."""
from __future__ import annotations

from typing import Any
from urllib.parse import quote
from uuid import UUID

import httpx

from deeptutor.testlab_backend.config.settings import settings


async def _request(method: str, path: str, payload: dict | None = None) -> dict[str, Any]:
    headers = {"X-Internal-Token": settings.internal_api_token} if settings.internal_api_token else {}
    url = f"{settings.platform_rest_url.rstrip('/')}{settings.api_prefix}{path}"
    try:
        request_args = {"params": payload} if method == "GET" else {"json": payload}
        async with httpx.AsyncClient(timeout=httpx.Timeout(45.0, connect=5.0), trust_env=False) as client:
            response = await client.request(method, url, headers=headers, **request_args)
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise RuntimeError(f"常驻后端任务接口不可用: {exc}") from exc
    if response.status_code >= 400:
        raise RuntimeError(str(body.get("detail") or body)[:500])
    return body


async def create_task(project_identifier: str, user_id: UUID, payload: dict) -> dict:
    """The backend validates all input and runs outside this stdio process."""
    return await _request(
        "POST", f"/projects/{quote(project_identifier, safe='')}/api-case-gen/tasks",
        {**payload, "user_id": str(user_id)},
    )


async def read_progress(task_id: str, after: int) -> dict:
    state = await _request(
        "GET", f"/api-case-gen-tasks/{quote(task_id, safe='')}/progress?after={after}",
    )
    events = state.get("events") or []
    return {
        "task_id": task_id,
        "task_status": state["status"],
        "is_terminal": state["status"] in ("done", "error", "cancelled") and not state.get("runner_active", False),
        "runner_active": state.get("runner_active", False),
        "last_seq": state.get("event_seq") or 0,
        "new_frames": events,
        "summary": state.get("summary"),
        "error": state.get("error"),
    }
