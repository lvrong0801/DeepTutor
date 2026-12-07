#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""在独立场景进程内捕获逐请求响应头；不修改evalscope全局安装。"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path

_LOCK = threading.Lock()
_KEEP = {
    "date", "content-type", "x-oneapi-request-id", "x-request-id", "x-new-api-version",
    "req-arrive-time", "resp-start-time", "req-cost-time", "x-envoy-upstream-service-time",
    "x-model", "x-upstream-host", "x-upstream-instance", "x-upstream-request-id",
}


def capture_body(body):
    if isinstance(body, bytes):
        raw = body
    elif isinstance(body, str):
        raw = body.encode("utf-8")
    else:
        raw = json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def install(log_path, identity):
    import aiohttp

    destination = Path(log_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    original_post = aiohttp.ClientSession.post

    def wrapped_post(session, *args, **kwargs):
        context = original_post(session, *args, **kwargs)
        url = kwargs.get("url") or (args[0] if args else "")
        data = kwargs.get("data") if "data" in kwargs else (args[1] if len(args) > 1 else None)
        request_sha256 = capture_body(data)

        class ContextManager:
            async def __aenter__(self):
                record = {**identity, "request_sha256": request_sha256, "url": str(url),
                          "client_epoch_s": time.time()}
                try:
                    response = await context.__aenter__()
                except Exception as exc:
                    record.update({"transport_error": f"{type(exc).__name__}: {exc}"})
                    with _LOCK:
                        with open(destination, "a", encoding="utf-8") as f:
                            f.write(json.dumps(record, ensure_ascii=False) + "\n")
                    raise
                record.update({
                    "response_status": response.status,
                    "headers": {k.lower(): v for k, v in response.headers.items()
                                if k.lower() in _KEEP or k.lower().startswith("x-upstream-")},
                })
                with _LOCK:
                    with open(destination, "a", encoding="utf-8") as f:
                        f.write(json.dumps(record, ensure_ascii=False) + "\n")
                return response

            async def __aexit__(self, exc_type, exc, tb):
                return await context.__aexit__(exc_type, exc, tb)

        return ContextManager()

    aiohttp.ClientSession.post = wrapped_post
    return original_post
