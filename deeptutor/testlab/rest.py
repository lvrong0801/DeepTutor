"""测试平台业务 REST API（FastAPI :8002）的轻量异步客户端。

供 testlab Level-1 工具使用。本机部署下测试平台开启 ``auth_disabled``
（免登，映射默认管理员），因此这里不带鉴权头；生产拆分部署时应改为
``internal_api_token`` 或真正的用户 JWT（见测试平台 app/api/deps.py）。

与 ``client.py`` 的 LangGraph Client 分开：这里按 SuccessResponse 信封取
``data``，失败时抛 ``TestlabRestError``，由工具层翻译成可读文本。
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

# FastAPI 业务接口缺省地址（与测试平台 platform_rest_url 对齐）
DEFAULT_REST_BASE = "http://127.0.0.1:8002"


class TestlabRestError(RuntimeError):
    """业务 REST 请求失败（不可达 / 非 2xx / success=false）。"""


class TestlabRestClient:
    """测试平台业务 REST 客户端（内部免登模式）。"""

    def __init__(self, base_url: str, *, timeout: float = 30.0) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(timeout, connect=5.0),
            # 同 LangGraph 客户端：绕开系统代理
            trust_env=False,
        )

    async def __aenter__(self) -> "TestlabRestClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _request(
        self, method: str, path: str, **kwargs: Any
    ) -> Any:
        try:
            response = await self._client.request(method, f"/api/v2{path}", **kwargs)
        except httpx.HTTPError as exc:
            raise TestlabRestError(
                f"测试平台业务接口不可达（{self._client.base_url}）: {exc}"
            ) from exc
        if response.status_code == 404:
            raise TestlabRestError(f"资源不存在 {method} {path}")
        if response.status_code >= 400:
            raise TestlabRestError(
                f"接口错误 HTTP {response.status_code}: {response.text[:300]}"
            )
        body = response.json()
        if isinstance(body, dict) and body.get("success") is False:
            raise TestlabRestError(
                f"接口返回失败: {body.get('error') or body.get('message') or body}"
            )
        return body.get("data", body) if isinstance(body, dict) else body

    async def raw_get(self, path: str, **params: Any) -> Any:
        """通用 GET（供代理路由做域内透传）。"""
        return await self._request("GET", path, params=params or None)

    async def raw_post(self, path: str, payload: Any = None, **params: Any) -> Any:
        """通用 POST（只给白名单里的平台动作使用）。"""
        return await self._request(
            "POST", path, json=payload if payload is not None else {}, params=params or None
        )

    # ---- 项目 ----
    async def list_projects(self, **params: Any) -> Any:
        return await self._request("GET", "/projects", params=params or None)

    async def create_project(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "/projects", json=payload)

    # ---- 用例 ----
    async def get_test_case(self, project: str, identifier: str) -> dict[str, Any]:
        return await self._request(
            "GET",
            f"/projects/{quote(project)}/test-cases/{quote(identifier)}",
        )

    async def create_test_case(
        self, project: str, folder_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/projects/{quote(project)}/folders/{folder_id}/test-cases",
            json=payload,
        )

    # ---- 计划 / 运行 ----
    async def list_test_plans(self, project: str, **params: Any) -> Any:
        return await self._request(
            "GET", f"/projects/{quote(project)}/test-plans", params=params
        )

    async def list_test_runs(self, project: str, **params: Any) -> Any:
        return await self._request(
            "GET", f"/projects/{quote(project)}/test-runs", params=params
        )

    async def get_test_run(self, project: str, identifier: str) -> dict[str, Any]:
        return await self._request(
            "GET", f"/projects/{quote(project)}/test-runs/{quote(identifier)}"
        )

    # ---- 定时任务 ----
    async def list_scheduled_tasks(self, project: str, **params: Any) -> Any:
        return await self._request(
            "GET", f"/projects/{quote(project)}/scheduled-tasks", params=params
        )


__all__ = ["DEFAULT_REST_BASE", "TestlabRestClient", "TestlabRestError"]
