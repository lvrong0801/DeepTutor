# -*- coding: utf-8 -*-
"""运行时共享数据仓:创建类用例产出(账号/token/ID 等)按名存取,后续用例直接复用,
避免每份脚本重复造数(创建→依赖→清理的链路靠约定 key 串起来)。

用法:
    from utils.runtime_store import runtime_get, runtime_put

    runtime_put("企业账号", {"username": "...", "password": "...", "tenant_id": "..."})
    account = runtime_get("企业账号")  # -> dict;不存在返回 None 或 default

底层走平台 REST「datasets runtime-upsert」,在「API 测试 → 数据集」页可见可编辑
(name 就是 key);鉴权用 X-Internal-Token,由平台执行链路自动注入,无需配置。
"""

import json
import os
import urllib.error
import urllib.request
from typing import Any

PLATFORM_URL = os.getenv("APITEST_PLATFORM_URL", "http://localhost:8002").rstrip("/")
PLATFORM_TOKEN = os.getenv("APITEST_PLATFORM_TOKEN", "")
PROJECT_IDENTIFIER = os.getenv("APITEST_PROJECT_IDENTIFIER", "")
DEFAULT_MODULE = os.getenv("APITEST_RUNTIME_MODULE", "api")


class RuntimeStoreError(RuntimeError):
    pass


def _request(method: str, path: str, payload: dict | None = None) -> dict:
    if not PLATFORM_TOKEN:
        raise RuntimeStoreError(
            "runtime_store 需要 APITEST_PLATFORM_TOKEN(平台执行链路自动注入;脚本脱离平台手工跑时请先 export)"
        )
    req = urllib.request.Request(
        f"{PLATFORM_URL}{path}",
        method=method,
        headers={"X-Internal-Token": PLATFORM_TOKEN, "Accept": "application/json", "Content-Type": "application/json"},
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None,
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeStoreError(f"platform {method} {path} -> HTTP {e.code}: {e.read()[:300]!r}") from e
    except urllib.error.URLError as e:
        raise RuntimeStoreError(f"platform {method} {path} 连接失败: {e.reason}") from e


def _lookup_id(name: str, module: str) -> str | None:
    data = _request("GET", f"/api/v2/projects/{PROJECT_IDENTIFIER}/datasets?module={module}")
    for item in (data or {}).get("items") or []:
        if item.get("name") == name:
            return item["id"]
    return None


def runtime_get(name: str, default: Any = None, module: str = DEFAULT_MODULE) -> Any:
    """按名读取运行时数据;不存在返回 default(默认 None)。JSON 原文返回。"""
    ds_id = _lookup_id(name, module)
    if not ds_id:
        return default
    data = _request("GET", f"/api/v2/projects/{PROJECT_IDENTIFIER}/datasets/{ds_id}")
    content = (data or {}).get("content")
    if content is None:
        return default
    try:
        return json.loads(content)
    except (TypeError, json.JSONDecodeError):
        return content


def runtime_put(name: str, value: Any, module: str = DEFAULT_MODULE, description: str | None = None) -> None:
    """按名保存运行时数据(同名覆盖)。value 必须可 JSON 化(创建类产出常是 dict)。"""
    content = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    # upsert 端点会做 json.loads 归一,content 必须是合法 JSON 串
    json.loads(content)
    _request("POST", f"/api/v2/projects/{PROJECT_IDENTIFIER}/datasets/runtime-upsert", {
        "module": module,
        "name": name,
        "content": content,
        **({"description": description} if description else {}),
    })
