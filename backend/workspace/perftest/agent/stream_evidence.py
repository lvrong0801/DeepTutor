"""External SSE terminal evidence for this run; never edits EvalScope source.

The adapter observes the real HTTP streaming path and records only request hashes,
usage and terminal state. It never records credentials or response content.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading

SCHEMA = "fixed-io-stream-evidence-v1"
PATH_ENV = "LIMIT_STREAM_EVIDENCE_PATH"


def request_sha256(request):
    return hashlib.sha256(request.encode("utf-8")).hexdigest()


class Recorder:
    def __init__(self, path):
        if not path:
            raise RuntimeError("固定 IO 正式测量必须显式指定独立 SSE 证据路径")
        if os.path.exists(path):
            raise RuntimeError("SSE 证据已存在，禁止覆盖或拼接另一档")
        parent = os.path.dirname(os.path.abspath(path))
        if not os.path.isdir(parent):
            raise RuntimeError("SSE 证据父目录不存在，禁止猜测结果位置")
        self.path = os.path.abspath(path)
        self.con = sqlite3.connect(self.path, check_same_thread=False)
        self.con.execute("create table stream_evidence ("
                         "start_time real not null,request_sha256 text not null,"
                         "done_seen int not null,finish_reason text,usage_observed int not null,"
                         "prompt_tokens int,completion_tokens int,cached_tokens int)")
        self.con.execute("create unique index stream_evidence_request "
                         "on stream_evidence(start_time,request_sha256)")
        self.con.execute("create table evidence_meta (key text primary key,value text not null)")
        self.con.execute("insert into evidence_meta values (?,?)", ("schema", SCHEMA))
        self.con.commit()
        self.lock = threading.Lock()
        self.enabled = True

    def wrap_plugin(self, plugin):
        original = plugin.process_request

        async def observed(client_session, url, headers, body):
            finite = {"done_seen": False, "finish_reason": None, "usage": None}
            original_post = client_session.post
            start_time = None

            def wrapped_post(*args, **kwargs):
                context = original_post(*args, **kwargs)
                response = context.response

                def chunks(async_iterator):
                    async def generate():
                        from evalscope.perf.plugin.api.default_api import StreamedResponseHandler
                        parser = StreamedResponseHandler()
                        async for data in async_iterator:
                            for message in parser.add_chunk(data):
                                payload = message.removeprefix("data:").strip()
                                if payload == "[DONE]":
                                    finite["done_seen"] = True
                                    continue
                                try:
                                    item = json.loads(payload)
                                except (ValueError, UnicodeDecodeError):
                                    continue
                                if isinstance(item, dict):
                                    if isinstance(item.get("usage"), dict):
                                        finite["usage"] = item["usage"]
                                    for choice in item.get("choices") or []:
                                        if choice.get("finish_reason"):
                                            finite["finish_reason"] = choice["finish_reason"]
                            yield data
                    return generate()
                response.content.iter_any = chunks(response.content.iter_any)
                return context

            client_session.post = wrapped_post
            try:
                result = await original(client_session, url, headers, body)
                start_time = result.start_time
                usage = finite["usage"] or {}
                cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
                if cached is None:
                    cached = usage.get("cached_tokens", usage.get("prompt_cache_hit_tokens"))
                with self.lock:
                    self.con.execute("insert into stream_evidence values (?,?,?,?,?,?,?,?)", (
                        start_time, request_sha256(result.request), int(finite["done_seen"]),
                        finite["finish_reason"], int(bool(usage)), usage.get("prompt_tokens"),
                        usage.get("completion_tokens"), cached))
                    self.con.commit()
                return result
            finally:
                client_session.post = original_post

        plugin.process_request = observed
        return plugin

    def close(self):
        with self.lock:
            self.enabled = False
            self.con.close()


def install(path=None):
    """Install before EvalScope creates plugins; only the runner may call this."""
    from evalscope.perf.plugin.api import default_api
    recorder = Recorder(path or os.environ.get(PATH_ENV))
    original = default_api.DefaultApiPlugin.process_request
    guard = threading.local()

    async def process_request(self, client_session, url, headers, body):
        if getattr(guard, "active", False):
            return await original(self, client_session, url, headers, body)
        guard.active = True
        try:
            recorder.wrap_plugin(self)
            return await original(self, client_session, url, headers, body)
        finally:
            guard.active = False

    default_api.DefaultApiPlugin.process_request = process_request
    return recorder


def load(path):
    if not path or not os.path.isfile(path):
        raise RuntimeError("缺本轮独立 SSE 原始证据库")
    con = sqlite3.connect("file:" + os.path.abspath(path) + "?mode=ro", uri=True)
    try:
        metadata = dict(con.execute("select key,value from evidence_meta"))
        if metadata != {"schema": SCHEMA} or con.execute("pragma integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("SSE 证据身份或 SQLite 完整性不符")
        return {(row[0], row[1]): row[2:] for row in con.execute("select * from stream_evidence")}
    finally:
        con.close()
